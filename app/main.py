"""GENESIS: local-first libvirt lab control plane.
No arbitrary command execution or unmanaged resource mutation.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(
    level=os.getenv('GENESIS_LOG_LEVEL', 'INFO').upper(),
    format='%(asctime)s %(levelname)s %(name)s %(message)s',
)
logger = logging.getLogger('genesis')

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / 'app' / 'static'
DB = Path(os.getenv('GENESIS_DB', str(ROOT / 'data' / 'genesis.db')))
LIBVIRT_URI = os.getenv('GENESIS_LIBVIRT_URI', 'qemu:///system')
TOKEN = os.getenv('GENESIS_TOKEN', '')
ENV = os.getenv('GENESIS_ENV', 'development').strip().lower()

ALLOWED_ISO_ROOTS = (Path('/var/lib/libvirt/images'), Path('/home'))
UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)
MACHINE_NAME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{2,59}$')
LIBVIRT_URI_RE = re.compile(r'^(qemu|qemu\+ssh|qemu\+unix|test)://[A-Za-z0-9._:@/-]*$')
PROXY_HEADERS = ('x-forwarded-for', 'forwarded', 'x-real-ip')
DOCS_PATHS = {'/docs', '/docs/oauth2-redirect', '/redoc', '/openapi.json'}
CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning('Invalid %s value; falling back to %d', name, default)
        return default
    return max(minimum, min(maximum, value))


RATE_LIMIT_MAX = _env_int('GENESIS_RATE_LIMIT', 300, 10, 10000)
RATE_LIMIT_WINDOW = 60.0
AUTH_FAIL_MAX = 15
AUTH_FAIL_WINDOW = 60.0


class SlidingWindowLimiter:
    """Thread-safe per-key sliding-window rate limiter with bounded bucket storage."""

    def __init__(self, limit: int, window_seconds: float, max_keys: int = 4096) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        cutoff = now - self.window_seconds
        bucket = self._buckets[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def _evict_if_full(self, now: float) -> None:
        if len(self._buckets) < self.max_keys:
            return
        cutoff = now - self.window_seconds
        stale = [k for k, q in self._buckets.items() if not q or q[-1] <= cutoff]
        for k in stale:
            self._buckets.pop(k, None)
        if len(self._buckets) >= self.max_keys:
            oldest_key = next(iter(self._buckets))
            self._buckets.pop(oldest_key, None)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if key not in self._buckets:
                self._evict_if_full(now)
            bucket = self._prune(key, now)
            if len(bucket) >= self.limit:
                return False
            bucket.append(now)
            return True

    def is_blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if key not in self._buckets:
                return False
            bucket = self._prune(key, now)
            return len(bucket) >= self.limit

    def record(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if key not in self._buckets:
                self._evict_if_full(now)
            bucket = self._prune(key, now)
            bucket.append(now)

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


RATE_LIMITER = SlidingWindowLimiter(RATE_LIMIT_MAX, RATE_LIMIT_WINDOW)
AUTH_FAIL_LIMITER = SlidingWindowLimiter(AUTH_FAIL_MAX, AUTH_FAIL_WINDOW)
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[Path] = set()


def _sanitize_text(value: str, max_len: int = 240) -> str:
    cleaned = re.sub(r'[\x00-\x1f\x7f]', ' ', value).strip()
    return cleaned[:max_len]


def _validated_libvirt_uri() -> str:
    uri = LIBVIRT_URI.strip()
    if not uri or uri.startswith('-') or not LIBVIRT_URI_RE.fullmatch(uri):
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            'Invalid libvirt URI configuration',
        )
    return uri


def _validate_startup_config() -> None:
    if ENV == 'production' and len(TOKEN.strip()) < 16:
        raise RuntimeError(
            'GENESIS_TOKEN (minimum 16 characters) is required when GENESIS_ENV=production'
        )
    uri = LIBVIRT_URI.strip()
    if not uri or uri.startswith('-') or not LIBVIRT_URI_RE.fullmatch(uri):
        raise RuntimeError('GENESIS_LIBVIRT_URI has an unsupported format')


def _connect_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA busy_timeout = 10000')
    conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('PRAGMA synchronous = NORMAL')
    return conn


def init_db(db_path: Path | None = None) -> None:
    target = Path(db_path or DB)
    conn = _connect_sqlite(target)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS labs(
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                created INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS machines(
                id TEXT PRIMARY KEY,
                lab_id TEXT NOT NULL,
                name TEXT NOT NULL UNIQUE,
                memory_mb INTEGER NOT NULL,
                vcpus INTEGER NOT NULL,
                disk_gb INTEGER NOT NULL,
                iso_path TEXT NOT NULL,
                state TEXT NOT NULL,
                created INTEGER NOT NULL,
                FOREIGN KEY(lab_id) REFERENCES labs(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS challenges(
                id TEXT PRIMARY KEY,
                lab_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL,
                created INTEGER NOT NULL,
                FOREIGN KEY(lab_id) REFERENCES labs(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_machines_lab_id ON machines(lab_id);
            CREATE INDEX IF NOT EXISTS idx_challenges_lab_id ON challenges(lab_id);
            CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);
            """
        )
        conn.commit()
    finally:
        conn.close()
    with _INIT_LOCK:
        _INITIALIZED_DBS.add(target)


def ensure_db_initialized() -> Path:
    target = Path(DB)
    with _INIT_LOCK:
        initialized = target in _INITIALIZED_DBS and target.exists()
    if not initialized:
        init_db(target)
    return target


@contextmanager
def db():
    target = ensure_db_initialized()
    conn = _connect_sqlite(target)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    _validate_startup_config()
    db_path = ensure_db_initialized()
    logger.info(
        'GENESIS starting env=%s db=%s token_configured=%s',
        ENV,
        db_path,
        bool(TOKEN.strip()),
    )
    try:
        yield
    finally:
        logger.info('GENESIS shutting down cleanly')


def _docs_enabled() -> bool:
    default = 'false' if ENV == 'production' else 'true'
    return os.getenv('GENESIS_ENABLE_DOCS', default).strip().lower() == 'true'


_enable_docs = _docs_enabled()
app = FastAPI(
    title='GENESIS Virtual Linux Lab',
    version='1.1.0',
    lifespan=lifespan,
    docs_url='/docs' if _enable_docs else None,
    redoc_url='/redoc' if _enable_docs else None,
    openapi_url='/openapi.json' if _enable_docs else None,
)
app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
api_key_scheme = APIKeyHeader(name='x-genesis-token', auto_error=False)


@app.middleware('http')
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
    if request.url.path.startswith('/api/') or request.url.path == '/health':
        response.headers['Cache-Control'] = 'no-store'
    if request.url.path not in DOCS_PATHS:
        response.headers['Content-Security-Policy'] = CSP_POLICY
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        'Unhandled server error on %s %s',
        request.method,
        request.url.path,
        exc_info=exc,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={'detail': 'Internal server error'},
    )


def _client_key(request: Request) -> str:
    return request.client.host if request.client and request.client.host else 'unknown'


def _extract_token(x_genesis_token: str | None, authorization: str | None) -> str:
    if x_genesis_token is not None:
        return x_genesis_token
    if authorization and authorization.lower().startswith('bearer '):
        return authorization[7:].strip()
    return ''


def auth(
    request: Request,
    x_genesis_token: Annotated[str | None, Depends(api_key_scheme)] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    if ENV == 'production' and len(TOKEN.strip()) < 16:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            'Server misconfigured: strong GENESIS_TOKEN required in production',
        )

    client_ip = _client_key(request)
    if not TOKEN:
        if any(h in request.headers for h in PROXY_HEADERS):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                'Set GENESIS_TOKEN for proxied or network access',
            )
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(status.HTTP_403_FORBIDDEN, 'Set GENESIS_TOKEN for network access')
        if (request.url.hostname or '').lower() not in ('localhost', '127.0.0.1', '::1'):
            raise HTTPException(status.HTTP_403_FORBIDDEN, 'Local host required')

    if request.headers.get('sec-fetch-site') in ('cross-site', 'same-site'):
        raise HTTPException(status.HTTP_403_FORBIDDEN, 'Open the lab directly')

    origin = request.headers.get('origin')
    if origin is not None:
        try:
            parsed = urlparse(origin)
            origin_host = (parsed.hostname or '').lower()
            origin_port = parsed.port
            request_port = request.url.port
        except ValueError as exc:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, 'Cross-origin request blocked'
            ) from exc
        origin_scheme = parsed.scheme.lower()
        request_scheme = request.url.scheme.lower()
        default_ports = {'http': 80, 'https': 443}
        origin_effective_port = (
            origin_port if origin_port is not None else default_ports.get(origin_scheme)
        )
        request_effective_port = (
            request_port if request_port is not None else default_ports.get(request_scheme)
        )
        if (
            origin == 'null'
            or origin_scheme not in {'http', 'https'}
            or origin_scheme != request_scheme
            or not origin_host
            or origin_host != (request.url.hostname or '').lower()
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {'', '/'}
            or parsed.query
            or parsed.fragment
            or origin_effective_port != request_effective_port
        ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, 'Cross-origin request blocked')

    if not RATE_LIMITER.allow(client_ip):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            'Rate limit exceeded; retry shortly',
            headers={'Retry-After': '60'},
        )

    if TOKEN:
        if AUTH_FAIL_LIMITER.is_blocked(client_ip):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                'Too many failed authentication attempts',
                headers={'Retry-After': '60'},
            )
        supplied = _extract_token(x_genesis_token, authorization)
        if not secrets.compare_digest(supplied.encode('utf-8'), TOKEN.encode('utf-8')):
            AUTH_FAIL_LIMITER.record(client_ip)
            logger.warning(
                'Authentication failed for client=%s path=%s',
                client_ip,
                request.url.path,
            )
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, 'Invalid GENESIS token')


def audit(c: sqlite3.Connection, action: str, detail: str) -> None:
    c.execute(
        'INSERT INTO events(timestamp, action, detail) VALUES(?,?,?)',
        (int(time.time()), _sanitize_text(action, 80), _sanitize_text(detail, 240)),
    )


def _resolve_binary(name: str) -> str:
    resolved = shutil.which(name)
    if not resolved:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f'{name} unavailable on host')
    return resolved


def virt(args: list[str], timeout: int = 15) -> str:
    virsh_bin = _resolve_binary('virsh')
    uri = _validated_libvirt_uri()
    try:
        proc = subprocess.run(
            [virsh_bin, '-c', uri, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning('virsh command failed or timed out: %s', exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            'libvirt unavailable or timed out',
        ) from exc
    if proc.returncode:
        detail = _sanitize_text(proc.stderr or proc.stdout, 240) or 'libvirt command failed'
        logger.warning('virsh exited with code %d: %s', proc.returncode, detail)
        raise HTTPException(status.HTTP_409_CONFLICT, detail)
    return proc.stdout.strip()


def validate_iso_path(raw_path: str, *, must_exist: bool = False) -> Path:
    cleaned = raw_path.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned) or ',' in cleaned:
        raise HTTPException(422, 'ISO path contains invalid characters')
    p = Path(cleaned)
    if not p.is_absolute() or '..' in p.parts or p.suffix.lower() != '.iso':
        raise HTTPException(
            422,
            'Use an absolute .iso path under /var/lib/libvirt/images or /home',
        )
    if not any(p.is_relative_to(root) for root in ALLOWED_ISO_ROOTS):
        raise HTTPException(
            422,
            'Use an absolute .iso path under /var/lib/libvirt/images or /home',
        )
    if must_exist:
        if not p.exists() or not p.is_file():
            raise HTTPException(status.HTTP_409_CONFLICT, 'ISO not found on this host')
        try:
            resolved = p.resolve(strict=True)
        except OSError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, 'ISO path could not be resolved') from exc
        allowed_resolved = tuple(root.resolve(strict=False) for root in ALLOWED_ISO_ROOTS)
        if (
            not resolved.is_file()
            or resolved.suffix.lower() != '.iso'
            or not any(resolved.is_relative_to(root) for root in allowed_resolved)
        ):
            raise HTTPException(status.HTTP_409_CONFLICT, 'ISO path escapes allowed directories')
        return resolved
    return p


class LabIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default='', max_length=500)


class MachineIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    lab_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=3, max_length=60, pattern=r'^[a-zA-Z][a-zA-Z0-9_-]*$')
    memory_mb: int = Field(ge=512, le=32768, default=2048)
    vcpus: int = Field(ge=1, le=16, default=2)
    disk_gb: int = Field(ge=5, le=200, default=20)
    iso_path: str = Field(min_length=1, max_length=500)


class ChallengeIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    lab_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=3, max_length=100)
    description: str = Field(min_length=3, max_length=1200)


@app.get('/')
def index():
    return FileResponse(STATIC_DIR / 'index.html')


@app.get('/health')
def health():
    try:
        with db() as c:
            c.execute('SELECT 1').fetchone()
        return {'status': 'ok', 'database': 'ok'}
    except (sqlite3.Error, OSError) as exc:
        logger.error('Health check database probe failed: %s', exc)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={'status': 'degraded', 'database': 'unavailable'},
        )


@app.get('/api/overview', dependencies=[Depends(auth)])
def overview():
    with db() as c:
        row = c.execute(
            """
            SELECT
                (SELECT count(*) FROM labs) AS labs,
                (SELECT count(*) FROM machines) AS machines,
                (SELECT count(*) FROM challenges) AS challenges,
                (SELECT count(*) FROM events) AS events
            """
        ).fetchone()
        counts = {
            'labs': row['labs'],
            'machines': row['machines'],
            'challenges': row['challenges'],
            'events': row['events'],
        }
    try:
        virt(['list', '--all', '--name'], timeout=5)
        connected = True
    except HTTPException:
        connected = False
    return {'counts': counts, 'libvirt_connected': connected, 'uri': LIBVIRT_URI}


@app.get('/api/labs', dependencies=[Depends(auth)])
def labs():
    with db() as c:
        return [dict(r) for r in c.execute('SELECT * FROM labs ORDER BY created DESC')]


@app.post('/api/labs', dependencies=[Depends(auth)])
def create_lab(body: LabIn):
    uid = str(uuid.uuid4())
    with db() as c:
        c.execute(
            'INSERT INTO labs VALUES(?,?,?,?)',
            (uid, body.name, body.description, int(time.time())),
        )
        audit(c, 'lab.created', body.name)
    return {'id': uid}


@app.get('/api/machines', dependencies=[Depends(auth)])
def machines():
    with db() as c:
        rows = [dict(r) for r in c.execute('SELECT * FROM machines ORDER BY created DESC')]
    for r in rows:
        if r['state'] != 'defined':
            continue
        if not MACHINE_NAME_RE.fullmatch(r['name']):
            r['runtime_state'] = 'invalid'
            continue
        try:
            r['runtime_state'] = virt(['domstate', r['name']], timeout=5)
        except HTTPException:
            r['runtime_state'] = 'unavailable'
    return rows


@app.post('/api/machines', dependencies=[Depends(auth)])
def plan_machine(body: MachineIn):
    """Plan only: no VM/disk is created until explicit provision."""
    iso_path = validate_iso_path(body.iso_path, must_exist=False)
    uid = str(uuid.uuid4())
    with db() as c:
        if not c.execute('SELECT 1 FROM labs WHERE id=?', (body.lab_id,)).fetchone():
            raise HTTPException(status.HTTP_404_NOT_FOUND, 'Lab not found')
        if c.execute('SELECT 1 FROM machines WHERE name=?', (body.name,)).fetchone():
            raise HTTPException(status.HTTP_409_CONFLICT, 'Machine name already planned')
        c.execute(
            'INSERT INTO machines VALUES(?,?,?,?,?,?,?,?,?)',
            (
                uid,
                body.lab_id,
                body.name,
                body.memory_mb,
                body.vcpus,
                body.disk_gb,
                str(iso_path),
                'planned',
                int(time.time()),
            ),
        )
        audit(c, 'machine.planned', body.name)
    return {'id': uid, 'state': 'planned'}


@app.post('/api/machines/{machine_id}/provision', dependencies=[Depends(auth)])
def provision(machine_id: str, confirm: bool = False):
    if not confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, 'Explicit confirm=true required')
    if not UUID_RE.fullmatch(machine_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, 'Machine not found')

    with db() as c:
        m = c.execute('SELECT * FROM machines WHERE id=?', (machine_id,)).fetchone()
        if not m:
            raise HTTPException(status.HTTP_404_NOT_FOUND, 'Machine not found')
        if m['state'] != 'planned':
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                'Machine already provisioned or in progress',
            )
        if not MACHINE_NAME_RE.fullmatch(m['name']):
            raise HTTPException(status.HTTP_409_CONFLICT, 'Invalid machine name')
        resolved_iso = validate_iso_path(m['iso_path'], must_exist=True)
        claimed = c.execute(
            "UPDATE machines SET state='provisioning' WHERE id=? AND state='planned'",
            (machine_id,),
        )
        if claimed.rowcount != 1:
            raise HTTPException(status.HTTP_409_CONFLICT, 'Machine state changed concurrently')
        machine = dict(m)

    # DB lock is released before running external virt-install subprocess.
    disk = f'/var/lib/libvirt/images/genesis-{machine_id}.qcow2'
    try:
        virt_install_bin = _resolve_binary('virt-install')
        uri = _validated_libvirt_uri()
        args = [
            virt_install_bin,
            '--connect',
            uri,
            '--name',
            machine['name'],
            '--memory',
            str(machine['memory_mb']),
            '--vcpus',
            str(machine['vcpus']),
            '--disk',
            f"path={disk},size={machine['disk_gb']},format=qcow2,bus=virtio",
            '--cdrom',
            str(resolved_iso),
            '--network',
            'network=default,model=virtio',
            '--graphics',
            'vnc,listen=127.0.0.1',
            '--noautoconsole',
            '--wait',
            '0',
        ]
        created = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            shell=False,
        )
    except HTTPException:
        with db() as c:
            c.execute(
                "UPDATE machines SET state='planned' WHERE id=? AND state='provisioning'",
                (machine_id,),
            )
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning('virt-install failed or timed out for %s: %s', machine['name'], exc)
        with db() as c:
            c.execute(
                "UPDATE machines SET state='planned' WHERE id=? AND state='provisioning'",
                (machine_id,),
            )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            'virt-install unavailable or timed out',
        ) from exc

    if created.returncode:
        detail = _sanitize_text(created.stderr or created.stdout, 240) or 'virt-install failed'
        logger.warning(
            'virt-install failed (%d) for %s: %s',
            created.returncode,
            machine['name'],
            detail,
        )
        with db() as c:
            c.execute(
                "UPDATE machines SET state='planned' WHERE id=? AND state='provisioning'",
                (machine_id,),
            )
        raise HTTPException(status.HTTP_409_CONFLICT, detail)

    with db() as c:
        c.execute(
            "UPDATE machines SET state='defined' WHERE id=? AND state='provisioning'",
            (machine_id,),
        )
        audit(c, 'machine.provisioned', machine['name'])
    logger.info('Provisioned VM %s (%s)', machine['name'], machine_id)
    return {'state': 'defined', 'note': 'VM provisioned with new qcow2 disk and ISO installer.'}


@app.post('/api/machines/{machine_id}/power/{action}', dependencies=[Depends(auth)])
def power(machine_id: str, action: str, confirm: bool = False):
    if action not in {'start', 'shutdown'}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            'Only start or graceful shutdown supported',
        )
    if not confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, 'Explicit confirmation required')
    if not UUID_RE.fullmatch(machine_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, 'Machine not found')

    with db() as c:
        m = c.execute('SELECT name, state FROM machines WHERE id=?', (machine_id,)).fetchone()
        if not m:
            raise HTTPException(status.HTTP_404_NOT_FOUND, 'Machine not found')
        if m['state'] != 'defined':
            raise HTTPException(status.HTTP_409_CONFLICT, 'VM not defined')
        if not MACHINE_NAME_RE.fullmatch(m['name']):
            raise HTTPException(status.HTTP_409_CONFLICT, 'Invalid machine name')
        machine_name = m['name']

    virt([action, machine_name])
    with db() as c:
        audit(c, f'machine.{action}', machine_name)
    return {'ok': True}


@app.get('/api/challenges', dependencies=[Depends(auth)])
def challenges():
    with db() as c:
        return [dict(r) for r in c.execute('SELECT * FROM challenges ORDER BY created DESC')]


@app.post('/api/challenges', dependencies=[Depends(auth)])
def create_challenge(body: ChallengeIn):
    uid = str(uuid.uuid4())
    with db() as c:
        if not c.execute('SELECT 1 FROM labs WHERE id=?', (body.lab_id,)).fetchone():
            raise HTTPException(status.HTTP_404_NOT_FOUND, 'Lab not found')
        c.execute(
            'INSERT INTO challenges VALUES(?,?,?,?,?,?)',
            (uid, body.lab_id, body.title, body.description, 'open', int(time.time())),
        )
        audit(c, 'challenge.created', body.title)
    return {'id': uid}


@app.post('/api/challenges/{challenge_id}/complete', dependencies=[Depends(auth)])
def complete(challenge_id: str):
    if not UUID_RE.fullmatch(challenge_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, 'Challenge not found')
    with db() as c:
        r = c.execute("UPDATE challenges SET status='completed' WHERE id=?", (challenge_id,))
        if r.rowcount == 0:
            raise HTTPException(status.HTTP_404_NOT_FOUND, 'Challenge not found')
        audit(c, 'challenge.completed', challenge_id)
    return {'ok': True, 'note': 'Self-reported completion; automatic grading is not implemented.'}


@app.get('/api/events', dependencies=[Depends(auth)])
def events(limit: Annotated[int, Query(ge=1, le=200)] = 100):
    with db() as c:
        return [
            dict(r)
            for r in c.execute('SELECT * FROM events ORDER BY id DESC LIMIT ?', (limit,))
        ]
