# Contributing to Polymoney

Thank you for your interest in contributing to Polymoney! This document provides guidelines for contributing to the project.

## Getting Started

1. **Fork the repository** on GitHub
2. **Clone your fork** locally:
   ```bash
   git clone https://github.com/YOUR_USERNAME/polymoney.git
   cd polymoney
   ```
3. **Set up development environment**:
   ```bash
   python -m venv venv
   source venv/bin/activate  # or venv\Scripts\activate on Windows
   pip install -r requirements.txt
   pip install -e .
   ```

## Development Workflow

### Branch Naming

- `feature/description` - New features
- `fix/description` - Bug fixes
- `docs/description` - Documentation updates
- `refactor/description` - Code refactoring

### Making Changes

1. Create a new branch from `main`:
   ```bash
   git checkout -b feature/your-feature-name
   ```

2. Make your changes following the code style guidelines

3. Write or update tests as needed

4. Run tests to ensure everything passes:
   ```bash
   pytest tests/ -v
   ```

5. Commit your changes with a descriptive message:
   ```bash
   git commit -m "Add feature: description of what you added"
   ```

## Code Style

- Follow [PEP 8](https://pep8.org/) style guidelines
- Use type hints for function parameters and return values
- Maximum line length: 100 characters
- Use meaningful variable and function names
- Add docstrings to all public functions and classes

### Formatting Tools

We use the following tools (configured in `pyproject.toml`):
- **Black** for code formatting
- **Ruff** for linting
- **MyPy** for type checking

Run before committing:
```bash
black src/
ruff check src/
mypy src/
```

## Testing

- Write tests for new features and bug fixes
- Place tests in the `tests/` directory
- Use `pytest` and `pytest-asyncio` for async tests
- Aim for meaningful test coverage

Run tests:
```bash
pytest tests/ -v --cov=src/bot
```

## Pull Request Process

1. **Update documentation** if you're changing functionality
2. **Ensure all tests pass** locally
3. **Push your branch** to your fork
4. **Open a Pull Request** against the `main` branch
5. **Describe your changes** clearly in the PR description
6. **Link any related issues**

### PR Checklist

- [ ] Tests pass locally
- [ ] Code follows style guidelines
- [ ] Documentation updated (if applicable)
- [ ] No sensitive data (API keys, etc.) in commits
- [ ] Commit messages are descriptive

## Reporting Issues

### Bug Reports

Please include:
- Python version
- Operating system
- Steps to reproduce
- Expected vs actual behavior
- Relevant log output (sanitized of sensitive data)

### Feature Requests

Please include:
- Clear description of the feature
- Use case / why it would be useful
- Any implementation ideas (optional)

## Security

- **Never commit API keys, passwords, or private keys**
- Report security vulnerabilities privately via GitHub Security Advisories
- Use `.env` files for local secrets (they're gitignored)

## Questions?

Feel free to open an issue for questions about contributing.

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
