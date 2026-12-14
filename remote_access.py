"""Signed ticket and session-cookie protocol. Wire format: contracts/session-ticket-v1.md."""

import base64
import hashlib
import hmac
import json
import logging
import re
import threading

TICKET_TTL = 30
SESSION_TTL = 28800
COOKIE_NAME = 'ps_session'
TICKET_AUD = 'portrait-studio'
SESSION_AUD = 'portrait-studio-session'
_TICKET_PREFIX = b'ticket.v1:'
_SESSION_PREFIX = b'session.v1:'
_MAX_NEXT = 2048
_NONCE = re.compile(r'^[0-9a-f]{32}$')
_B64 = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_')
_TICKET_QUERY = re.compile(r'ticket=[^&\s]*')


class TicketError(Exception):
    """Any defect in a ticket or session cookie."""


def mint_ticket(secret: bytes, *, now: int, nonce: str) -> str:
    payload = _dumps({'aud': TICKET_AUD, 'exp': now + TICKET_TTL, 'nonce': nonce})
    return _sign(secret, _TICKET_PREFIX, payload)


def verify_ticket(secret: bytes, ticket: str, *, now: int) -> tuple[str, int]:
    payload = _verified_payload(secret, ticket, _TICKET_PREFIX, ('aud', 'exp', 'nonce'))
    nonce = payload['nonce']
    exp = payload['exp']
    if payload['aud'] != TICKET_AUD or not isinstance(nonce, str) or _NONCE.fullmatch(nonce) is None or type(exp) is not int:
        raise TicketError('rejected')
    if now >= exp:
        raise TicketError('rejected')
    return nonce, exp


def mint_session(secret: bytes, *, now: int) -> str:
    payload = _dumps({'aud': SESSION_AUD, 'exp': now + SESSION_TTL})
    return _sign(secret, _SESSION_PREFIX, payload)


def session_valid(secret: bytes, cookie: str, *, now: int) -> bool:
    try:
        payload = _verified_payload(secret, cookie, _SESSION_PREFIX, ('aud', 'exp'))
        exp = payload['exp']
        return payload['aud'] == SESSION_AUD and type(exp) is int and now < exp
    except Exception:
        return False


def safe_next(value: str | None) -> str:
    if not isinstance(value, str) or not value.startswith('/') or value.startswith('//') or len(value) > _MAX_NEXT:
        return '/'
    if '\\' in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return '/'
    folded = value.lower()
    if '%5c' in folded or '%2f' in folded:
        return '/'
    return value


class NonceStore:
    def __init__(self, limit: int = 4096):
        self.limit = limit
        self._lock = threading.Lock()
        self._exp: dict[str, int] = {}

    def claim(self, nonce: str, exp: int, now: int) -> bool:
        with self._lock:
            expired = [item for item, until in self._exp.items() if until <= now]
            for item in expired:
                del self._exp[item]
            if nonce in self._exp or len(self._exp) >= self.limit:
                return False
            self._exp[nonce] = exp
            return True


class FailureLimiter:
    def __init__(self, limit: int = 10, window: int = 60):
        self.limit = limit
        self.window = window
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def blocked(self, client: str, now: float) -> bool:
        with self._lock:
            self._prune(client, now)
            return len(self._hits.get(client, ())) >= self.limit

    def record(self, client: str, now: float) -> None:
        with self._lock:
            self._prune(client, now)
            self._hits.setdefault(client, []).append(now)

    def _prune(self, client: str, now: float) -> None:
        kept = [stamp for stamp in self._hits.get(client, ()) if now - stamp < self.window]
        if kept:
            self._hits[client] = kept
        else:
            self._hits.pop(client, None)


class RedactTicket(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == 'uvicorn.access' and record.args:
            record.args = _redact_args(record.args)
        return True


def _dumps(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _sign(secret: bytes, prefix: bytes, payload: bytes) -> str:
    mac = hmac.new(secret, prefix + payload, hashlib.sha256).digest()
    return f'{_b64encode(payload)}.{_b64encode(mac)}'


def _verified_payload(secret: bytes, token: str, prefix: bytes, keys: tuple[str, ...]) -> dict:
    if not isinstance(token, str) or not isinstance(secret, bytes):
        raise TicketError('rejected')
    payload, mac = _split(token)
    expected = hmac.new(secret, prefix + payload, hashlib.sha256).digest()
    if len(mac) != len(expected) or not hmac.compare_digest(mac, expected):
        raise TicketError('rejected')
    try:
        body = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise TicketError('rejected') from exc
    if not isinstance(body, dict) or set(body) != set(keys):
        raise TicketError('rejected')
    canonical = _dumps(body)
    if len(canonical) != len(payload) or not hmac.compare_digest(canonical, payload):
        raise TicketError('rejected')
    return body


def _split(token: str) -> tuple[bytes, bytes]:
    parts = token.split('.')
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise TicketError('rejected')
    return _b64decode(parts[0]), _b64decode(parts[1])


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64decode(text: str) -> bytes:
    if not text or any(char not in _B64 for char in text):
        raise TicketError('rejected')
    padded = text + '=' * ((4 - len(text) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded)
    except Exception as exc:
        raise TicketError('rejected') from exc
    if _b64encode(decoded) != text:
        raise TicketError('rejected')
    return decoded


def _redact_args(args: object) -> object:
    if isinstance(args, tuple):
        return tuple(_redact_value(item) for item in args)
    if isinstance(args, dict):
        return {key: _redact_value(value) for key, value in args.items()}
    return _redact_value(args)


def _redact_value(value: object) -> object:
    if isinstance(value, str):
        return _TICKET_QUERY.sub('ticket=REDACTED', value)
    return value
