"""Client IP for rate limiting, including requests relayed by the site's Worker proxy.

The frontend Worker (frontend/worker/index.ts) forwards API calls from the
visitor's browser, so Render sees Cloudflare's address. The Worker sends the
visitor's IP in ``X-Proxy-Client-IP`` together with ``X-Proxy-Secret``; the IP
header is trusted only when the secret matches ``PROXY_SHARED_SECRET``.
Otherwise (no secret configured, missing or wrong secret, malformed IP) the
address comes from Render's proxy as before (ProxyFix + remote_addr).
"""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Callable

from flask import request
from flask_limiter.util import get_remote_address

CLIENT_IP_HEADER = "X-Proxy-Client-IP"
SECRET_HEADER = "X-Proxy-Secret"  # noqa: S105 (header name, not a secret)


def _parse_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def make_client_ip(shared_secret: str | None) -> Callable[[], str]:
    """Return a key function for Flask-Limiter that knows about the proxy."""
    expected = shared_secret.encode("utf-8") if shared_secret else None

    def client_ip() -> str:
        if expected is not None:
            given = request.headers.get(SECRET_HEADER)
            if given is not None and hmac.compare_digest(given.encode("utf-8"), expected):
                forwarded = _parse_ip(request.headers.get(CLIENT_IP_HEADER))
                if forwarded is not None:
                    return forwarded
        return get_remote_address()

    return client_ip
