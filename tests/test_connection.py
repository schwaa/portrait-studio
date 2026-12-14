import io
import json
import os
import socket
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from portrait_studio import FILMS_PATH, KEY_VAR, create_app, load_connection, main
from tests.support import QuietHandler, serving

FIXTURE_KEY = "synthetic-only-key"


def fake_studio(*, films=(), require_key=True, redirect=""):
    seen = []

    class Studio(QuietHandler):
        def do_GET(self):
            key = self.headers.get("X-Studio-Key")
            seen.append((self.path, key))
            if self.path != FILMS_PATH:
                self.send_error(404)
            elif require_key and key != FIXTURE_KEY:
                self.send_error(401)
            elif redirect:
                self.send_response(302)
                self.send_header("Location", redirect)
                self.end_headers()
            else:
                self.send(films)

    return ThreadingHTTPServer(("127.0.0.1", 0), Studio), seen


def request(client, method="POST", path="/api/studio/test", *, headers=None):
    response = client.request(method, path, headers={"X-Portrait-Studio": "connection-test"} if headers is None else headers)
    return response.status_code, response.json()


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.config_path = Path(temp) / "config.toml"
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def app(self, url=None, key="", auth="required"):
        if url is not None:
            self.config_path.write_text(
                f"[studio]\nurl = {json.dumps(url)}\nauth = {json.dumps(auth)}\n", encoding="utf-8",
            )
        with patch.dict(os.environ, {KEY_VAR: key}):
            return TestClient(create_app(load_connection(self.config_path), self.config_path.parent / "people"),
                              base_url="http://localhost")

    def test_unset_url(self):
        with self.app(key=FIXTURE_KEY) as port:
            self.assertEqual(request(port)[1], {"status": "not_configured"})

    def test_local_config_selects_destination_and_only_returns_film_details(self):
        first, first_seen = fake_studio(films=[{"id": "film-1", "name": "Synthetic Film", "private": "omit"}])
        second, second_seen = fake_studio()
        with serving(first) as first_port, serving(second) as second_port:
            for studio_port, films in [(first_port, [{"id": "film-1", "name": "Synthetic Film"}]), (second_port, [])]:
                url = f"http://127.0.0.1:{studio_port}"
                with self.app(url + "/", FIXTURE_KEY) as port:
                    status, config = request(port, "GET", "/api/studio/config")
                    self.assertEqual(status, 200)
                    self.assertEqual(config, {"url": url, "auth": "required", "key_configured": True})
                    self.assertEqual(request(port), (200, {"status": "connected", "films": films}))
        for seen in (first_seen, second_seen):
            self.assertEqual(seen, [(FILMS_PATH, None), (FILMS_PATH, FIXTURE_KEY)])

    def test_missing_and_incorrect_keys(self):
        studio, seen = fake_studio()
        with serving(studio) as studio_port:
            url = f"http://127.0.0.1:{studio_port}"
            for key, expected in [("", "key_missing"), ("bad", "key_rejected")]:
                with self.app(url, key) as port:
                    self.assertEqual(request(port)[1], {"status": expected})
        self.assertEqual(seen, [(FILMS_PATH, None), (FILMS_PATH, None), (FILMS_PATH, "bad")])

    def test_open_studio_does_not_receive_key(self):
        studio, seen = fake_studio(require_key=False)
        with serving(studio) as studio_port, self.app(f"http://127.0.0.1:{studio_port}", FIXTURE_KEY) as port:
            self.assertEqual(request(port)[1], {"status": "key_not_required"})
        self.assertEqual(seen, [(FILMS_PATH, None)])

    def test_keyless_http_connects_and_ignores_environment_key(self):
        films = [{"id": "film-1", "name": "Synthetic Film"}]
        studio, seen = fake_studio(films=films, require_key=False)
        with serving(studio) as studio_port:
            url = f"http://localhost:{studio_port}"
            with self.app(url, FIXTURE_KEY, auth="none") as port:
                self.assertEqual(request(port), (200, {"status": "connected", "films": films}))
                self.assertEqual(request(port, "GET", "/api/studio/config")[1],
                                 {"url": url, "auth": "none", "key_configured": False})
        self.assertEqual(seen, [(FILMS_PATH, None)])

    def test_keyless_mode_does_not_try_key_when_studio_rejects_it(self):
        studio, seen = fake_studio()
        with serving(studio) as studio_port, self.app(f"http://localhost:{studio_port}", FIXTURE_KEY, auth="none") as port:
            self.assertEqual(request(port)[1], {"status": "key_required"})
        self.assertEqual(seen, [(FILMS_PATH, None)])

    def test_rejected_host_and_header_never_reach_studio(self):
        studio, seen = fake_studio()
        with serving(studio) as studio_port, self.app(f"http://127.0.0.1:{studio_port}", FIXTURE_KEY) as port:
            self.assertEqual(request(port, headers={})[0], 403)
            self.assertEqual(request(port, headers={"X-Portrait-Studio": "connection-test", "Host": "example.test"})[0], 403)
        self.assertEqual(seen, [])

    def test_authenticated_redirect_does_not_forward_key(self):
        destination, seen = fake_studio()
        with serving(destination) as target:
            studio, _ = fake_studio(redirect=f"http://127.0.0.1:{target}{FILMS_PATH}")
            with serving(studio) as source, self.app(f"http://127.0.0.1:{source}", FIXTURE_KEY) as port:
                self.assertEqual(request(port)[1], {"status": "unexpected_response", "upstream_status": 302})
        self.assertEqual(seen, [])

    def test_plain_http_nonliteral_loopback_never_receives_key(self):
        studio, seen = fake_studio()
        with serving(studio) as studio_port, self.app(f"http://localhost:{studio_port}", FIXTURE_KEY) as port:
            self.assertEqual(request(port)[1], {"status": "https_required"})
        self.assertEqual(seen, [(FILMS_PATH, None)])

    def test_unreachable_studio(self):
        with socket.socket() as closed_to_connections:
            closed_to_connections.bind(("127.0.0.1", 0))
            studio_port = closed_to_connections.getsockname()[1]
            with self.app(f"http://127.0.0.1:{studio_port}") as port:
                self.assertEqual(request(port)[1], {"status": "unreachable"})

    def test_malformed_film_list_is_not_success(self):
        studio, _ = fake_studio(films=[{"id": "film-1"}])
        with serving(studio) as studio_port, self.app(f"http://127.0.0.1:{studio_port}", FIXTURE_KEY) as port:
            self.assertEqual(request(port)[1], {"status": "unexpected_response", "upstream_status": 200})

    def test_rejected_host_keeps_security_headers(self):
        with self.app() as client:
            response = client.get('/api/people', headers={'Host': 'example.test'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
        self.assertIn("frame-ancestors 'none'", response.headers['content-security-policy'])
        self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_config_errors_keep_the_specific_reason(self):
        self.config_path.write_text('[studio]\nurl = 1\n', encoding='utf-8')
        with (
            patch('sys.argv', ['portrait_studio', '--config', str(self.config_path)]),
            patch('sys.stderr', new_callable=io.StringIO) as err,
            self.assertRaises(SystemExit) as raised,
        ):
            main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn('studio.url must be a string', err.getvalue())

    def test_library_argument_is_resolved(self):
        seen = {}

        def capture(config, library, bind_host='127.0.0.1', remote=None):
            seen['library'] = library
            return create_app(config, library, bind_host=bind_host, remote=remote)

        def stop(server, sockets=None):
            for sock in sockets or []:
                sock.close()

        argv = ['portrait_studio', '--config', str(self.config_path), '--library', '.', '--port', '18094']
        with (
            patch('sys.argv', argv),
            patch('portrait_studio.uvicorn.Server.run', stop),
            patch('portrait_studio.create_app', side_effect=capture),
        ):
            main()
        self.assertEqual(seen['library'], Path('.').resolve())
        self.assertTrue(seen['library'].is_absolute())
