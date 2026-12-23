# Changelog

All notable changes to GENESIS Virtual Linux Laboratory are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.1.0] - 2026-12-23

### Added
- `GET /health` endpoint probing SQLite connectivity (`200` when healthy, `503` degraded when unavailable).
- Fail-closed `GENESIS_ENV=production` validation requiring a `GENESIS_TOKEN` of at least 16 characters, plus `Authorization: Bearer` header support alongside `x-genesis-token`.
- Per-client sliding-window rate limiting for API requests and failed authentication attempts (`429 Too Many Requests` with `Retry-After`).
- `Origin` header CSRF validation and proxy-header rejection (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`) in tokenless local mode.
- Strict security response headers (`Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store` on `/api/*` and `/health`).
- Hardened non-root `Dockerfile`, `.dockerignore`, `compose.yaml` (`read_only`, `cap_drop: ALL`, `no-new-privileges`, `tmpfs`), `.env.example`, `pyproject.toml`, and `requirements-dev.txt`.
- Project governance and technical documentation: `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and `docs/ARCHITECTURE.md`.
- Expanded unit, integration, and security regression tests in `tests/test_app.py`.
- CI pipeline enhancements in `.github/workflows/tests.yml` adding `ruff`, `bandit`, `pip-audit`, `node --check`, and `docker compose config`.

### Changed
- Replaced dynamic table-name formatting in `/api/overview` with static parameterized SQL queries.
- Enabled SQLite `PRAGMA foreign_keys = ON`, `journal_mode = WAL`, `busy_timeout = 10000`, `synchronous = NORMAL`, foreign key constraints on `challenges`, and table indexes.
- Moved database initialization and configuration checks into FastAPI `lifespan` with structured logging and a generic `500` exception handler.
- Hardened `iso_path` validation to reject `..` traversal, control characters, commas, and symlink escapes at provision time, and validated UUID identifiers and libvirt URIs.
- Released the SQLite lock before running `virt-install` using atomic `planned -> provisioning -> defined` state transitions (reverting to `planned` on failure).
- Externalized frontend CSS (`app/static/styles.css`) and JS (`app/static/app.js`), removed inline event handlers, and improved keyboard/screen-reader accessibility.

## [1.0.0] - 2026-10-29

### Added
- Initial release of GENESIS Virtual Linux Laboratory (`app/main.py`, `app/static/index.html`, `tests/test_app.py`).
- Lab workspace management, VM planning and libvirt `virt-install` provisioning, VM start/graceful shutdown controls, challenge tracking, and activity event timeline.
- Local loopback authentication guard and initial GitHub Actions regression test workflow.
