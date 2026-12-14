"""Settings block on the remote port, after the session check."""

import asyncio
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

import remote_access
from tests.support import HEADERS, REMOTE, remote_app, remote_client
from tests.test_remote_session import local_client

METHODS = ('GET', 'HEAD', 'OPTIONS', 'PUT', 'POST', 'PATCH', 'DELETE')
PAGES = ('/studio', '/workflows', '/vision')
APIS = (
    '/api/settings/vision',
    '/api/settings/workflows',
    '/api/settings/vision/test',
    '/api/settings/vision/retry',
    '/api/studio/config',
    '/api/studio/test',
)
# Review Focus 5: trailing slash and doubled slash still match the block.
ODD_PATHS = (
    ('/workflows/', 'page'),
    ('/api/settings/vision/', 'api'),
    ('/api//settings//vision', 'api'),
    ('/studio//', 'page'),
)
REMOTE_CSP = (
    "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; "
    'frame-ancestors http://therowebots.com:8080'
)
SETTINGS_MESSAGE = 'Settings are not available in Full Studio.'


def session_cookie():
    value = remote_access.mint_session(REMOTE.secret, now=int(time.time()))
    return {'Cookie': f'ps_session={value}'}


def request_headers(path, cookie):
    headers = dict(cookie)
    if path.rstrip('/').endswith('/api/studio/test') or path.endswith('/api/studio/test'):
        headers['X-Portrait-Studio'] = 'connection-test'
    elif '/api/settings/' in path or path.startswith('/api/settings'):
        headers.update(HEADERS)
    return headers


class RemoteSettingsBlockTests(unittest.TestCase):
    def setUp(self):
        self.root_library = None
        self.app = None

    def library_app(self, remote=None):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        library = self.root / 'people'
        library.mkdir()
        self.app = remote_app(library, remote)
        return self.app

    def remote(self, app=None):
        return remote_client(app or self.library_app())

    def test_blocked_requests_get_403_with_session(self):
        """A valid session still cannot read or change settings on the remote port."""
        cookie = session_cookie()
        app = self.library_app()
        with self.remote(app) as client:
            for path in PAGES:
                for method in METHODS:
                    with self.subTest(path=path, method=method):
                        response = client.request(method, path, headers=request_headers(path, cookie))
                        self.assert_page_forbidden(response, method)
            for path in APIS:
                for method in METHODS:
                    with self.subTest(path=path, method=method):
                        response = client.request(method, path, headers=request_headers(path, cookie))
                        self.assert_api_forbidden(response, method)
            for path, kind in ODD_PATHS:
                with self.subTest(path=path, kind=kind):
                    response = client.get(path, headers=request_headers(path, cookie))
                    if kind == 'page':
                        self.assert_page_forbidden(response, 'GET')
                    else:
                        self.assert_api_forbidden(response, 'GET')
        doubled = asyncio.run(call_http(app, '//workflows', cookie['Cookie']))
        self.assertEqual(doubled, 403)
        doubled_api = asyncio.run(call_http(app, '/api//settings/vision/', cookie['Cookie']))
        self.assertEqual(doubled_api, 403)

    def test_open_routes_stay_open(self):
        """Casting and the library scan are not settings-block 403s."""
        cookie = session_cookie()
        with self.remote() as client:
            backfill = client.post(
                '/api/settings/vision/backfill',
                headers=request_headers('/api/settings/vision/backfill', cookie),
            )
            films = client.get('/api/studio/films', headers=cookie)
            people = client.get('/api/people', headers=cookie)
            vision = client.get('/api/people/ada/vision', params={'photo': 'front.png'}, headers=cookie)
        self.assertNotEqual(backfill.status_code, 403)
        self.assertNotEqual(backfill.json().get('status'), 'forbidden')
        self.assertNotEqual(films.status_code, 403)
        self.assertEqual(people.status_code, 200)
        self.assertNotEqual(vision.status_code, 403)

    def test_allow_settings_lifts_the_block(self):
        opened = replace(REMOTE, allow_settings=True)
        cookie = session_cookie()
        with remote_client(self.library_app(opened)) as client:
            for path in PAGES + APIS:
                for method in METHODS:
                    with self.subTest(path=path, method=method):
                        response = client.request(method, path, headers=request_headers(path, cookie))
                        self.assertNotEqual(response.status_code, 403)
                        if method != 'HEAD' and response.content and 'application/json' in response.headers.get('content-type', ''):
                            self.assertNotEqual(response.json().get('status'), 'forbidden')

    def test_local_port_never_blocked(self):
        cookie = session_cookie()
        with local_client(self.library_app()) as client:
            for path in PAGES + APIS + ('/api/studio/films', '/api/people'):
                response = client.get(path, headers=request_headers(path, cookie))
                self.assertNotEqual(response.status_code, 403, path)
                if 'application/json' in response.headers.get('content-type', ''):
                    self.assertNotEqual(response.json().get('status'), 'forbidden')

    def test_block_comes_after_authentication(self):
        with self.remote() as client:
            for path in ('/studio', '/workflows/', '/api/settings/vision', '/api/studio/config'):
                with self.subTest(path=path):
                    page = path.startswith('/studio') or path.startswith('/workflows')
                    headers = {'Accept': 'text/html', 'Sec-Fetch-Dest': 'document'} if page else {}
                    response = client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 401, path)
                    self.assertNotEqual(response.status_code, 403)

    def test_is_blocked_setting_table(self):
        blocked = getattr(remote_access, 'is_blocked_setting', None)
        self.assertTrue(callable(blocked), 'is_blocked_setting is missing')
        cases = (
            ('GET', '/studio', True),
            ('DELETE', '/workflows', True),
            ('HEAD', '/vision/', True),
            ('POST', '//studio', True),
            ('GET', '/workflows//', True),
            ('GET', '/Studio', False),
            ('GET', '/workflows/portrait-upscale-2x.json', False),
            ('GET', '/api/settings', True),
            ('PUT', '/api/settings/vision', True),
            ('POST', '/api/settings/vision/', True),
            ('PATCH', '/api//settings//workflows', True),
            ('GET', '/api/settings/vision/backfill', True),
            ('POST', '/api/settings/vision/backfill', False),
            ('POST', '/api/settings/vision/backfill/', False),
            ('POST', '/api//settings/vision/backfill', False),
            ('POST', '/api/settings/vision/backfills', True),
            ('post', '/api/settings/vision/backfill', True),
            ('GET', '/api/studio/config', True),
            ('HEAD', '/api/studio/config/', True),
            ('POST', '/api/studio/config', True),
            ('POST', '/api/studio/test', True),
            ('GET', '/api/studio/test', True),
            ('DELETE', '/api//studio//test', True),
            ('GET', '/api/studio/films', False),
            ('POST', '/api/studio/films', False),
            ('GET', '/api/studio/testing', False),
            ('GET', '/api/people', False),
            ('GET', '/api/people/ada/vision', False),
            ('GET', '/', False),
            ('GET', '', False),
        )
        for method, path, want in cases:
            with self.subTest(method=method, path=path):
                self.assertIs(blocked(method, path), want)

    def assert_page_forbidden(self, response, method):
        self.assertEqual(response.status_code, 403)
        self.assertIn('text/html', response.headers['content-type'])
        self.assertEqual(response.headers['content-security-policy'], REMOTE_CSP)
        if method != 'HEAD':
            self.assertIn(SETTINGS_MESSAGE, response.text)

    def assert_api_forbidden(self, response, method):
        self.assertEqual(response.status_code, 403)
        self.assertIn('application/json', response.headers['content-type'])
        self.assertEqual(response.headers['content-security-policy'], REMOTE_CSP)
        if method != 'HEAD':
            self.assertEqual(response.json(), {'status': 'forbidden'})


async def call_http(app, path, cookie):
    messages = []

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message):
        messages.append(message)

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0', 'spec_version': '2.3'},
        'http_version': '1.1',
        'method': 'GET',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'headers': [
            (b'host', b'therowebots.com:8081'),
            (b'cookie', cookie.encode()),
        ],
        'client': ('203.0.113.9', 1),
        'server': ('127.0.0.1', 8092),
        'root_path': '',
    }
    await app(scope, receive, send)
    return next(item['status'] for item in messages if item['type'] == 'http.response.start')


if __name__ == '__main__':
    unittest.main()
