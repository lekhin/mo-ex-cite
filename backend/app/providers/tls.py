"""TLS verification that trusts certifi + the bundled Russian Trusted Root CA.

T-Bank and MOEX serve chains under the Ministry of Digital Development root,
which Windows/Python do not trust by default. Instead of disabling verification
or polluting the system store, we bundle the public root (+sub) PEMs in
`backend/certs/` and hand httpx a merged CA bundle. Strict verification,
zero system changes. SSL_VERIFY=false in .env remains the escape hatch
(e.g. antivirus-injected chains on other machines).
"""
from __future__ import annotations

from pathlib import Path

import certifi

CERTS_DIR = Path(__file__).resolve().parents[2] / "certs"
ROOT_PEM = CERTS_DIR / "russian_trusted_root_ca.pem"
SUB_PEM = CERTS_DIR / "russian_trusted_sub_ca.pem"

_bundle_path: str | None = None


def ca_bundle() -> str:
    """certifi roots + RU root (+ RU sub as helper intermediate), one file."""
    global _bundle_path
    if _bundle_path and Path(_bundle_path).exists():
        return _bundle_path
    parts = [Path(certifi.where()).read_text(encoding="utf-8")]
    for p in (ROOT_PEM, SUB_PEM):
        if p.exists():
            parts.append(p.read_text(encoding="utf-8"))
    from app.config import get_settings
    out = get_settings().db_path.parent / "ca_bundle.pem"
    out.write_text("\n".join(parts), encoding="utf-8")
    _bundle_path = str(out)
    return _bundle_path


def verify_param() -> bool | str:
    """Value for httpx(..., verify=...)."""
    from app.config import get_settings
    if not get_settings().ssl_verify:
        return False
    return ca_bundle()
