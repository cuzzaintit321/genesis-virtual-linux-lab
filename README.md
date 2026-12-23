# ◈ GENESIS — Virtual Linux Laboratory

[![Regression & Security CI](https://github.com/cuzzaintit321/genesis-virtual-linux-lab/actions/workflows/tests.yml/badge.svg)](https://github.com/cuzzaintit321/genesis-virtual-linux-lab/actions/workflows/tests.yml)

![GENESIS Virtual Linux Laboratory](assets/genesis-cover.png)

A local-first **FastAPI + SQLite + libvirt** control plane for defining Linux learning labs, planning QEMU/KVM virtual machines, viewing a relationship topology map, recording actions, and tracking hands-on engineering challenges.

> **Honest feature status:** Real VM provisioning uses `virt-install` on the **host machine**. VM creation has not been tested on a live Fedora/libvirt host in CI; test with a disposable ISO and confirm polkit/libvirt permissions first. Browser VM consoles, arbitrary drag-and-drop networking, automatic grading, snapshots/rollback, and AI instructors are **not implemented** in v1.1. The topology map is an inventory visualization, not a network emulator. The VM provisioning path uses the libvirt `default` network (typically NAT) and creates qcow2 disks only upon explicit confirmation. There are no VM delete operations.

---

## Engineering overview

A virtualization control-plane project that models lab inventories separately from host-side provisioning. The design favors explicit confirmation, libvirt lifecycle operations and auditable state transitions; virtual machine provisioning requires a compatible host and separate live acceptance testing.

**Source map**

- [`app`](app) — Control plane.
- [`compose.yaml`](compose.yaml) — Container configuration.
- [`docs`](docs) — Architecture and security notes.
- [`tests`](tests) — Regression suite.

## Features

- **Lab Workspaces**: Organize Linux troubleshooting scenarios and VM inventories.
- **Safe VM Planning & Provisioning**: Plan specs in SQLite first (`planned`), then provision explicitly via `confirm=true` (`planned -> provisioning -> defined`) with strict ISO path containment.
- **Lifecycle Controls**: Start and gracefully shut down GENESIS-managed libvirt domains with explicit confirmation.
- **Engineering Challenges & Audit Feed**: Track self-reported troubleshooting tasks and review the activity timeline.
- **Security Hardening**: Fail-closed production mode, constant-time token verification (`x-genesis-token` / `Authorization: Bearer`), proxy-header rejection in tokenless mode, CSRF/Origin checks, sliding-window rate limiting, and strict Content Security Policy (`script-src 'self'`).

---

## Fedora Host Requirements

Install the virtualization stack on your workstation host before provisioning real VMs:

```bash
sudo dnf install -y python3 python3-pip qemu-kvm libvirt virt-install virt-viewer
sudo systemctl enable --now libvirtd
virsh -c qemu:///system list --all
```

Some Fedora installations use modular libvirt daemons (`virtqemud`, `virtnetworkd`) instead of `libvirtd`; enable the relevant services for your release. You need authorized access to `qemu:///system` via polkit or group membership. **Avoid running this web server as root.**

---

## Quick Start (Local Host)

```bash
git clone https://github.com/cuzzaintit321/genesis-virtual-linux-lab.git
cd genesis-virtual-linux-lab
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export GENESIS_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.main:app --host 127.0.0.1 --port 8484
```

Open `http://127.0.0.1:8484` and click **API Token** to enter the token from your shell. Interactive OpenAPI docs (when enabled) are available at `http://127.0.0.1:8484/docs`.

---

## Container Deployment (Hardened Compose)

A non-root `Dockerfile` and hardened `compose.yaml` (`read_only: true`, `cap_drop: ALL`, `no-new-privileges`, `127.0.0.1` loopback binding) are included for running the control plane and SQLite persistence:

```bash
cp .env.example .env
# Edit .env and set GENESIS_ENV=production and a 32+ character GENESIS_TOKEN
docker compose up -d --build
```

> **Note on containers & libvirt:** Inside an isolated container without host libvirt sockets/binaries, lab planning, challenge tracking, and API workflows work normally while `libvirt_connected` reports `false`. Provisioning local QEMU/KVM VMs requires running directly on the Fedora/Ubuntu virtualization host or configuring a valid remote `GENESIS_LIBVIRT_URI` (such as `qemu+ssh://...`).

---

## Configuration

See [`.env.example`](.env.example) for a template. Never commit `.env` or real tokens.

| Variable | Default | Description |
| --- | --- | --- |
| `GENESIS_ENV` | `development` | `development` allows tokenless direct loopback only; `production` fails closed unless `GENESIS_TOKEN` is >= 16 characters. |
| `GENESIS_TOKEN` | `""` | Shared API secret (`x-genesis-token` or `Authorization: Bearer`). Required in production and for non-loopback or proxied requests. |
| `GENESIS_DB` | `./data/genesis.db` | Path to the SQLite database file (WAL mode enabled). |
| `GENESIS_LIBVIRT_URI` | `qemu:///system` | Libvirt connection URI (`qemu://`, `qemu+ssh://`, `qemu+unix://`, or `test://`). |
| `GENESIS_ENABLE_DOCS` | `true` (dev) / `false` (prod) | Toggle `/docs`, `/redoc`, and `/openapi.json`. |
| `GENESIS_RATE_LIMIT` | `300` | Per-client API requests allowed per 60-second window (`10`–`10000`). |
| `GENESIS_LOG_LEVEL` | `INFO` | Python logging verbosity. |

---

## How to Use

1. Create a **Lab**.
2. Click **Plan VM** and provide an absolute `.iso` path on the host under `/var/lib/libvirt/images/` or `/home/`. Planning creates only a SQLite record.
3. Click **Provision VM** and confirm (`confirm=true`) to invoke `virt-install` with a new qcow2 disk under `/var/lib/libvirt/images/genesis-<id>.qcow2`.
4. Complete OS installation using a local viewer such as `virt-viewer <vm-name>`.
5. Use **Start** / **Graceful Shutdown** for GENESIS-managed VMs.
6. Create and self-report engineering challenges as completed.

**Security warning:** Never expose this application directly to the public Internet. Bind to `127.0.0.1`, keep `GENESIS_TOKEN` secret, use SSH tunnels for remote access, and use only trusted installer ISOs.

---

## API Reference

All `/api/*` endpoints enforce authentication (`auth`) and return `Cache-Control: no-store`.

| Method & Path | Description |
| --- | --- |
| `GET /` | Web control-plane UI |
| `GET /health` | Unauthenticated SQLite readiness probe (`200` ok / `503` degraded) |
| `GET /api/overview` | Resource counts and libvirt connectivity status |
| `GET /api/labs` | List labs |
| `POST /api/labs` | Create a lab (`name`, `description`) |
| `GET /api/machines` | List planned and defined VMs (queries `virsh domstate` for defined VMs) |
| `POST /api/machines` | Plan a VM (`lab_id`, `name`, `memory_mb`, `vcpus`, `disk_gb`, `iso_path`) |
| `POST /api/machines/{id}/provision?confirm=true` | Provision a planned VM via `virt-install` |
| `POST /api/machines/{id}/power/{start\|shutdown}?confirm=true` | Start or gracefully shut down a defined VM |
| `GET /api/challenges` | List challenges |
| `POST /api/challenges` | Create a challenge |
| `POST /api/challenges/{id}/complete` | Self-report challenge completion |
| `GET /api/events?limit=100` | Audit timeline (`limit` 1–200) |

---

## Architecture, Backup & Verification

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the component diagram, VM provisioning state machine, SQLite WAL backup/recovery commands, and security boundaries.

Run tests and security checks locally:

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
bandit -r app -ll
pip-audit -r requirements.txt
node --check app/static/app.js
python -m pytest -v
docker compose config -q
```

---

## Technology Stack

Python 3.12+ / FastAPI / Pydantic / SQLite (WAL + Foreign Keys) / libvirt CLI / QEMU-KVM / HTML / CSS / Vanilla JavaScript. No Node build step required.

## Governance & Policies

- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [Architecture Overview](docs/ARCHITECTURE.md)

## Commercial Licensing

Existing MIT-licensed material remains available under the MIT license, including commercial use. Separately designated original proprietary material requires prior written authorization and agreed licensing fees for commercial use, redistribution, resale or white-label licensing, except as permitted by law or GitHub terms.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
