"""Optional bearer-token guard for the client API."""

import hmac
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

TOKEN_VAR = 'PORTRAIT_STUDIO_API_TOKEN'
MIN_LENGTH = 32


def load_api_token(environ=os.environ) -> str | None:
    """Return the configured API token, or None when authentication is not enabled."""
    token = environ.get(TOKEN_VAR, '').strip()
    if not token:
        return None
    if len(token) < MIN_LENGTH or not token.isascii() or not token.isprintable():
        raise ValueError(f'{TOKEN_VAR} must be at least {MIN_LENGTH} printable ASCII characters')
    return token


def exposure_warning(host: str, token: str | None) -> str | None:
    if host != '127.0.0.1' and token is None:
        return f'warning: serving the API on a LAN address without {TOKEN_VAR}'
    return None


def _bearer(header: str) -> bytes:
    scheme, _, value = header.partition(' ')
    return value.strip().encode('utf-8', 'replace') if scheme.lower() == 'bearer' else b''


def install_token_guard(app: FastAPI, token: str | None) -> None:
    """Require `Authorization: Bearer <token>` on /api/ paths. Pages and their assets stay public."""
    if token is None:
        return
    expected = token.encode()

    @app.middleware('http')
    async def require_token(request: Request, call_next):
        if request.url.path.startswith('/api/'):
            presented = _bearer(request.headers.get('authorization', ''))
            if not presented or not hmac.compare_digest(presented, expected):
                return JSONResponse({'detail': 'A valid API token is required.'}, status_code=401,
                                    headers={'WWW-Authenticate': 'Bearer'})
        return await call_next(request)
