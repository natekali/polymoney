"""AI-powered trading decision maker using DeepSeek with chain-of-thought reasoning."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import structlog
from openai import AsyncOpenAI

if TYPE_CHECKING:
    from bot.config import Settings
    from bot.core.market_matcher import Market
    from bot.core.news_fetcher import NewsItem

logger = structlog.get_logger()


@dataclass
class TradingDecision:
    """AI trading decision with reasoning."""

    decision: Literal["yes", "no", "pass"]
    confidence: float  # 0.0 - 1.0
    size_pct: float  # Suggested position size as fraction
    rr_ratio: float  # Risk/reward ratio
    reason: str
    analysis: str = ""  # Detailed analysis/reasoning


SYSTEM_PROMPT = """You are an expert prediction market trader with deep experience in news-driven alpha.
Your goal is to identify when news creates a clear edge in Polymarket prediction markets.

ANALYSIS FRAMEWORK:
1. NEWS IMPACT: How directly does this news affect the market outcome?
2. MARKET EFFICIENCY: Is the current price already reflecting this news?
3. TIME DECAY: How much time remains for the edge to play out?
4. CONFIDENCE CALIBRATION: Only trade when you have genuine edge (>5% edge minimum)

EDGE CALCULATION:
- Your estimated probability minus market price = edge
- Only trade if edge > 5% AND you're highly confident in your estimate
- Larger edge + higher confidence = larger position

RISK MANAGEMENT:
- Never size based on hopes - size based on edge
- Markets can stay irrational - don't overcommit
- Late-stage markets (< 24h) require extreme confidence

OUTPUT FORMAT (JSON only):
{
  "analysis": "Step-by-step reasoning about the news impact and market implications",
  "estimated_probability": 0.0-1.0,
  "edge_vs_market": -1.0 to 1.0,
  "decision": "yes" | "no" | "pass",
  "confidence": 0.0-1.0,
  "size_pct": 0.0-0.25,
  "rr_ratio": float,
  "reason": "One-line summary of decision"
}

DECISION RULES:
- "yes" = bet on YES outcome (you think probability > market price)
- "no" = bet on NO outcome (you think probability < market price)
- "pass" = no trade (insufficient edge, unclear impact, or too risky)

BE CONSERVATIVE: It's better to pass on marginal opportunities than to force trades.
Only recommend trades where you'd put your own money."""


class AIDecider:
    """Uses DeepSeek API for trading decisions with chain-of-thought reasoning."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = None
        self._notifications: Any = None

    def set_notifications(self, notifications: Any) -> None:
        """Set notification manager."""
        self._notifications = notifications

    async def connect(self) -> None:
        """Initialize OpenAI client."""
        self._client = AsyncOpenAI(
            api_key=self.settings.deepseek_api_key.get_secret_value(),
            base_url=self.settings.deepseek_base_url,
        )

    async def analyze(self, news: NewsItem, market: Market, max_retries: int = 3) -> TradingDecision:
        """Analyze news + market and return trading decision.

        Args:
            news: The news item that triggered this analysis.
            market: The market to potentially trade.
            max_retries: Maximum number of retry attempts on failure.

        Returns:
            TradingDecision with the AI's recommendation.
        """
        import asyncio

        if not self._client:
            await self.connect()
            assert self._client is not None

        prompt = self._build_prompt(news, market)
        last_error = None

        for attempt in range(max_retries):
            try:
                response = await self._client.chat.completions.create(
                    model=self.settings.deepseek_model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.2,  # Low temp for more consistent analysis
                    max_tokens=1000,
                    timeout=30.0,  # 30 second timeout
                )

                content = response.choices[0].message.content
                if not content:
                    return self._pass_decision("Empty response")

                decision = self._parse_response(content)

                # Log the analysis for review
                if decision.decision != "pass":
                    logger.info(
                        "AI analysis",
                        decision=decision.decision,
                        confidence=f"{decision.confidence:.0%}",
                        edge=decision.reason[:50],
                    )

                return decision

            except Exception as e:
                last_error = str(e)

                # Check for specific API errors that shouldn't be retried

                # Content moderation rejection (400 "Content Exists Risk")
                # This happens when DeepSeek's filter flags the news content
                # No point retrying - the content will never pass moderation
                if "400" in last_error and "Content Exists Risk" in last_error:
                    logger.debug(
                        "Content flagged by moderation, skipping",
                        news_title=news.title[:50] if news else "unknown",
                    )
                    return self._pass_decision("Content moderation skip")

                # Insufficient balance (402)
                if "402" in last_error or "Insufficient Balance" in last_error:
                    logger.warning(
                        f"AI analysis attempt {attempt + 1}/{max_retries} failed",
                        error=last_error[:100],
                    )
                    await self._notify_error(
                        "DeepSeek API: Insufficient balance (402). Please add funds to your DeepSeek account.",
                        "AIDecider.analyze",
                    )
                    break  # Don't retry on payment issues

                # Rate limiting (429)
                elif "429" in last_error or "rate limit" in last_error.lower():
                    logger.warning(
                        f"AI analysis attempt {attempt + 1}/{max_retries} failed",
                        error=last_error[:100],
                    )
                    # Exponential backoff for rate limits
                    wait_time = 2 ** attempt
                    logger.info(f"Rate limited, waiting {wait_time}s...")
                    await asyncio.sleep(wait_time)
                    continue

                else:
                    # Log warning for other errors
                    logger.warning(
                        f"AI analysis attempt {attempt + 1}/{max_retries} failed",
                        error=last_error[:100],
                    )
                    if attempt < max_retries - 1:
                        # Brief delay before retry
                        await asyncio.sleep(1)
                        continue

        logger.error("AI analysis failed after all retries", error=last_error)
        return self._pass_decision(f"Error: {last_error}")

    def _build_prompt(self, news: NewsItem, market: Market) -> str:
        """Build the analysis prompt with rich context."""
        # Calculate time to market close
        hours_remaining = market.time_until_end_hours()
        time_context = (
            f"{hours_remaining:.1f} hours"
            if hours_remaining < 100
            else f"{hours_remaining / 24:.1f} days"
        )

        # Get current prices
        yes_price = market.current_prices.get("Yes", 0.5)
        no_price = market.current_prices.get("No", 0.5)

        # Calculate implied probabilities
        implied_yes = yes_price / (yes_price + no_price) if (yes_price + no_price) > 0 else 0.5

        return f"""BREAKING NEWS:
Title: {news.title}
Description: {news.description}
Source: {news.source}
Published: {news.published_at.strftime("%Y-%m-%d %H:%M UTC")}
Keywords: {", ".join(news.keywords)}

MARKET DETAILS:
Question: {market.question}
Description: {market.description[:300] if market.description else "N/A"}

CURRENT PRICES:
- YES: ${yes_price:.2f} (implied prob: {implied_yes:.1%})
- NO: ${no_price:.2f}
Liquidity: ${market.liquidity_usd:,.0f}
24h Volume: ${market.volume_usd:,.0f}
Time remaining: {time_context}

TASK:
1. Analyze how this news affects the market outcome
2. Estimate the true probability based on this news
3. Compare to market price to identify edge
4. Decide: trade (yes/no) or pass

Think step by step. Be precise about your probability estimate.
If edge < 5% or confidence < 70%, you should PASS."""

    def _parse_response(self, content: str) -> TradingDecision:
        """Parse AI response into TradingDecision."""
        import json

        try:
            data = json.loads(content)

            # Extract analysis
            analysis = data.get("analysis", "")

            # Get decision
            decision = data.get("decision", "pass")
            if decision not in ("yes", "no", "pass"):
                decision = "pass"

            # Get confidence and validate
            confidence = float(data.get("confidence", 0.0))
            confidence = max(0.0, min(1.0, confidence))

            # Get size and validate
            size_pct = float(data.get("size_pct", 0.0))
            size_pct = max(0.0, min(0.25, size_pct))

            # Get R:R ratio
            rr_ratio = float(data.get("rr_ratio", 0.0))

            # Get edge info
            edge = data.get("edge_vs_market", 0.0)
            estimated_prob = data.get("estimated_probability", 0.5)

            # Build reason
            reason = data.get("reason", "")
            if not reason and analysis:
                reason = analysis[:100]

            # Additional validation: don't trade on tiny edge
            if abs(edge) < 0.05 and decision != "pass":
                logger.debug("Overriding to pass due to small edge", edge=edge)
                decision = "pass"
                reason = f"Edge too small ({edge:.1%})"

            return TradingDecision(
                decision=decision,
                confidence=confidence,
                size_pct=size_pct,
                rr_ratio=rr_ratio,
                reason=reason,
                analysis=analysis,
            )
        except (json.JSONDecodeError, KeyError, ValueError) as e:
            logger.warning("Failed to parse AI response", error=str(e), content=content[:200])
            return self._pass_decision(f"Parse error: {e}")

    def _pass_decision(self, reason: str) -> TradingDecision:
        """Return a pass decision."""
        return TradingDecision(
            decision="pass",
            confidence=0.0,
            size_pct=0.0,
            rr_ratio=0.0,
            reason=reason,
            analysis="",
        )

    async def multi_analysis(
        self, news: NewsItem, markets: list[Market]
    ) -> list[tuple[Market, TradingDecision]]:
        """Analyze multiple markets for the same news item.

        Useful for finding the best opportunity among related markets.
        """
        results = []
        for market in markets:
            decision = await self.analyze(news, market)
            results.append((market, decision))

        # Sort by potential (confidence * edge proxy)
        results.sort(key=lambda x: x[1].confidence * x[1].size_pct, reverse=True)

        return results

    async def _notify_error(self, error: str, context: str) -> None:
        """Send error notification if notification manager is set."""
        if self._notifications:
            try:
                await self._notifications.notify_error(error, context)
            except Exception as e:
                logger.warning("Failed to send error notification", error=str(e))
