"""Remote access configuration and the fail-closed second listener."""

import io
import logging
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import remote_access
from portrait_studio import StudioConnection, create_app, main

SECRET = 'UNIQUESECRETVALUE-SHOULD-NOT-LEAK-123456'
LOCAL_PORT = 8091
REMOTE_PORT = 8092


class RemoteConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_no_remote_table_returns_none(self):
        self.assertIsNone(remote_access.load_remote(self.write('[studio]\nurl = ""\n')))
        self.assertIsNone(remote_access.load_remote(self.root / 'missing.toml'))

    def test_valid_remote_table(self):
        env = self.root / 'ticket.env'
        env.write_text(
            'OTHER=x\n'
            'DECOY=not-the-ticket-secret-0123456789abcdef\n'
            f'PORTRAIT_STUDIO_TICKET_SECRET="{SECRET}"\n',
            encoding='utf-8',
        )
        loaded = remote_access.load_remote(self.write(self.table(env)))
        self.assertEqual(loaded.port, REMOTE_PORT)
        self.assertEqual(loaded.host, '0.0.0.0')
        self.assertEqual(loaded.remote_hosts, ('therowebots.com:8081',))
        self.assertEqual(loaded.frame_ancestors, ('http://therowebots.com:8080',))
        self.assertIs(loaded.secure_cookie, False)
        self.assertIs(loaded.allow_settings, False)
        self.assertEqual(loaded.secret, SECRET.encode())

    def test_invalid_remote_table_names_the_key(self):
        env = self.root / 'ticket.env'
        cases = (
            ('port', 'port', {'port': None}),
            ('port-low', 'port', {'port': 0}),
            ('port-high', 'port', {'port': 65536}),
            ('remote_hosts-empty', 'remote_hosts', {'remote_hosts': []}),
            ('remote_hosts-noport', 'remote_hosts', {'remote_hosts': ['therowebots.com']}),
            ('remote_hosts-path', 'remote_hosts', {'remote_hosts': ['therowebots.com:8081/admin']}),
            ('frame_ancestors', 'frame_ancestors', {'frame_ancestors': ['http://therowebots.com:8080/app']}),
            ('PORTRAIT_STUDIO_TICKET_SECRET-missing', 'PORTRAIT_STUDIO_TICKET_SECRET', {'env_text': 'OTHER=x\n'}),
            (
                'PORTRAIT_STUDIO_TICKET_SECRET-short',
                'PORTRAIT_STUDIO_TICKET_SECRET',
                {'env_text': 'PORTRAIT_STUDIO_TICKET_SECRET=short-secret\n'},
            ),
            ('secret_env_file', 'secret_env_file', {'env_path': self.root / 'absent.env'}),
            ('allow_settings', 'allow_settings', {'allow_settings': '"yes"'}),
        )
        for name, key, options in cases:
            with self.subTest(name=name):
                env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET={SECRET}\n', encoding='utf-8')
                text = self.table(options.pop('env_path', env), **options)
                with self.assertRaises(ValueError) as raised:
                    remote_access.load_remote(self.write(text), local_port=LOCAL_PORT)
                self.assertIn(key, str(raised.exception))
        env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET={SECRET}\n', encoding='utf-8')
        with self.subTest(name='port-equals-default-local'):
            with self.assertRaises(ValueError) as raised:
                remote_access.load_remote(self.write(self.table(env, port=LOCAL_PORT)))
            self.assertIn('port', str(raised.exception))
        with self.subTest(name='port-equals-passed-local'):
            with self.assertRaises(ValueError) as raised:
                remote_access.load_remote(self.write(self.table(env, port=18091)), local_port=18091)
            self.assertIn('port', str(raised.exception))

    def test_secret_never_in_repr_or_error(self):
        env = self.root / 'ticket.env'
        env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET="{SECRET}"\n', encoding='utf-8')
        loaded = remote_access.load_remote(self.write(self.table(env)))
        self.assertNotIn(SECRET, repr(loaded))
        self.assertNotIn(SECRET, str(loaded))
        short = 'short-secret-do-not-leak'
        env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET={short}\n', encoding='utf-8')
        with self.assertRaises(ValueError) as raised:
            remote_access.load_remote(self.write(self.table(env)))
        self.assertNotIn(short, str(raised.exception))
        self.assertNotIn(SECRET, str(raised.exception))
        env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET={SECRET}\n', encoding='utf-8')
        with self.assertRaises(ValueError) as raised:
            remote_access.load_remote(self.write(self.table(env, frame_ancestors=['not-an-origin'])))
        self.assertNotIn(SECRET, str(raised.exception))

    def test_remote_port_fails_closed_until_authenticated(self):
        library = self.root / 'people'
        library.mkdir()
        remote = remote_access.RemoteConfig(
            port=REMOTE_PORT,
            host='0.0.0.0',
            remote_hosts=('therowebots.com:8081',),
            frame_ancestors=('http://therowebots.com:8080',),
            secret=SECRET.encode(),
        )
        app = create_app(StudioConnection(), library, bind_host='127.0.0.1', remote=remote)
        paths = ('/', '/api/people', '/api/people/ada/stills/front.png', '/session', '/session?ticket=abc.def&next=/')
        with TestClient(app, base_url=f'http://127.0.0.1:{REMOTE_PORT}') as client:
            for path in paths:
                for headers in ({}, {'Cookie': 'ps_session=present'}):
                    with self.subTest(path=path, headers=headers):
                        response = client.get(path, headers=headers)
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.json(), {'status': 'unavailable'})
                        self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
                        self.assertEqual(response.headers['cache-control'], 'no-store')
            foreign = client.get('/api/people', headers={'Host': 'therowebots.com:8081'})
            self.assertEqual(foreign.status_code, 503)
        with TestClient(app, base_url=f'http://127.0.0.1:{LOCAL_PORT}') as client:
            self.assertEqual(client.get('/api/people').status_code, 200)
            self.assertEqual(client.get('/api/people', headers={'Host': 'therowebots.com:8081'}).status_code, 403)

    def test_main_serves_configured_sockets(self):
        env = self.root / 'ticket.env'
        env.write_text(f'PORTRAIT_STUDIO_TICKET_SECRET={SECRET}\n', encoding='utf-8')
        config = self.write(self.table(env, port=18092))
        library = self.root / 'people'
        library.mkdir()
        bound = []
        seen = {}

        def bind(host, port):
            sock = object()
            bound.append((host, port, sock))
            return sock

        def run(server, sockets=None):
            seen['sockets'] = list(sockets or [])
            seen['proxy_headers'] = server.config.proxy_headers

        argv = [
            'portrait_studio', '--config', str(config), '--library', str(library),
            '--host', '127.0.0.1', '--port', '18091',
        ]
        with (
            patch('sys.argv', argv),
            patch('portrait_studio._bind_socket', bind),
            patch('portrait_studio.uvicorn.Server.run', run),
            patch('portrait_studio.uvicorn.run') as uvicorn_run,
        ):
            main()
        self.assertFalse(uvicorn_run.called)
        self.assertEqual([(host, port) for host, port, _ in bound], [('127.0.0.1', 18091), ('0.0.0.0', 18092)])
        self.assertEqual(seen['sockets'], [sock for _, _, sock in bound])
        self.assertIs(seen['proxy_headers'], False)

    def test_listen_socket_sets_reuseaddr(self):
        from portrait_studio import _bind_socket

        sock = _bind_socket('127.0.0.1', 0)
        try:
            self.assertEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR), 1)
            self.assertEqual(sock.getsockname()[0], '127.0.0.1')
        finally:
            sock.close()

    def test_main_redacts_uvicorn_access_lines(self):
        config = self.write('[studio]\nurl = ""\n')
        library = self.root / 'people'
        library.mkdir()
        captured = io.StringIO()

        def run(server, sockets=None):
            access = logging.getLogger('uvicorn.access')
            self.assertTrue(access.handlers, 'uvicorn.access has no handler after Config()')
            handler = access.handlers[0]
            previous = handler.setStream(captured)
            try:
                access.info(
                    '%s - "%s %s HTTP/%s" %d',
                    '127.0.0.1:9',
                    'GET',
                    '/session?ticket=abc.def&next=/',
                    '1.1',
                    303,
                )
            finally:
                handler.setStream(previous)
            for item in sockets or []:
                close = getattr(item, 'close', None)
                if close is not None:
                    close()

        argv = [
            'portrait_studio', '--config', str(config), '--library', str(library),
            '--host', '127.0.0.1', '--port', '18093',
        ]
        with (
            patch('sys.argv', argv),
            patch('portrait_studio._bind_socket', return_value=object()),
            patch('portrait_studio.uvicorn.Server.run', run),
            patch('portrait_studio.uvicorn.run', side_effect=AssertionError('uvicorn.run must not start the server')),
        ):
            main()
        text = captured.getvalue()
        self.assertIn('ticket=REDACTED', text)
        self.assertNotIn('abc.def', text)

    def write(self, text):
        path = self.root / 'config.toml'
        path.write_text(text, encoding='utf-8')
        return path

    def table(self, env, *, port=REMOTE_PORT, remote_hosts=None, frame_ancestors=None, allow_settings='false', env_text=None):
        if env_text is not None:
            env.write_text(env_text, encoding='utf-8')
        if remote_hosts is None:
            remote_hosts = ['therowebots.com:8081']
        if frame_ancestors is None:
            frame_ancestors = ['http://therowebots.com:8080']
        port_line = '' if port is None else f'port = {port}\n'
        hosts = ', '.join(repr(item) for item in remote_hosts)
        origins = ', '.join(repr(item) for item in frame_ancestors)
        allow = allow_settings if isinstance(allow_settings, str) else ('true' if allow_settings else 'false')
        return (
            '[remote]\n'
            f'{port_line}'
            f'remote_hosts = [{hosts}]\n'
            f'frame_ancestors = [{origins}]\n'
            f'allow_settings = {allow}\n'
            f'secret_env_file = "{env}"\n'
        )


if __name__ == '__main__':
    unittest.main()
