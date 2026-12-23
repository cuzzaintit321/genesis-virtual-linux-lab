# Architecture Overview

GENESIS is a lightweight, local-first virtualization control plane built with **FastAPI**, **SQLite**, **vanilla JavaScript**, and host **libvirt / QEMU-KVM** CLI utilities.

## High-Level System Diagram

```mermaid
flowchart TD
    Browser["Operator Browser (HTML + CSS + JS)"] -->|HTTPS / Loopback HTTP + Token| Middleware["Security Headers & Exception Handler"]
    Middleware --> Auth["Auth, Proxy/CSRF Check & Rate Limiter"]
    Auth --> API["FastAPI Control Plane (app/main.py)"]
    API -->|WAL + FK SQLite| DB[("SQLite Database (genesis.db)")]
    API -->|Resolved binary, shell=False| Virsh["virsh CLI"]
    API -->|Resolved binary, shell=False| VirtInstall["virt-install CLI"]
    Virsh --> Libvirt["libvirtd / QEMU-KVM"]
    VirtInstall --> Libvirt
```

## Components

### 1. API & Control Plane (`app/main.py`)
- **Lifecycle management (`lifespan`)**: Validates startup configuration (`GENESIS_ENV=production` requires `GENESIS_TOKEN >= 16` chars, `GENESIS_LIBVIRT_URI` validated), initializes SQLite schema and indexes, and logs clean startup/shutdown.
- **Health probe**: `GET /health` checks SQLite readiness without revealing internal details or requiring authentication.
- **Authentication & CSRF (`auth`)**:
  - Accepts `x-genesis-token` or `Authorization: Bearer <token>` using constant-time comparison (`secrets.compare_digest`).
  - Tokenless mode is permitted only in non-production mode for direct loopback requests without forwarding proxy headers (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`).
  - Validates `Sec-Fetch-Site` and `Origin` headers against the request host/port.
  - Enforces sliding-window per-IP rate limiting for API requests and failed auth attempts.
- **Subprocess wrapper (`virt` & `provision`)**:
  - Resolves `virsh` and `virt-install` executables via `shutil.which`.
  - Executes only fixed, allowlisted commands with `shell=False` and bounded timeouts.
  - Releases SQLite locks before running `virt-install`.

### 2. Persistence (`SQLite`)
Every connection enables:
- `PRAGMA foreign_keys = ON`
- `PRAGMA busy_timeout = 10000`
- `PRAGMA journal_mode = WAL`
- `PRAGMA synchronous = NORMAL`

Schema tables:
- `labs`: Workspace metadata (`id`, `name`, `description`, `created`).
- `machines`: VM definitions linked to `labs(id)` (`ON DELETE CASCADE`) with state machine (`planned -> provisioning -> defined`).
- `challenges`: Operator troubleshooting tasks linked to `labs(id)` (`ON DELETE CASCADE`).
- `events`: Bounded audit log recording lab, machine, and challenge actions with control-character sanitization.

### 3. VM Provisioning State Machine

```mermaid
stateDiagram-v2
    [*] --> planned: POST /api/machines
    planned --> provisioning: Atomic DB claim (confirm=true, ISO verified)
    provisioning --> defined: virt-install exits 0
    provisioning --> planned: virt-install fails / times out
```

### 4. Frontend (`app/static/`)
- `index.html`: Semantic HTML landmarks, accessibility attributes (`skip-link`, `aria-live`, `aria-modal`, `role="img"`), zero inline styles or scripts.
- `styles.css`: Dark-teal responsive layout with `:focus-visible` keyboard indicators.
- `app.js`: Strict-mode vanilla JS using `sessionStorage` for token storage, HTML escaping on all rendered data, and delegated event listeners compatible with `script-src 'self'`.

## Backup and Recovery

Because SQLite runs in WAL mode (`genesis.db`, `genesis.db-wal`, `genesis.db-shm`), use SQLite's online backup API or CLI `.backup` rather than copying only the `.db` file while the server is running:

```bash
sqlite3 data/genesis.db ".backup 'genesis-backup.db'"
```

To restore:
1. Stop the GENESIS process or container.
2. Remove stale `-wal` and `-shm` sidecar files if present.
3. Copy `genesis-backup.db` to `GENESIS_DB` and restart GENESIS.

Note: Backing up `genesis.db` preserves lab plans, challenges, and audit events. VM disk images under `/var/lib/libvirt/images/genesis-*.qcow2` and libvirt domain XML definitions must be backed up separately on the virtualization host.
