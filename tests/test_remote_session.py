"""Remote-port session exchange and port-keyed authentication."""

import asyncio
import base64
import hashlib
import hmac
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi import WebSocket
from fastapi.testclient import TestClient

import remote_access
from tests.support import REMOTE, remote_app, remote_client

NAV = {'Accept': 'text/html,application/xhtml+xml', 'Sec-Fetch-Dest': 'document'}
LOCAL_CSP = (
    "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
REMOTE_CSP = (
    "default-src 'self'; img-src 'self' blob:; object-src 'none'; base-uri 'none'; "
    'frame-ancestors http://therowebots.com:8080'
)
EXPIRED = 'Session expired. Close Full Studio and open it again.'
NONCE = '00112233445566778899aabbccddeeff'
OTHER_NONCE = 'ffeeddccbbaa99887766554433221100'


def local_client(app, port=8091):
    return TestClient(app, base_url=f'http://127.0.0.1:{port}', follow_redirects=False)


def ticket(now=None, nonce=NONCE, secret=None):
    return remote_access.mint_ticket(secret or REMOTE.secret, now=int(time.time()) if now is None else now, nonce=nonce)


def signed(secret, prefix, body):
    payload = json.dumps(body, sort_keys=True, separators=(',', ':')).encode()
    mac = hmac.new(secret, prefix + payload, hashlib.sha256).digest()
    return f'{_b64(payload)}.{_b64(mac)}'


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def http_scope(path, *, query=b'', headers=None, port=8092, client=('203.0.113.9', 1)):
    return {
        'type': 'http',
        'asgi': {'version': '3.0', 'spec_version': '2.3'},
        'http_version': '1.1',
        'method': 'GET',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': query,
        'headers': headers if headers is not None else [(b'host', b'therowebots.com:8081')],
        'client': client,
        'server': ('127.0.0.1', port),
        'root_path': '',
    }


async def call_asgi(app, scope, receive=None):
    messages = []

    async def default_receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message):
        messages.append(message)

    await app(scope, receive or default_receive, send)
    return messages


def status_of(messages):
    return next(item['status'] for item in messages if item['type'] == 'http.response.start')


class RemoteSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self.root / 'people'
        self.library.mkdir()
        self.app = remote_app(self.library)

    def remote(self, app=None, **kwargs):
        return remote_client(app or self.app, **kwargs)

    def test_scope_port_reaches_the_app(self):
        with local_client(self.app) as client:
            self.assertEqual(client.get('/session').status_code, 404)
        with self.remote() as client:
            self.assertEqual(client.get('/session', follow_redirects=False).status_code, 401)

    def test_local_port_needs_no_cookie(self):
        with local_client(self.app) as client:
            response = client.get('/api/people')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-security-policy'], LOCAL_CSP)

    def test_remote_requires_session_on_every_route(self):
        pages = ('/', '/studio', '/workflows', '/vision', '/planner')
        apis = ('/api/people', '/api/people/ada/stills/front.png', '/api/studio/films')
        with self.remote() as client:
            for path in pages:
                with self.subTest(path=path, kind='navigation'):
                    response = client.get(path, headers=NAV)
                    self.assertEqual(response.status_code, 401)
                    self.assertIn('text/html', response.headers['content-type'])
                    self.assertIn(EXPIRED, response.text)
                    self.assertEqual(response.headers['content-security-policy'], REMOTE_CSP)
            for path in apis:
                with self.subTest(path=path, kind='api'):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json(), {'status': 'unauthorized'})
                    self.assertIn('application/json', response.headers['content-type'])
            missing = client.get('/session', follow_redirects=False)
            self.assertEqual(missing.status_code, 401)
            self.assertEqual(missing.json(), {'status': 'unauthorized'})
            posted = client.post('/session', follow_redirects=False)
            self.assertEqual(posted.status_code, 401)
            slashed = client.get('/session/', follow_redirects=False)
            self.assertEqual(slashed.status_code, 401)
            for method in ('HEAD', 'OPTIONS', 'POST'):
                with self.subTest(path='/api/people', method=method):
                    response = client.request(method, '/api/people')
                    self.assertEqual(response.status_code, 401)
            framed = client.get('/api/people', headers={'Sec-Fetch-Dest': 'iframe'})
            self.assertEqual(framed.status_code, 401)
            self.assertIn(EXPIRED, framed.text)
            accepted = client.get('/api/people', headers={'Accept': 'application/json, text/html'})
            self.assertEqual(accepted.status_code, 401)
            self.assertIn(EXPIRED, accepted.text)

    def test_exchange_sets_cookie_and_redirects(self):
        with self.remote() as client:
            response = client.get('/session', params={'ticket': ticket(), 'next': '/'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
        header = response.headers['set-cookie']
        self.assert_session_cookie(header, secure=False)
        value = header.split(';', 1)[0].split('=', 1)[1]
        self.assertTrue(remote_access.session_valid(REMOTE.secret, value, now=int(time.time())))
        with self.remote() as client:
            opened = client.get('/api/people', headers={'Cookie': f'{remote_access.COOKIE_NAME}={value}'})
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.headers['content-security-policy'], REMOTE_CSP)
        with self.remote() as client:
            root = client.get('/', headers={'Cookie': f'{remote_access.COOKIE_NAME}={value}'})
        self.assertEqual(root.status_code, 200)
        self.assertIn('text/html', root.headers['content-type'])

        secure = remote_access.RemoteConfig(
            port=REMOTE.port,
            host=REMOTE.host,
            remote_hosts=REMOTE.remote_hosts,
            frame_ancestors=REMOTE.frame_ancestors,
            secure_cookie=True,
            allow_settings=False,
            secret=REMOTE.secret,
        )
        with self.remote(remote_app(self.library, secure)) as client:
            secured = client.get(
                '/session',
                params={'ticket': ticket(nonce=OTHER_NONCE), 'next': '/'},
                follow_redirects=False,
            )
        self.assertEqual(secured.status_code, 303)
        self.assert_session_cookie(secured.headers['set-cookie'], secure=True)

    def test_ticket_single_use(self):
        minted = ticket()
        with self.remote() as client:
            first = client.get('/session', params={'ticket': minted}, follow_redirects=False)
            second = client.get('/session', params={'ticket': minted}, follow_redirects=False)
        self.assertEqual(first.status_code, 303)
        self.assertEqual(second.status_code, 401)
        self.assertEqual(second.json(), {'status': 'unauthorized'})

    def test_replayed_ticket_navigation_is_expired_page(self):
        """A browser navigation replaying a ticket gets the framable expired page, not JSON."""
        minted = ticket()
        with self.remote() as client:
            first = client.get('/session', params={'ticket': minted, 'next': '/'}, follow_redirects=False)
            self.assertEqual(first.status_code, 303)
            page = client.get(
                '/session', params={'ticket': minted}, headers=NAV, follow_redirects=False,
            )
        self.assertEqual(page.status_code, 401)
        self.assertIn('text/html', page.headers['content-type'])
        self.assertIn(EXPIRED, page.text)
        self.assertEqual(page.headers['referrer-policy'], 'no-referrer')
        self.assertIn('frame-ancestors http://therowebots.com:8080', page.headers['content-security-policy'])
        self.assertNotIn('application/json', page.headers['content-type'])

    def test_replayed_ticket_fetch_stays_json(self):
        """A plain fetch replaying a ticket stays JSON and keeps 401."""
        minted = ticket()
        with self.remote() as client:
            first = client.get('/session', params={'ticket': minted}, follow_redirects=False)
            self.assertEqual(first.status_code, 303)
            fetch = client.get('/session', params={'ticket': minted}, follow_redirects=False)
        self.assertEqual(fetch.status_code, 401)
        self.assertEqual(fetch.json(), {'status': 'unauthorized'})
        self.assertIn('application/json', fetch.headers['content-type'])
        self.assertEqual(fetch.headers['referrer-policy'], 'no-referrer')

    def test_rate_limited_navigation_keeps_429_and_page(self):
        """A rate-limited browser navigation keeps 429 and the expired page."""
        with self.remote(client=('203.0.113.50', 9)) as client:
            for _ in range(10):
                response = client.get('/session', params={'ticket': 'nope'}, follow_redirects=False)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {'status': 'unauthorized'})
            blocked = client.get('/session', params={'ticket': 'nope'}, headers=NAV, follow_redirects=False)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn('text/html', blocked.headers['content-type'])
        self.assertIn(EXPIRED, blocked.text)
        self.assertEqual(blocked.headers['referrer-policy'], 'no-referrer')

    def test_same_ticket_exchanged_twice_at_once(self):
        minted = ticket(nonce='aabbccddeeff00112233445566778899')
        scope = http_scope('/session', query=f'ticket={minted}&next=/'.encode())
        barrier = threading.Barrier(2)
        results = []

        def hit():
            barrier.wait()
            results.append(asyncio.run(call_asgi(self.app, scope)))

        threads = [threading.Thread(target=hit) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(status_of(item) for item in results), [303, 401])

    def test_bad_tickets_401_not_500(self):
        now = int(time.time())
        valid = ticket(now=now)
        flipped = valid[:-1] + ('A' if valid[-1] != 'A' else 'B')
        cases = {
            'empty': '',
            'non-ascii': 'caf\u00e9',
            'bad-padding': valid + '=',
            'wrong-signature': flipped,
            'expired': ticket(now=now - remote_access.TICKET_TTL - 1),
            'wrong-audience': signed(
                REMOTE.secret, b'ticket.v1:',
                {'aud': 'other', 'exp': now + 30, 'nonce': NONCE},
            ),
            'cookie-as-ticket': remote_access.mint_session(REMOTE.secret, now=now),
        }
        with self.remote() as client:
            for name, value in cases.items():
                with self.subTest(ticket=name):
                    response = client.get('/session', params={'ticket': value}, follow_redirects=False)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json(), {'status': 'unauthorized'})
                    self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
            cookie_cases = {
                'empty': '',
                'bad-padding': valid + '=',
                'wrong-signature': flipped,
                'expired': remote_access.mint_session(REMOTE.secret, now=now - remote_access.SESSION_TTL - 1),
                'wrong-audience': signed(
                    REMOTE.secret, b'session.v1:',
                    {'aud': 'other', 'exp': now + remote_access.SESSION_TTL},
                ),
                'ticket-as-cookie': valid,
            }
            for name, value in cookie_cases.items():
                with self.subTest(cookie=name):
                    response = client.get('/api/people', headers={'Cookie': f'ps_session={value}'})
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json(), {'status': 'unauthorized'})
        huge = 'x' * 100_000
        raw_cases = {
            'ticket-100kb': http_scope('/session', query=f'ticket={huge}'.encode()),
            'cookie-100kb': http_scope('/api/people', headers=[
                (b'host', b'therowebots.com:8081'),
                (b'cookie', b'ps_session=' + huge.encode()),
            ]),
            'cookie-non-ascii': http_scope('/api/people', headers=[
                (b'host', b'therowebots.com:8081'),
                (b'cookie', 'ps_session=caf\u00e9'.encode()),
            ]),
        }
        for name, scope in raw_cases.items():
            with self.subTest(raw=name):
                self.assertEqual(status_of(asyncio.run(call_asgi(self.app, scope))), 401)

    def test_host_allowlist(self):
        minted = ticket()
        odd = (
            ('two-hosts', [('Host', 'therowebots.com:8081'), ('Host', 'therowebots.com:8081')]),
            ('upper-case', {'Host': 'THEROWEBOTS.COM:8081'}),
            ('trailing-dot', {'Host': 'therowebots.com.:8081'}),
            ('missing-port', {'Host': 'therowebots.com'}),
            ('wrong-port', {'Host': 'therowebots.com:8082'}),
        )
        with self.remote() as client:
            for name, headers in odd:
                with self.subTest(host=name):
                    response = client.get(
                        '/session', params={'ticket': minted}, headers=headers, follow_redirects=False,
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {'status': 'forbidden'})
                    leaked = response.text + ''.join(response.headers.values())
                    self.assertNotIn('therowebots.com:8081', leaked)
                    self.assertEqual(response.headers['content-security-policy'], REMOTE_CSP)
            passed = client.get('/api/people')
            self.assertEqual(passed.status_code, 401)
            exchanged = client.get('/session', params={'ticket': minted, 'next': '/'}, follow_redirects=False)
        self.assertEqual(exchanged.status_code, 303)

    def test_next_is_sanitised_in_redirect(self):
        with self.remote() as client:
            response = client.get(
                '/session', params={'ticket': ticket(), 'next': '//evil'}, follow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/')

    def test_rate_limit(self):
        with self.remote(client=('203.0.113.8', 9)) as client:
            for _ in range(10):
                response = client.get('/session', params={'ticket': 'nope'}, follow_redirects=False)
                self.assertEqual(response.status_code, 401)
            blocked = client.get(
                '/session', params={'ticket': ticket(nonce=OTHER_NONCE)}, follow_redirects=False,
            )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json(), {'status': 'unauthorized'})
        with self.remote(client=('198.51.100.7', 9)) as other:
            spared = other.get('/session', params={'ticket': 'nope'}, follow_redirects=False)
        self.assertEqual(spared.status_code, 401)

    def test_remote_csp_frame_ancestors(self):
        with local_client(self.app) as client:
            local = client.get('/api/people')
            local_denied = client.get('/api/people', headers={'Host': 'example.test'})
        self.assertEqual(local.headers['content-security-policy'], LOCAL_CSP)
        self.assertEqual(local_denied.headers['content-security-policy'], LOCAL_CSP)
        with self.remote() as client:
            denied = client.get('/api/people')
            forbidden = client.get('/api/people', headers={'Host': 'evil.test:1'})
            response = client.get('/session', params={'ticket': ticket(), 'next': '/'}, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            cookie = response.headers['set-cookie'].split(';', 1)[0]
            opened = client.get('/api/people', headers={'Cookie': cookie})
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.headers['content-security-policy'], REMOTE_CSP)
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden.headers['content-security-policy'], REMOTE_CSP)
        self.assertEqual(opened.headers['content-security-policy'], REMOTE_CSP)
        self.assertEqual(opened.headers['x-content-type-options'], 'nosniff')
        swapped = opened.headers['content-security-policy'].replace(
            'frame-ancestors http://therowebots.com:8080', "frame-ancestors 'none'",
        )
        self.assertEqual(swapped, local.headers['content-security-policy'])

    def test_cookie_ignored_on_local_port(self):
        minted = ticket()
        session = remote_access.mint_session(REMOTE.secret, now=int(time.time()))
        cookie = {'Cookie': f'ps_session={session}'}
        with local_client(self.app) as client:
            self.assertEqual(client.get('/api/people', headers=cookie).status_code, 200)
            self.assertEqual(
                client.get('/api/people', headers=cookie).headers['content-security-policy'], LOCAL_CSP,
            )
            exchange = client.get('/session', params={'ticket': minted, 'next': '/'}, headers=cookie)
            self.assertEqual(exchange.status_code, 404)
            denied = client.get('/api/people', headers={**cookie, 'Host': 'therowebots.com:8081'})
        self.assertEqual(denied.status_code, 403)
        self.assertIn("frame-ancestors 'none'", denied.headers['content-security-policy'])

    def test_remote_websocket_without_session_is_refused(self):
        # Distinct from the guard's 1008 and from an unmatched route's 1000, so a
        # guard that always closed would not satisfy the accepted branch.
        @self.app.websocket('/ws-probe')
        async def probe(websocket: WebSocket):
            await websocket.close(1001)

        refused = asyncio.run(call_asgi(self.app, self.websocket_scope(), self.websocket_receive()))
        self.assertEqual(refused[0], {'type': 'websocket.close', 'code': 1008})
        foreign = asyncio.run(call_asgi(
            self.app,
            self.websocket_scope(headers=[(b'host', b'evil.test:1')]),
            self.websocket_receive(),
        ))
        self.assertEqual(foreign[0].get('code'), 1008)
        session = remote_access.mint_session(REMOTE.secret, now=int(time.time()))
        accepted = asyncio.run(call_asgi(
            self.app,
            self.websocket_scope(path='/ws-probe', headers=[
                (b'host', b'therowebots.com:8081'),
                (b'cookie', f'ps_session={session}'.encode()),
            ]),
            self.websocket_receive(),
        ))
        self.assertEqual(accepted[0], {'type': 'websocket.close', 'code': 1001, 'reason': ''})
        local = asyncio.run(call_asgi(
            self.app, self.websocket_scope(path='/ws-probe', port=8091), self.websocket_receive(),
        ))
        self.assertEqual(local[0], {'type': 'websocket.close', 'code': 1001, 'reason': ''})

    def test_http_and_websocket_take_the_last_session_cookie(self):
        valid = remote_access.mint_session(REMOTE.secret, now=int(time.time()))
        last_valid = f'ps_session=not-a-session; ps_session={valid}'
        last_invalid = f'ps_session={valid}; ps_session=not-a-session'
        with self.remote() as client:
            self.assertEqual(client.get('/api/people', headers={'Cookie': last_valid}).status_code, 200)
            self.assertEqual(client.get('/api/people', headers={'Cookie': last_invalid}).status_code, 401)
        forwarded = {'type': 'websocket.close', 'code': 1001, 'reason': ''}

        @self.app.websocket('/ws-cookie')
        async def probe(websocket: WebSocket):
            await websocket.close(1001)

        accepted = asyncio.run(call_asgi(
            self.app,
            self.websocket_scope(path='/ws-cookie', headers=[
                (b'host', b'therowebots.com:8081'),
                (b'cookie', last_valid.encode()),
            ]),
            self.websocket_receive(),
        ))
        refused = asyncio.run(call_asgi(
            self.app,
            self.websocket_scope(path='/ws-cookie', headers=[
                (b'host', b'therowebots.com:8081'),
                (b'cookie', last_invalid.encode()),
            ]),
            self.websocket_receive(),
        ))
        self.assertEqual(accepted[0], forwarded)
        self.assertEqual(refused[0], {'type': 'websocket.close', 'code': 1008})

    def test_empty_frame_ancestors_csp_is_none(self):
        empty = remote_access.RemoteConfig(
            port=REMOTE.port,
            host=REMOTE.host,
            remote_hosts=REMOTE.remote_hosts,
            frame_ancestors=(),
            allow_settings=False,
            secret=REMOTE.secret,
        )
        session = remote_access.mint_session(REMOTE.secret, now=int(time.time()))
        with self.remote(remote_app(self.library, empty)) as client:
            response = client.get('/api/people', headers={'Cookie': f'ps_session={session}'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-security-policy'], LOCAL_CSP)

    def assert_session_cookie(self, header, *, secure):
        parts = [part.strip() for part in header.split(';')]
        self.assertTrue(parts[0].startswith('ps_session='))
        self.assertIn('HttpOnly', parts)
        self.assertIn('SameSite=Lax', parts)
        self.assertIn('Path=/', parts)
        self.assertIn('Max-Age=28800', parts)
        self.assertEqual(secure, 'Secure' in parts)

    def websocket_scope(self, *, port=8092, path='/api/people', headers=None):
        return {
            'type': 'websocket',
            'asgi': {'version': '3.0', 'spec_version': '2.3'},
            'http_version': '1.1',
            'scheme': 'ws',
            'path': path,
            'raw_path': path.encode(),
            'query_string': b'',
            'headers': headers if headers is not None else [(b'host', b'therowebots.com:8081')],
            'client': ('203.0.113.9', 1),
            'server': ('127.0.0.1', port),
            'subprotocols': [],
            'root_path': '',
        }

    def websocket_receive(self):
        async def receive():
            return {'type': 'websocket.connect'}

        return receive


if __name__ == '__main__':
    unittest.main()
