"""Standalone web app for Portrait Studio."""

import argparse
import json
import logging
import os
import re
import socket
import time
import tomllib
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from urllib.request import Request as UpstreamRequest

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import Headers
from starlette.requests import cookie_parser

from episode_planner import planner_routes
from provider_http import TRANSPORT_ERRORS
from reference_sets import reference_set_routes
from remote_access import (
    COOKIE_NAME,
    SESSION_TTL,
    FailureLimiter,
    NonceStore,
    RedactTicket,
    RemoteConfig,
    TicketError,
    is_blocked_setting,
    load_remote,
    mint_session,
    safe_next,
    session_valid,
    verify_ticket,
)
from studio_edits import StudioEditor
from training import training_routes
from urls import remote_key_requires_https, validated_origin
from vision import Vision, vision_routes
from web_edits import edit_routes
from web_library import MAX_BODY, library_routes
from workflow_settings import workflow_routes

ROOT = Path(__file__).resolve().parent
KEY_VAR = 'IMAGINATION_STUDIO_ACCESS_KEY'
FILMS_PATH = '/api/slate/projects'
MAX_RESPONSE = 1024 * 1024
_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json',
}
# Served pages whose URL is not the filename. Every other allowlisted file is served at /<name>.
_PAGES = {
    '/': 'index.html',
    '/studio': 'studio-connection.html',
    '/characters/{person_id}': 'character.html',
    '/planner': 'planner.html',
    '/workflows': 'workflows.html',
    '/vision': 'vision.html',
    '/batches': 'batches.html',
}
# Allowlist only. video-frame-dialog.html is inlined into pages and is not a route.
_ROOT_FILES = (
    'index.html', 'studio-connection.html', 'character.html', 'planner.html', 'workflows.html',
    'vision.html', 'batches.html', 'studio.css', 'ui.js', 'connection.js', 'library.js',
    'character.js', 'photos.js', 'jobs.js', 'upscale.js', 'edits.js', 'reference-sets.js',
    'cast.js', 'video-frames.js', 'training.js', 'planner.js', 'workflows.js', 'vision.js',
    'batches.js',
)
_WORKFLOW_GRAPHS = (
    'workflows/portrait-upscale-2x.json',
    'workflows/qwen-edit-2509-outfit.json',
)


def _asset_type(name):
    return _TYPES[Path(name).suffix]


def _assets():
    files = set(_ROOT_FILES)
    assets = {}
    for route, name in _PAGES.items():
        if name not in files:
            raise RuntimeError(f'page {route} is not in the static allowlist')
        assets[route] = (name, _asset_type(name))
    for name in _ROOT_FILES:
        if name.endswith(('.js', '.css')):
            assets[f'/{name}'] = (name, _asset_type(name))
    for name in _WORKFLOW_GRAPHS:
        assets[f'/{name}'] = (name, _asset_type(name))
    return assets


ASSETS = _assets()


@dataclass(frozen=True)
class StudioConnection:
    url: str = ''
    key: str = field(default='', repr=False)
    auth: str = 'required'


def load_connection(path: Path) -> StudioConnection:
    try:
        with path.open('rb') as source:
            config = tomllib.load(source)
    except FileNotFoundError:
        config = {}
    studio = config.get('studio', {})
    if not isinstance(studio, dict):
        raise TypeError('studio must be a TOML table')
    url = studio.get('url', '')
    if not isinstance(url, str):
        raise TypeError('studio.url must be a string')
    try:
        url = validated_origin(url)
    except ValueError as error:
        raise ValueError('studio.url must be an HTTP(S) origin without credentials, path, query, or fragment') from error
    auth = studio.get('auth', 'required')
    if auth not in ('required', 'none'):
        raise ValueError('studio.auth must be "required" or "none"')
    key = os.getenv(KEY_VAR, '').strip() if auth == 'required' else ''
    if key and (not key.isascii() or not key.isprintable()):
        raise ValueError(f'{KEY_VAR} must contain only printable ASCII')
    return StudioConnection(url, key, auth)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_films(opener, url, key=''):
    headers = {'Accept': 'application/json'}
    if key:
        headers['X-Studio-Key'] = key
    try:
        with opener.open(UpstreamRequest(url + FILMS_PATH, headers=headers), timeout=5) as response:
            if response.status != 200:
                return response.status, None
            if response.headers.get_content_type() != 'application/json':
                return 200, None
            data = response.read(MAX_RESPONSE + 1)
    except HTTPError as error:
        with error:
            return error.code, None
    if len(data) > MAX_RESPONSE:
        return 200, None
    try:
        return 200, json.loads(data)
    except (ValueError, RecursionError):
        return 200, None


def probe_connection(config: StudioConnection, opener) -> dict:
    if not config.url:
        return {'status': 'not_configured'}
    try:
        status, films = request_films(opener, config.url)
        if config.auth == 'none':
            if status in {401, 403}:
                return {'status': 'key_required'}
        elif status in {401, 403}:
            if not config.key:
                return {'status': 'key_missing'}
            if remote_key_requires_https(config.url):
                return {'status': 'https_required'}
            status, films = request_films(opener, config.url, config.key)
            if status in {401, 403}:
                return {'status': 'key_rejected'}
        elif status == 200 and isinstance(films, list):
            return {'status': 'key_not_required'}
    except TRANSPORT_ERRORS:
        return {'status': 'unreachable'}
    if status != 200 or not isinstance(films, list) or not all(
        isinstance(film, dict) and isinstance(film.get('id'), str)
        and isinstance(film.get('name'), str) for film in films
    ):
        return {'status': 'unexpected_response', 'upstream_status': status}
    return {'status': 'connected', 'films': [{'id': f['id'], 'name': f['name']} for f in films]}


_EXPIRED_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Session expired</title></head>'
    '<body><p>Session expired. Close Full Studio and open it again.</p></body></html>'
)
_SETTINGS_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Settings unavailable</title></head>'
    '<body><p>Settings are not available in Full Studio.</p></body></html>'
)


def _on_remote_port(scope, remote) -> bool:
    if remote is None:
        return False
    server = scope.get('server')
    return isinstance(server, (list, tuple)) and len(server) > 1 and server[1] == remote.port


def session_cookie(headers) -> str:
    """Last ps_session wins, the same rule Starlette uses for request.cookies."""
    cookies = {}
    for raw in headers.getlist('cookie'):
        cookies.update(cookie_parser(raw))
    return cookies.get(COOKIE_NAME, '')


def _wants_html(headers) -> bool:
    if headers.get('sec-fetch-dest') in {'document', 'iframe'}:
        return True
    return 'text/html' in headers.get('accept', '')


def _unauthorized(headers):
    if _wants_html(headers):
        return Response(_EXPIRED_PAGE, status_code=401, media_type='text/html; charset=utf-8')
    return JSONResponse({'status': 'unauthorized'}, status_code=401)


def _session_denied(headers, status_code):
    """Ticket exchange failure: same navigation rule as other 401s, status unchanged."""
    if _wants_html(headers):
        response = Response(_EXPIRED_PAGE, status_code=status_code, media_type='text/html; charset=utf-8')
    else:
        response = JSONResponse({'status': 'unauthorized'}, status_code=status_code)
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


class _RemoteScopeGuard:
    """Refuse non-HTTP scopes on the remote port unless the session cookie is valid."""

    def __init__(self, app, remote):
        self.app = app
        self.remote = remote

    async def __call__(self, scope, receive, send):
        if scope.get('type') in {'http', 'lifespan'} or not _on_remote_port(scope, self.remote):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hosts = headers.getlist('host')
        cookie = session_cookie(headers)
        allowed = len(hosts) == 1 and hosts[0] in self.remote.remote_hosts
        signed_in = session_valid(self.remote.secret, cookie, now=int(time.time()))
        if allowed and signed_in:
            await self.app(scope, receive, send)
            return
        if scope.get('type') == 'websocket':
            await send({'type': 'websocket.close', 'code': 1008})


def create_app(
    config: StudioConnection,
    library: Path,
    *,
    bind_host: str = '127.0.0.1',
    remote: RemoteConfig | None = None,
) -> FastAPI:
    app = FastAPI(title='Portrait Studio', docs_url=None, redoc_url=None, max_body_size=MAX_BODY)
    host_pattern = re.compile(rf'(?:localhost|127\.0\.0\.1|{re.escape(bind_host)})(?::[0-9]+)?')

    def asset_handler(filename, content_type):
        def static_asset():
            body = (ROOT / filename).read_bytes()
            if filename in {'index.html', 'character.html'}:
                fragment = (ROOT / 'video-frame-dialog.html').read_bytes()
                body = body.replace(b'<!-- video-frame-dialog -->', fragment)
            return Response(body, media_type=content_type)

        return static_asset

    nonces = NonceStore()
    limiter = FailureLimiter()
    remote_ancestors = "'none'" if remote is None else ' '.join(remote.frame_ancestors) or "'none'"

    def guarded(response, path, ancestors="'none'"):
        media = path.startswith('/api/people/') and '/stills/' in path
        response.headers['Cache-Control'] = 'no-cache' if media else 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; "
            f'frame-ancestors {ancestors}'
        )
        return response

    async def remote_request(request: Request, call_next):
        path = request.scope.get('path', request.url.path)
        hosts = request.headers.getlist('host')
        if len(hosts) != 1 or hosts[0] not in remote.remote_hosts:
            return guarded(JSONResponse({'status': 'forbidden'}, status_code=403), path, remote_ancestors)
        if request.method != 'GET' or path != '/session':
            if not session_valid(remote.secret, session_cookie(request.headers), now=int(time.time())):
                return guarded(_unauthorized(request.headers), path, remote_ancestors)
            if not remote.allow_settings and is_blocked_setting(request.method, path):
                return guarded(_settings_forbidden(path), path, remote_ancestors)
        return guarded(await call_next(request), path, remote_ancestors)

    def _settings_forbidden(path: str):
        if '/api/' in re.sub(r'/+', '/', path):
            return JSONResponse({'status': 'forbidden'}, status_code=403)
        return Response(_SETTINGS_PAGE, status_code=403, media_type='text/html; charset=utf-8')

    @app.middleware('http')
    async def require_configured_host(request: Request, call_next):
        if _on_remote_port(request.scope, remote):
            return await remote_request(request, call_next)
        hosts = request.headers.getlist('host')
        if len(hosts) != 1 or not host_pattern.fullmatch(hosts[0]):
            return guarded(JSONResponse({'status': 'forbidden'}, status_code=403), request.url.path)
        return guarded(await call_next(request), request.url.path)

    @app.get('/session', include_in_schema=False)
    def exchange_session(request: Request, ticket: str = '', next: str = ''):
        if remote is None or not _on_remote_port(request.scope, remote):
            raise HTTPException(404)
        now = time.time()
        client = request.client.host if request.client is not None else ''
        if limiter.blocked(client, now):
            return _session_denied(request.headers, 429)
        try:
            nonce, exp = verify_ticket(remote.secret, ticket, now=int(now))
            if not nonces.claim(nonce, exp, int(now)):
                raise TicketError('rejected')
        except TicketError:
            limiter.record(client, now)
            return _session_denied(request.headers, 401)
        response = RedirectResponse(safe_next(next), status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            mint_session(remote.secret, now=int(now)),
            max_age=SESSION_TTL,
            httponly=True,
            samesite='Lax',
            path='/',
            secure=remote.secure_cookie,
        )
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    if remote is not None:
        app.add_middleware(_RemoteScopeGuard, remote=remote)

    @app.get('/api/studio/config')
    def studio_config():
        return {'url': config.url, 'auth': config.auth, 'key_configured': bool(config.key)}

    @app.post('/api/studio/test')
    def studio_test(request: Request):
        if request.headers.get('X-Portrait-Studio') != 'connection-test':
            raise HTTPException(403)
        return probe_connection(config, opener)

    @app.get('/api/studio/films')
    def studio_films():
        result = probe_connection(config, opener)
        if result['status'] != 'connected':
            errors = {
                'not_configured': 'Configure Imagination Studio before casting.',
                'unreachable': 'Could not reach Imagination Studio.',
            }
            raise HTTPException(502, errors.get(result['status'], 'Check the Imagination Studio connection settings.'))
        return result['films']

    for path, (filename, content_type) in ASSETS.items():
        app.add_api_route(path, asset_handler(filename, content_type), methods=['GET'], include_in_schema=False)

    opener = build_opener(ProxyHandler({}), NoRedirects())
    vision = Vision(library, opener)
    studio = StudioEditor(config, opener)
    app.include_router(library_routes(library, vision))
    for router in edit_routes(library, studio, vision):
        app.include_router(router)
    app.include_router(reference_set_routes(library, studio))
    app.include_router(vision_routes(vision))
    app.include_router(planner_routes(library, studio))
    app.include_router(workflow_routes(library))
    app.include_router(training_routes(library, studio))
    return app


def _private_bind_host(value: str) -> str:
    try:
        address = IPv4Address(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError('use 127.0.0.1 or a private IPv4 LAN address') from error
    if value == '127.0.0.1' or any(
        address in IPv4Network(network) for network in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
    ):
        return value
    raise argparse.ArgumentTypeError('use 127.0.0.1 or a private IPv4 LAN address')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'config.toml')
    parser.add_argument('--host', type=_private_bind_host, default='127.0.0.1',
                        help='bind to a specific trusted private LAN address instead of loopback')
    parser.add_argument('--port', type=int, default=8091)
    data_dir = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share')
    parser.add_argument('--library', type=Path, default=data_dir / 'portrait-studio/people')
    args = parser.parse_args()
    try:
        config = load_connection(args.config)
        remote = load_remote(args.config, local_port=args.port)
    except tomllib.TOMLDecodeError as error:
        parser.error(f'invalid TOML in Portrait Studio config: {error}')
    except (TypeError, ValueError) as error:
        parser.error(str(error))
    except OSError as error:
        parser.error(f'unable to read Portrait Studio config: {error}')
    app = create_app(config, args.library.expanduser().resolve(), bind_host=args.host, remote=remote)
    sockets = []
    try:
        sockets.append(_bind_socket(args.host, args.port))
        if remote is not None:
            sockets.append(_bind_socket(remote.host, remote.port))
        server = uvicorn.Config(app, proxy_headers=False)
        _install_ticket_redaction()
    except BaseException:
        for sock in sockets:
            sock.close()
        raise
    uvicorn.Server(server).run(sockets=sockets)


def _bind_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(2048)
    except BaseException:
        sock.close()
        raise
    return sock


def _install_ticket_redaction() -> None:
    # Config() already ran dictConfig, which replaces handlers but keeps logger filters.
    # AccessFormatter reads record.args while formatting, so the logger filter redacts in time.
    access = logging.getLogger('uvicorn.access')
    if not any(isinstance(item, RedactTicket) for item in access.filters):
        access.addFilter(RedactTicket())


if __name__ == '__main__':
    main()
