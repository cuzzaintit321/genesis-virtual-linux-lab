# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `1.1.x` | Yes |
| `< 1.1.0` | Upgrade recommended |

## Security Boundaries & Threat Model

GENESIS is a **local-first single-operator lab control plane** that invokes host virtualization tools (`virsh` and `virt-install`). Because VM creation and power control carry significant host privileges:

- **Do not expose GENESIS to the public Internet** without TLS termination and strong authentication.
- **Production fail-closed mode**: Setting `GENESIS_ENV=production` requires `GENESIS_TOKEN` with at least 16 characters; startup and API requests fail closed if missing or weak.
- **Development local mode**: Tokenless access is restricted strictly to direct loopback connections (`127.0.0.1` / `::1`) with local `Host` headers and **no** forwarding proxy headers (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`).
- **CSRF & Origin enforcement**: Requests with `Sec-Fetch-Site: cross-site` or `same-site`, or mismatched `Origin` headers, are rejected (`403`).
- **ISO path containment**: ISO paths must resolve lexically and through symlinks inside `/var/lib/libvirt/images` or `/home`, with `.iso` suffix and no path-traversal segments (`..`), control characters, or option-delimiter commas.
- **Strict command construction**: Subprocess execution uses `shell=False`, resolved binary paths (`shutil.which`), strict regex validation for VM names and libvirt URIs, and UUID validation for resource IDs. No arbitrary shell endpoint exists.
- **Rate limiting**: Per-client sliding-window limits apply to API traffic and failed authentication attempts (`429 Too Many Requests` with `Retry-After`).
- **Content Security Policy**: The UI serves externalized CSS and JS without inline `<script>` or `onclick` handlers (`script-src 'self'`).

## Operator Checklist

1. Generate a random `GENESIS_TOKEN` (`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`).
2. Bind `uvicorn` to `127.0.0.1` and use SSH port forwarding for remote workstation access.
3. Run the service as an unprivileged user authorized via polkit for libvirt—never as `root`.
4. Only provision from trusted Linux installer ISOs.

## Reporting a Vulnerability

If you discover a security vulnerability, please **do not** open a public GitHub issue with exploit details.

1. Use [GitHub Security Advisories](https://github.com/cuzzaintit321/genesis-virtual-linux-lab/security/advisories/new) to report privately, or
2. Contact the repository maintainer via [jasonpauledwards.com](https://jasonpauledwards.com/).

Please include:
- A clear description of the vulnerability and affected component
- Steps or minimal proof-of-concept to reproduce safely
- Suggested remediation, if available

We aim to acknowledge reports promptly and coordinate fixes before public disclosure.
