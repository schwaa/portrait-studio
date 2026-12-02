"""Standalone, local-only Imagination Studio connection screen."""

import argparse
import json
import os
import tomllib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
KEY_VAR = "IMAGINATION_STUDIO_ACCESS_KEY"
FILMS_PATH = "/api/slate/projects"
MAX_RESPONSE = 1024 * 1024
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/connection.js": ("connection.js", "text/javascript; charset=utf-8"),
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
        with opener.open(Request(url + FILMS_PATH, headers=headers), timeout=5) as response:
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


def make_server(config: StudioConnection, port: int) -> ThreadingHTTPServer:
    assets = {path: ((ROOT / filename).read_bytes(), content_type)
              for path, (filename, content_type) in ASSETS.items()}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, content_type="application/json"):
            if isinstance(body, dict):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def allowed_host(self):
            port = self.server.server_port
            if self.headers.get_all("Host") not in ([f"127.0.0.1:{port}"], [f"localhost:{port}"]):
                self.reply(403, {"status": "forbidden"})
                return False
            return True

        def do_GET(self):
            if not self.allowed_host():
                return
            if self.path in assets:
                self.reply(200, *assets[self.path])
            elif self.path == "/api/studio/config":
                self.reply(200, {"url": config.url, "auth": config.auth, "key_configured": bool(config.key)})
            else:
                self.reply(404, {"status": "not_found"})

        def do_POST(self):
            if not self.allowed_host():
                return
            if self.path != "/api/studio/test":
                self.reply(404, {"status": "not_found"})
            elif self.headers.get("X-Portrait-Studio") != "connection-test":
                self.reply(403, {"status": "forbidden"})
            else:
                self.reply(200, test_connection(config))

        def log_request(self, code="-", size="-"):
            pass
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.toml")
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    try:
        config = load_connection(args.config)
    except tomllib.TOMLDecodeError:
        parser.error("invalid TOML in Portrait Studio config")
    except (TypeError, ValueError):
        parser.error(f"invalid studio.url, studio.auth, or {KEY_VAR}; check the configuration format")
    except OSError:
        parser.error("unable to read Portrait Studio config")
    with make_server(config, args.port) as server:
        print(f"Portrait Studio: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
