import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ['GENESIS_DB'] = str(Path(tempfile.mkdtemp()) / 'test.db')

from app import main  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def reset_state(monkeypatch, tmp_path):
    """Isolate DB path, environment defaults, and rate limiters per test."""
    db_file = tmp_path / 'genesis-test.db'
    monkeypatch.setattr(main, 'DB', db_file)
    monkeypatch.setattr(main, 'ENV', 'development')
    monkeypatch.setattr(main, 'TOKEN', '')
    monkeypatch.setattr(main, 'LIBVIRT_URI', 'qemu:///system')
    main.RATE_LIMITER.clear()
    main.AUTH_FAIL_LIMITER.clear()
    with main._INIT_LOCK:
        main._INITIALIZED_DBS.clear()
    yield


def local_client(**kwargs) -> TestClient:
    return TestClient(app, base_url='http://localhost', client=('127.0.0.1', 50000), **kwargs)


def test_health_endpoint_and_degraded_state(monkeypatch):
    with local_client() as client:
        resp = client.get('/health')
        assert resp.status_code == 200
        assert resp.json() == {'status': 'ok', 'database': 'ok'}
        assert resp.headers.get('cache-control') == 'no-store'

        def fail_db():
            raise sqlite3.OperationalError('disk error')

        monkeypatch.setattr(main, 'db', fail_db)
        degraded = client.get('/health')
        assert degraded.status_code == 503
        assert degraded.json() == {'status': 'degraded', 'database': 'unavailable'}


def test_lab_and_vm_planning_and_static_ui():
    with local_client() as c:
        index = c.get('/')
        assert index.status_code == 200
        assert 'onclick=' not in index.text
        assert '<script>' not in index.text
        assert 'default-src \'self\'' in index.headers.get('content-security-policy', '')
        assert index.headers.get('x-content-type-options') == 'nosniff'
        assert index.headers.get('x-frame-options') == 'DENY'
        assert index.headers.get('referrer-policy') == 'no-referrer'

        assert c.get('/static/app.js').status_code == 200
        assert c.get('/static/styles.css').status_code == 200

        ov = c.get('/api/overview')
        assert ov.status_code == 200
        assert ov.headers.get('cache-control') == 'no-store'

        lab = c.post('/api/labs', json={'name': 'Sandbox', 'description': 'Disposable lab'})
        assert lab.status_code == 200
        lid = lab.json()['id']

        vm = c.post(
            '/api/machines',
            json={
                'lab_id': lid,
                'name': 'ubuntu-test',
                'iso_path': '/var/lib/libvirt/images/test.iso',
            },
        )
        assert vm.status_code == 200
        assert vm.json()['state'] == 'planned'
        assert len(c.get('/api/machines').json()) == 1
        assert c.post(f"/api/machines/{vm.json()['id']}/provision").status_code == 400

        ch = c.post(
            '/api/challenges',
            json={
                'lab_id': lid,
                'title': 'Fix broken DNS',
                'description': 'Investigate service resolution',
            },
        )
        assert ch.status_code == 200
        assert c.post('/api/challenges/' + ch.json()['id'] + '/complete').status_code == 200
        assert c.get('/api/events').json()


def test_sqlite_pragmas_and_foreign_keys():
    with main.db() as conn:
        fk = conn.execute('PRAGMA foreign_keys').fetchone()[0]
        mode = conn.execute('PRAGMA journal_mode').fetchone()[0]
        assert fk == 1
        assert mode.lower() == 'wal'


def test_remote_requires_token_and_supports_bearer(monkeypatch):
    monkeypatch.setattr(main, 'TOKEN', '')
    with TestClient(app) as c:
        assert c.get('/api/overview').status_code == 403
        monkeypatch.setattr(main, 'TOKEN', 'unit-test-token-value')
        assert c.get('/api/overview').status_code == 401
        assert c.get(
            '/api/overview',
            headers={'x-genesis-token': 'unit-test-token-value'},
        ).is_success
        assert c.get(
            '/api/overview',
            headers={'Authorization': 'Bearer unit-test-token-value'},
        ).is_success


def test_production_mode_fails_closed_without_strong_token(monkeypatch):
    monkeypatch.setattr(main, 'ENV', 'production')
    monkeypatch.setattr(main, 'TOKEN', '')

    with pytest.raises(RuntimeError, match='GENESIS_TOKEN'):
        with local_client():
            pass

    # Runtime auth check also fails closed if ENV switches or lifespan was bypassed
    monkeypatch.setattr(main, 'ENV', 'development')
    with local_client() as c:
        monkeypatch.setattr(main, 'ENV', 'production')
        assert c.get('/api/overview').status_code == 503

        monkeypatch.setattr(main, 'TOKEN', 'too-short')
        assert c.get('/api/overview', headers={'x-genesis-token': 'too-short'}).status_code == 503

        strong = 'a' * 24
        monkeypatch.setattr(main, 'TOKEN', strong)
        main._validate_startup_config()
        assert c.get('/api/overview', headers={'x-genesis-token': strong}).status_code == 200


def test_proxy_headers_blocked_when_token_empty():
    with local_client() as c:
        for hdr in ('X-Forwarded-For', 'Forwarded', 'X-Real-IP'):
            resp = c.get('/api/overview', headers={hdr: '203.0.113.10'})
            assert resp.status_code == 403


def test_csrf_sec_fetch_site_and_origin_validation():
    with local_client() as c:
        assert c.get('/api/overview', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
        assert c.get('/api/overview', headers={'Sec-Fetch-Site': 'same-site'}).status_code == 403
        assert c.post(
            '/api/labs',
            json={'name': 'Evil', 'description': 'Cross origin'},
            headers={'Origin': 'https://evil.example'},
        ).status_code == 403
        assert c.post(
            '/api/labs',
            json={'name': 'NullOrigin', 'description': 'Sandboxed'},
            headers={'Origin': 'null'},
        ).status_code == 403
        assert c.post(
            '/api/labs',
            json={'name': 'WrongPort', 'description': 'Different origin port'},
            headers={'Origin': 'http://localhost:8080'},
        ).status_code == 403
        assert c.post(
            '/api/labs',
            json={'name': 'WrongScheme', 'description': 'Different origin scheme'},
            headers={'Origin': 'https://localhost'},
        ).status_code == 403
        assert c.post(
            '/api/labs',
            json={'name': 'DefaultPort', 'description': 'Equivalent default port'},
            headers={'Origin': 'http://localhost:80'},
        ).status_code == 200
        assert c.post(
            '/api/labs',
            json={'name': 'SameOrigin', 'description': 'Valid'},
            headers={'Origin': 'http://localhost'},
        ).status_code == 200


def test_path_traversal_and_symlink_escape_rejected(monkeypatch, tmp_path):
    allowed_dir = tmp_path / 'isos'
    outside_dir = tmp_path / 'outside'
    allowed_dir.mkdir()
    outside_dir.mkdir()
    outside_iso = outside_dir / 'secret.iso'
    outside_iso.write_text('dummy')
    symlink_iso = allowed_dir / 'escape.iso'
    symlink_iso.symlink_to(outside_iso)

    with local_client() as c:
        lid = c.post('/api/labs', json={'name': 'Lab1'}).json()['id']
        bad_paths = [
            '/home/user/../../etc/passwd.iso',
            '/etc/passwd.iso',
            '/home/user/disk.qcow2',
            '/home/user/test,format=raw.iso',
            '/home/user/test\n.iso',
            'relative/path.iso',
        ]
        for idx, path in enumerate(bad_paths):
            resp = c.post(
                '/api/machines',
                json={'lab_id': lid, 'name': f'badvm-{idx}', 'iso_path': path},
            )
            assert resp.status_code == 422, f'Expected 422 for {path}'

        monkeypatch.setattr(main, 'ALLOWED_ISO_ROOTS', (allowed_dir,))
        vm = c.post(
            '/api/machines',
            json={'lab_id': lid, 'name': 'symlink-vm', 'iso_path': str(symlink_iso)},
        )
        assert vm.status_code == 200
        mid = vm.json()['id']
        prov = c.post(f'/api/machines/{mid}/provision?confirm=true')
        assert prov.status_code == 409
        assert 'escapes' in prov.json()['detail'].lower()


def test_machine_name_injection_and_input_validation():
    with local_client() as c:
        lid = c.post('/api/labs', json={'name': 'LabVal'}).json()['id']
        assert c.post('/api/labs', json={'name': '   '}).status_code == 422
        assert c.post(
            '/api/challenges',
            json={'lab_id': lid, 'title': '   ', 'description': 'Valid description'},
        ).status_code == 422

        for bad_name in ['-dashstart', 'vm;id', 'vm$(whoami)', 'ab', 'bad name']:
            resp = c.post(
                '/api/machines',
                json={
                    'lab_id': lid,
                    'name': bad_name,
                    'iso_path': '/var/lib/libvirt/images/ok.iso',
                },
            )
            assert resp.status_code == 422


def test_provision_and_power_lifecycle_with_mocked_libvirt(monkeypatch, tmp_path):
    allowed_dir = tmp_path / 'libvirt-images'
    allowed_dir.mkdir()
    iso_file = allowed_dir / 'fedora.iso'
    iso_file.write_bytes(b'ISO')
    monkeypatch.setattr(main, 'ALLOWED_ISO_ROOTS', (allowed_dir,))

    calls = []

    def fake_which(name: str):
        if name in ('virsh', 'virt-install'):
            return f'/usr/bin/{name}'
        return None

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        assert kwargs.get('shell') is False
        assert kwargs.get('check') is False
        if cmd[0].endswith('virsh') and 'domstate' in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='running\n', stderr='')
        return subprocess.CompletedProcess(cmd, 0, stdout='ok\n', stderr='')

    monkeypatch.setattr(main.shutil, 'which', fake_which)
    monkeypatch.setattr(main.subprocess, 'run', fake_run)

    with local_client() as c:
        lid = c.post('/api/labs', json={'name': 'FedoraLab'}).json()['id']
        vm = c.post(
            '/api/machines',
            json={'lab_id': lid, 'name': 'fedora-node-1', 'iso_path': str(iso_file)},
        )
        mid = vm.json()['id']

        prov = c.post(f'/api/machines/{mid}/provision?confirm=true')
        assert prov.status_code == 200
        assert prov.json()['state'] == 'defined'

        # Double provision prevented
        assert c.post(f'/api/machines/{mid}/provision?confirm=true').status_code == 409

        machines = c.get('/api/machines').json()
        assert machines[0]['runtime_state'] == 'running'

        assert c.post(f'/api/machines/{mid}/power/destroy?confirm=true').status_code == 400
        assert c.post(f'/api/machines/{mid}/power/start').status_code == 400
        assert c.post(f'/api/machines/{mid}/power/start?confirm=true').status_code == 200
        assert c.post(f'/api/machines/{mid}/power/shutdown?confirm=true').status_code == 200

    assert any(cmd[0] == '/usr/bin/virt-install' for cmd, _ in calls)
    assert any('start' in cmd for cmd, _ in calls)
    assert any('shutdown' in cmd for cmd, _ in calls)


def test_provision_failure_reverts_state_to_planned(monkeypatch, tmp_path):
    allowed_dir = tmp_path / 'libvirt-images'
    allowed_dir.mkdir()
    iso_file = allowed_dir / 'debian.iso'
    iso_file.write_bytes(b'ISO')
    monkeypatch.setattr(main, 'ALLOWED_ISO_ROOTS', (allowed_dir,))
    monkeypatch.setattr(main.shutil, 'which', lambda name: f'/usr/bin/{name}')

    def fail_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='Storage pool not found')

    monkeypatch.setattr(main.subprocess, 'run', fail_run)

    with local_client() as c:
        lid = c.post('/api/labs', json={'name': 'FailLab'}).json()['id']
        mid = c.post(
            '/api/machines',
            json={'lab_id': lid, 'name': 'debian-node', 'iso_path': str(iso_file)},
        ).json()['id']

        resp = c.post(f'/api/machines/{mid}/provision?confirm=true')
        assert resp.status_code == 409
        assert 'Storage pool not found' in resp.json()['detail']

        # Reverted back to planned so operator can retry cleanly
        machines = c.get('/api/machines').json()
        assert machines[0]['state'] == 'planned'


def test_rate_limiting_and_auth_brute_force_protection(monkeypatch):
    monkeypatch.setattr(main, 'TOKEN', 'secret-token-for-rate-limit-test')
    monkeypatch.setattr(main, 'AUTH_FAIL_LIMITER', main.SlidingWindowLimiter(3, 60.0))
    with local_client() as c:
        for _ in range(3):
            assert c.get('/api/overview', headers={'x-genesis-token': 'wrong'}).status_code == 401
        blocked = c.get('/api/overview', headers={'x-genesis-token': 'wrong'})
        assert blocked.status_code == 429
        assert blocked.headers.get('retry-after') == '60'

    monkeypatch.setattr(main, 'RATE_LIMITER', main.SlidingWindowLimiter(2, 60.0))
    monkeypatch.setattr(main, 'AUTH_FAIL_LIMITER', main.SlidingWindowLimiter(15, 60.0))
    with local_client() as c:
        hdr = {'x-genesis-token': 'secret-token-for-rate-limit-test'}
        assert c.get('/api/overview', headers=hdr).status_code == 200
        assert c.get('/api/overview', headers=hdr).status_code == 200
        limited = c.get('/api/overview', headers=hdr)
        assert limited.status_code == 429
        assert limited.headers.get('retry-after') == '60'


def test_invalid_uuid_and_events_limit_and_500_handler(monkeypatch):
    with local_client(raise_server_exceptions=False) as c:
        assert c.post('/api/machines/not-a-uuid/provision?confirm=true').status_code == 404
        assert c.post('/api/machines/not-a-uuid/power/start?confirm=true').status_code == 404
        assert c.post('/api/challenges/not-a-uuid/complete').status_code == 404
        assert c.get('/api/events?limit=0').status_code == 422
        assert c.get('/api/events?limit=201').status_code == 422

        monkeypatch.setattr(main, 'LIBVIRT_URI', '--bad-uri')
        assert c.get('/api/overview').status_code == 200  # gracefully reports connected=False

        def boom():
            raise RuntimeError('unexpected secret path /tmp/secret')

        monkeypatch.setattr(main, 'db', boom)
        err = c.get('/api/labs')
        assert err.status_code == 500
        assert err.json() == {'detail': 'Internal server error'}
        assert 'secret' not in err.text
