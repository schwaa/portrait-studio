"""Signed ticket protocol and the [remote] listener settings.

Wire format: contracts/session-ticket-v1.md.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import threading
import tomllib
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from pathlib import Path

from urls import validated_origin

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
    def __init__(self, limit: int = 10, window: int = 60, clients: int = 4096):
        self.limit = limit
        self.window = window
        self.clients = clients
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}

    def blocked(self, client: str, now: float) -> bool:
        with self._lock:
            self._sweep(now)
            if client not in self._hits and len(self._hits) >= self.clients:
                return True
            return len(self._hits.get(client, ())) >= self.limit

    def record(self, client: str, now: float) -> None:
        with self._lock:
            self._sweep(now)
            if client not in self._hits and len(self._hits) >= self.clients:
                return
            self._hits.setdefault(client, []).append(now)

    def _sweep(self, now: float) -> None:
        stale = []
        for key, stamps in self._hits.items():
            kept = [stamp for stamp in stamps if now - stamp < self.window]
            if kept:
                self._hits[key] = kept
            else:
                stale.append(key)
        for key in stale:
            del self._hits[key]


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


_SECRET_KEY = 'PORTRAIT_STUDIO_TICKET_SECRET'
_REMOTE_KEYS = frozenset({
    'port', 'host', 'remote_hosts', 'frame_ancestors', 'secure_cookie', 'allow_settings', 'secret_env_file',
})


@dataclass(frozen=True, kw_only=True)
class RemoteConfig:
    port: int
    host: str = '0.0.0.0'
    remote_hosts: tuple[str, ...]
    frame_ancestors: tuple[str, ...]
    secure_cookie: bool = False
    allow_settings: bool = False
    secret: bytes = field(repr=False)


def load_remote(path: Path, *, local_port: int = 8091) -> RemoteConfig | None:
    """Return the [remote] table, or None when the file has no such table."""
    try:
        with path.open('rb') as source:
            config = tomllib.load(source)
    except FileNotFoundError:
        return None
    remote = config.get('remote')
    if remote is None:
        return None
    if not isinstance(remote, dict):
        raise ValueError('remote must be a table')
    unknown = set(remote) - _REMOTE_KEYS
    if unknown:
        raise ValueError(f'remote.{sorted(unknown)[0]} is not a remote setting')
    if 'port' not in remote:
        raise ValueError('remote.port is required')
    port = _remote_port(remote['port'], local_port)
    host = _remote_bind_host(remote.get('host', '0.0.0.0'))
    remote_hosts = _remote_hosts(remote.get('remote_hosts'))
    frame_ancestors = _frame_ancestors(remote.get('frame_ancestors', []))
    secure_cookie = _remote_flag(remote, 'secure_cookie')
    allow_settings = _remote_flag(remote, 'allow_settings')
    secret = _read_ticket_secret(path, remote.get('secret_env_file'))
    return RemoteConfig(
        port=port,
        host=host,
        remote_hosts=remote_hosts,
        frame_ancestors=frame_ancestors,
        secure_cookie=secure_cookie,
        allow_settings=allow_settings,
        secret=secret,
    )


def _remote_port(value: object, local_port: int) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError('remote.port must be an integer from 1 to 65535')
    if value == local_port:
        raise ValueError('remote.port must not equal the local port')
    return value


def _remote_bind_host(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError('remote.host must be an IPv4 address')
    try:
        IPv4Address(value)
    except ValueError as error:
        raise ValueError('remote.host must be an IPv4 address') from error
    return value


def _remote_hosts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError('remote.remote_hosts must be a non-empty list of host:port values')
    return tuple(_remote_host(item) for item in value)


def _remote_host(value: object) -> str:
    if not isinstance(value, str) or '/' in value or value.count(':') != 1:
        raise ValueError('remote.remote_hosts entries must be host:port without a path')
    host, port_text = value.split(':')
    if not host or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError('remote.remote_hosts entries must be host:port without a path')
    return f'{host.lower()}:{int(port_text)}'


def _frame_ancestors(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError('remote.frame_ancestors must be a non-empty list of HTTP(S) origins')
    return tuple(_frame_ancestor(item) for item in value)


def _frame_ancestor(value: object) -> str:
    if not isinstance(value, str) or any(char in value for char in ";,'"):
        raise ValueError('remote.frame_ancestors entries must be an HTTP(S) origin')
    try:
        origin = validated_origin(value)
    except ValueError as error:
        raise ValueError('remote.frame_ancestors entries must be an HTTP(S) origin') from error
    if not origin:
        raise ValueError('remote.frame_ancestors entries must be an HTTP(S) origin')
    return origin


def _remote_flag(table: dict, key: str) -> bool:
    if key not in table:
        return False
    if type(table[key]) is not bool:
        raise ValueError(f'remote.{key} must be a boolean')
    return table[key]


def _read_ticket_secret(config_path: Path, env_file: object) -> bytes:
    if not isinstance(env_file, str) or not env_file.strip():
        raise ValueError('remote.secret_env_file is required')
    secret_path = Path(env_file)
    if not secret_path.is_absolute():
        secret_path = config_path.parent / secret_path
    try:
        text = secret_path.read_text(encoding='utf-8')
    except FileNotFoundError as error:
        raise ValueError('remote.secret_env_file is missing') from error
    except (OSError, UnicodeError) as error:
        raise ValueError('remote.secret_env_file cannot be read') from error
    secret = _secret_from_env(text)
    if secret is None:
        raise ValueError('PORTRAIT_STUDIO_TICKET_SECRET is missing')
    if len(secret) < 32:
        raise ValueError('PORTRAIT_STUDIO_TICKET_SECRET must be at least 32 characters')
    return secret.encode('utf-8')


def _secret_from_env(text: str) -> str | None:
    found = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[len('export '):].strip()
        key, separator, value = line.partition('=')
        if not separator or key.strip() != _SECRET_KEY:
            continue
        found = _unquote(value.strip())
    return found


_SETTINGS_PAGES = frozenset({'/studio', '/workflows', '/vision'})
_SETTINGS_EXACT = frozenset({'/api/studio/config', '/api/studio/test'})
_BACKFILL = '/api/settings/vision/backfill'


def normalise_setting_path(path: str) -> str:
    """Strip trailing slashes and collapse repeated slashes. Case is unchanged."""
    if not path:
        return ''
    collapsed = re.sub(r'/+', '/', path)
    if len(collapsed) > 1:
        collapsed = collapsed.rstrip('/')
    return collapsed


def is_blocked_setting(method: str, path: str) -> bool:
    """True for remote-port settings routes, after path normalisation."""
    normalised = normalise_setting_path(path)
    if normalised in _SETTINGS_PAGES or normalised in _SETTINGS_EXACT:
        return True
    if normalised == '/api/settings' or normalised.startswith('/api/settings/'):
        return not (method == 'POST' and normalised == _BACKFILL)
    return False


def _unquote(value: str) -> str:
    value = value.strip()
    if value[:1] in {'"', "'"}:
        quote = value[0]
        end = value.find(quote, 1)
        if end != -1:
            return value[1:end]
    comment = value.find(' #')
    if comment != -1:
        return value[:comment].rstrip()
    return value
