"""Semantic similarity using sentence embeddings."""

from __future__ import annotations

import numpy as np
import structlog

logger = structlog.get_logger()

# Lazy load the model to avoid slow startup
_model = None


def _get_model():
    """Lazy load the sentence transformer model."""
    global _model
    if _model is None:
        try:
            from sentence_transformers import SentenceTransformer
            # Use a fast, lightweight model optimized for semantic similarity
            _model = SentenceTransformer("all-MiniLM-L6-v2")
            logger.info("Loaded sentence transformer model")
        except ImportError:
            logger.warning("sentence-transformers not installed, using fallback")
            _model = "fallback"
    return _model


def compute_embedding(text: str) -> np.ndarray | None:
    """Compute embedding vector for text.

    Args:
        text: Input text to embed.

    Returns:
        Embedding vector as numpy array, or None if model unavailable.
    """
    model = _get_model()
    if model == "fallback":
        return None

    try:
        embedding = model.encode(text, convert_to_numpy=True)
        return embedding
    except Exception as e:
        logger.warning("Failed to compute embedding", error=str(e))
        return None


def compute_similarity(text1: str, text2: str) -> float:
    """Compute cosine similarity between two texts.

    Args:
        text1: First text.
        text2: Second text.

    Returns:
        Similarity score between 0 and 1.
    """
    model = _get_model()
    if model == "fallback":
        # Fallback to keyword overlap
        return _keyword_similarity(text1, text2)

    try:
        embeddings = model.encode([text1, text2], convert_to_numpy=True)
        # Cosine similarity
        similarity = np.dot(embeddings[0], embeddings[1]) / (
            np.linalg.norm(embeddings[0]) * np.linalg.norm(embeddings[1])
        )
        return float(similarity)
    except Exception as e:
        logger.warning("Failed to compute similarity", error=str(e))
        return _keyword_similarity(text1, text2)


def _keyword_similarity(text1: str, text2: str) -> float:
    """Fallback keyword-based similarity."""
    words1 = set(text1.lower().split())
    words2 = set(text2.lower().split())

    if not words1 or not words2:
        return 0.0

    intersection = words1 & words2
    union = words1 | words2

    return len(intersection) / len(union) if union else 0.0


def batch_similarities(query: str, texts: list[str]) -> list[float]:
    """Compute similarities between query and multiple texts efficiently.

    Args:
        query: Query text.
        texts: List of texts to compare against.

    Returns:
        List of similarity scores.
    """
    model = _get_model()
    if model == "fallback" or not texts:
        return [_keyword_similarity(query, t) for t in texts]

    try:
        # Encode all texts at once for efficiency
        all_texts = [query] + texts
        embeddings = model.encode(all_texts, convert_to_numpy=True)

        query_emb = embeddings[0]
        text_embs = embeddings[1:]

        # Compute all similarities
        similarities = []
        for text_emb in text_embs:
            sim = np.dot(query_emb, text_emb) / (
                np.linalg.norm(query_emb) * np.linalg.norm(text_emb)
            )
            similarities.append(float(sim))

        return similarities
    except Exception as e:
        logger.warning("Failed batch similarity", error=str(e))
        return [_keyword_similarity(query, t) for t in texts]
