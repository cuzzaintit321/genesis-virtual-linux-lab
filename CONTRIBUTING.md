# Contributing to GENESIS

Thank you for your interest in improving GENESIS Virtual Linux Laboratory.

## Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

Copy `.env.example` to `.env` if you need custom local settings (never commit `.env`):

```bash
cp .env.example .env
```

## Running Verification Checks

Run the full quality and security suite locally before opening a pull request:

```bash
ruff check .
bandit -r app -ll
pip-audit -r requirements.txt
node --check app/static/app.js
python -m pytest -v
docker compose config -q
```

## Guidelines

- Keep `app/main.py` free of raw string interpolation in SQL queries or shell invocations (`shell=False` only).
- Do not introduce inline `<script>`, inline `<style>`, or inline `onclick=` handlers in `app/static/index.html` (strict CSP is enforced).
- Add regression tests in `tests/` for any new API behavior, validation rule, or bug fix.
- Keep documentation honest about host virtualization requirements and unimplemented features.

## Pull Request Process

1. Fork or branch from `main`.
2. Ensure all CI checks in [`.github/workflows/tests.yml`](.github/workflows/tests.yml) pass.
3. Update `CHANGELOG.md` and relevant documentation if behavior or configuration changes.
4. Open a pull request against `main`.

## Licensing

By contributing, you agree that contributions to MIT-licensed files are covered under the MIT License terms in [LICENSE](LICENSE).
