"""Standalone web app for Portrait Studio."""

import argparse
import json
import logging
import os
import re
import socket
import tomllib
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from urllib.request import Request as UpstreamRequest

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from episode_planner import planner_routes
from provider_http import TRANSPORT_ERRORS
from reference_sets import reference_set_routes
from remote_access import RedactTicket, RemoteConfig, load_remote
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

    def guarded(response, path):
        media = path.startswith('/api/people/') and '/stills/' in path
        response.headers['Cache-Control'] = 'no-cache' if media else 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.middleware('http')
    async def require_configured_host(request: Request, call_next):
        hosts = request.headers.getlist('host')
        if len(hosts) != 1 or not host_pattern.fullmatch(hosts[0]):
            return guarded(JSONResponse({'status': 'forbidden'}, status_code=403), request.url.path)
        return guarded(await call_next(request), request.url.path)

    if remote is not None:
        @app.middleware('http')
        async def remote_port_unavailable(request: Request, call_next):
            server = request.scope.get('server')
            if isinstance(server, (list, tuple)) and len(server) > 1 and server[1] == remote.port:
                response = JSONResponse({'status': 'unavailable'}, status_code=503)
                response.headers['X-Content-Type-Options'] = 'nosniff'
                response.headers['Cache-Control'] = 'no-store'
                return response
            return await call_next(request)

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
    sockets = [_bind_socket(args.host, args.port)]
    try:
        if remote is not None:
            sockets.append(_bind_socket(remote.host, remote.port))
    except BaseException:
        for sock in sockets:
            sock.close()
        raise
    server = uvicorn.Config(app, proxy_headers=False)
    _install_ticket_redaction()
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
