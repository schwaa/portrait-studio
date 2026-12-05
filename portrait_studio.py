"""Standalone web app for Portrait Studio."""

import argparse
import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from urllib.request import Request as UpstreamRequest

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from episode_planner import planner_routes
from reference_sets import reference_set_routes
from studio_edits import StudioEditor
from training import training_routes
from vision import Vision, vision_routes
from web_edits import edit_routes
from web_library import MAX_BODY, library_routes
from workflow_settings import workflow_routes

ROOT = Path(__file__).resolve().parent
KEY_VAR = "IMAGINATION_STUDIO_ACCESS_KEY"
FILMS_PATH = "/api/slate/projects"
MAX_RESPONSE = 1024 * 1024
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/connection.js": ("connection.js", "text/javascript; charset=utf-8"),
    "/studio": ("studio-connection.html", "text/html; charset=utf-8"),
    "/library.js": ("library.js", "text/javascript; charset=utf-8"),
    "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
    "/characters/{person_id}": ("character.html", "text/html; charset=utf-8"),
    "/character.js": ("character.js", "text/javascript; charset=utf-8"),
    "/reference-sets.js": ("reference-sets.js", "text/javascript; charset=utf-8"),
    "/edits.js": ("edits.js", "text/javascript; charset=utf-8"),
    "/video-frames.js": ("video-frames.js", "text/javascript; charset=utf-8"),
    "/training.js": ("training.js", "text/javascript; charset=utf-8"),
    "/planner": ("planner.html", "text/html; charset=utf-8"),
    "/planner.js": ("planner.js", "text/javascript; charset=utf-8"),
    "/workflows": ("workflows.html", "text/html; charset=utf-8"),
    "/workflows.js": ("workflows.js", "text/javascript; charset=utf-8"),
    "/workflows/portrait-upscale-2x.json": ("workflows/portrait-upscale-2x.json", "application/json"),
    "/vision": ("vision.html", "text/html; charset=utf-8"),
    "/vision.js": ("vision.js", "text/javascript; charset=utf-8"),
    "/batches": ("batches.html", "text/html; charset=utf-8"),
    "/batches.js": ("batches.js", "text/javascript; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
}


@dataclass(frozen=True)
class StudioConnection:
    url: str = ""
    key: str = field(default="", repr=False)
    auth: str = "required"


def load_connection(path: Path) -> StudioConnection:
    try:
        with path.open("rb") as source:
            config = tomllib.load(source)
    except FileNotFoundError:
        config = {}
    studio = config.get("studio", {})
    if not isinstance(studio, dict):
        raise TypeError("studio must be a TOML table")
    url = studio.get("url", "")
    if not isinstance(url, str):
        raise TypeError("studio.url must be a string")
    url = url.strip()
    if url:
        target = urlsplit(url)
        port = target.port
        if (target.scheme not in {"http", "https"} or not target.hostname
                or port == 0 or target.username is not None or target.password is not None
                or target.path not in {"", "/"} or "?" in url or "#" in url
                or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url):
            raise ValueError("studio.url must be an HTTP(S) origin without credentials, path, query, or fragment")
        url = f"{target.scheme}://{target.netloc}"
    auth = studio.get("auth", "required")
    if auth not in ("required", "none"):
        raise ValueError('studio.auth must be "required" or "none"')
    key = os.getenv(KEY_VAR, "").strip() if auth == "required" else ""
    if key and (not key.isascii() or not key.isprintable()):
        raise ValueError(f"{KEY_VAR} must contain only printable ASCII")
    return StudioConnection(url, key, auth)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_films(opener, url, key=""):
    headers = {"Accept": "application/json"}
    if key:
        headers["X-Studio-Key"] = key
    try:
        with opener.open(UpstreamRequest(url + FILMS_PATH, headers=headers), timeout=5) as response:
            if response.status != 200:
                return response.status, None
            if response.headers.get_content_type() != "application/json":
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


def test_connection(config: StudioConnection) -> dict:
    if not config.url:
        return {"status": "not_configured"}
    opener = build_opener(ProxyHandler({}), NoRedirects())
    try:
        status, films = request_films(opener, config.url)
        if config.auth == "none":
            if status in {401, 403}:
                return {"status": "key_required"}
        elif status in {401, 403}:
            if not config.key:
                return {"status": "key_missing"}
            target = urlsplit(config.url)
            if target.scheme != "https" and target.hostname not in {"127.0.0.1", "::1"}:
                return {"status": "https_required"}
            status, films = request_films(opener, config.url, config.key)
            if status in {401, 403}:
                return {"status": "key_rejected"}
        elif status == 200 and isinstance(films, list):
            return {"status": "key_not_required"}
    except (URLError, OSError):
        return {"status": "unreachable"}
    if status != 200 or not isinstance(films, list) or not all(
        isinstance(film, dict) and isinstance(film.get("id"), str)
        and isinstance(film.get("name"), str) for film in films
    ):
        return {"status": "unexpected_response", "upstream_status": status}
    return {"status": "connected", "films": [{"id": f["id"], "name": f["name"]} for f in films]}


def create_app(config: StudioConnection, library: Path, *, bind_host: str = "127.0.0.1") -> FastAPI:
    app = FastAPI(title="Portrait Studio", docs_url=None, redoc_url=None, max_body_size=MAX_BODY)
    host_pattern = re.compile(rf"(?:localhost|127\.0\.0\.1|{re.escape(bind_host)})(?::[0-9]+)?")

    def asset_handler(filename, content_type):
        body = (ROOT / filename).read_bytes()
        if filename in {'index.html', 'character.html'}:
            fragment = (ROOT / 'video-frame-dialog.html').read_bytes()
            body = body.replace(b'<!-- video-frame-dialog -->', fragment)

        def static_asset():
            return Response(body, media_type=content_type)

        return static_asset

    @app.middleware("http")
    async def require_configured_host(request: Request, call_next):
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or not host_pattern.fullmatch(hosts[0]):
            return JSONResponse({"status": "forbidden"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.get("/api/studio/config")
    def studio_config():
        return {"url": config.url, "auth": config.auth, "key_configured": bool(config.key)}

    @app.post("/api/studio/test")
    def studio_test(request: Request):
        if request.headers.get("X-Portrait-Studio") != "connection-test":
            raise HTTPException(403)
        return test_connection(config)

    @app.get("/api/studio/films")
    def studio_films():
        result = test_connection(config)
        if result["status"] != "connected":
            errors = {
                "not_configured": "Configure Imagination Studio before casting.",
                "unreachable": "Could not reach Imagination Studio.",
            }
            raise HTTPException(502, errors.get(result["status"], "Check the Imagination Studio connection settings."))
        return result["films"]

    for path, (filename, content_type) in ASSETS.items():
        app.add_api_route(path, asset_handler(filename, content_type), methods=["GET"], include_in_schema=False)

    opener = build_opener(ProxyHandler({}), NoRedirects())
    vision = Vision(library, opener)
    studio = StudioEditor(config, opener)
    app.include_router(library_routes(library, vision))
    app.include_router(edit_routes(library, studio, vision))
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
        raise argparse.ArgumentTypeError("use 127.0.0.1 or a private IPv4 LAN address") from error
    if value == "127.0.0.1" or any(
        address in IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        return value
    raise argparse.ArgumentTypeError("use 127.0.0.1 or a private IPv4 LAN address")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.toml")
    parser.add_argument("--host", type=_private_bind_host, default="127.0.0.1",
                        help="bind to a specific trusted private LAN address instead of loopback")
    parser.add_argument("--port", type=int, default=8091)
    data_dir = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    parser.add_argument("--library", type=Path, default=data_dir / "portrait-studio/people")
    args = parser.parse_args()
    try:
        config = load_connection(args.config)
    except tomllib.TOMLDecodeError:
        parser.error("invalid TOML in Portrait Studio config")
    except (TypeError, ValueError):
        parser.error(f"invalid studio.url, studio.auth, or {KEY_VAR}; check the configuration format")
    except OSError:
        parser.error("unable to read Portrait Studio config")
    app = create_app(config, args.library.expanduser(), bind_host=args.host)
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
