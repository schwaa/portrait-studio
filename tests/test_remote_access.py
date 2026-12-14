"""Session ticket and cookie protocol."""

import base64
import hashlib
import hmac
import json
import logging
import threading
import unittest
from pathlib import Path

import remote_access

VECTORS = Path(__file__).resolve().parents[1] / 'contracts' / 'session-ticket-v1-vectors.json'
SECRET = b'vector-secret-0123456789abcdef0123456789abcdef'
NONCE = '00112233445566778899aabbccddeeff'
NOW = 1_700_000_000
# Documented in contracts/session-ticket-v1.md. Longer redirects are another origin or a log bomb.
MAX_NEXT = 2048


class RemoteAccessTests(unittest.TestCase):
    def test_vectors_match(self):
        data = json.loads(VECTORS.read_text())
        secret = data['secret'].encode()
        self.assertEqual(secret, SECRET)
        for item in data['mint']:
            if item['kind'] == 'ticket':
                got = remote_access.mint_ticket(secret, now=item['now'], nonce=item['nonce'])
            elif item['kind'] == 'session':
                got = remote_access.mint_session(secret, now=item['now'])
            else:
                self.fail(f'unknown mint kind {item["kind"]}')
            self.assertEqual(got, item['expected'])
        for item in data['verify']:
            if item['kind'] == 'ticket':
                if item['result'] == 'accept':
                    self.assertEqual(
                        remote_access.verify_ticket(secret, item['token'], now=item['now']),
                        (item['nonce'], item['exp']),
                    )
                else:
                    with self.assertRaises(remote_access.TicketError):
                        remote_access.verify_ticket(secret, item['token'], now=item['now'])
            elif item['kind'] == 'session':
                self.assertEqual(remote_access.session_valid(secret, item['token'], now=item['now']), item['result'] == 'accept')
            else:
                self.fail(f'unknown verify kind {item["kind"]}')

    def test_ticket_expiry_boundary(self):
        ticket = remote_access.mint_ticket(SECRET, now=NOW, nonce=NONCE)
        exp = NOW + remote_access.TICKET_TTL
        self.assertEqual(remote_access.TICKET_TTL, 30)
        self.assertEqual(remote_access.verify_ticket(SECRET, ticket, now=exp - 1), (NONCE, exp))
        with self.assertRaises(remote_access.TicketError):
            remote_access.verify_ticket(SECRET, ticket, now=exp)

    def test_tampered_and_wrong_kind_rejected(self):
        ticket = remote_access.mint_ticket(SECRET, now=NOW, nonce=NONCE)
        session = remote_access.mint_session(SECRET, now=NOW)
        payload, mac = ticket.split('.')
        flipped_payload = ('A' if payload[0] != 'A' else 'B') + payload[1:]
        flipped_mac = ('A' if mac[0] != 'A' else 'B') + mac[1:]
        wrong = b'wrong-secret-0123456789abcdef0123456789'
        with self.assertRaises(remote_access.TicketError):
            remote_access.verify_ticket(SECRET, f'{flipped_payload}.{mac}', now=NOW)
        with self.assertRaises(remote_access.TicketError):
            remote_access.verify_ticket(SECRET, f'{payload}.{flipped_mac}', now=NOW)
        with self.assertRaises(remote_access.TicketError):
            remote_access.verify_ticket(SECRET, session, now=NOW)
        self.assertFalse(remote_access.session_valid(SECRET, ticket, now=NOW))
        with self.assertRaises(remote_access.TicketError):
            remote_access.verify_ticket(wrong, ticket, now=NOW)
        self.assertFalse(remote_access.session_valid(wrong, session, now=NOW))

    def test_garbage_never_raises(self):
        garbage = ('', 'x' * (100 * 1024), 'ticket-\u2603', 'a.b.c', '@@@.@@@')
        for item in garbage:
            with self.assertRaises(remote_access.TicketError):
                remote_access.verify_ticket(SECRET, item, now=NOW)
            self.assertIs(remote_access.session_valid(SECRET, item, now=NOW), False)

    def test_safe_next(self):
        rejected = (
            '//evil',
            '/\\evil',
            '/%5Cevil',
            '/%5cevil',
            '/%2F/evil',
            '/%2f/evil',
            '/x\ty',
            'http://evil',
            '',
            None,
            '/' + 'a' * MAX_NEXT,
        )
        for value in rejected:
            self.assertEqual(remote_access.safe_next(value), '/', value)
        for value in ('/', '/character?id=ada', '/library', '/' + 'a' * (MAX_NEXT - 1)):
            self.assertEqual(remote_access.safe_next(value), value)

    def test_signed_noncanonical_payloads_rejected(self):
        ticket_prefix = b'ticket.v1:'
        session_prefix = b'session.v1:'
        nonce = NONCE
        spaced = (
            b'{"aud": "portrait-studio", "exp": 1700000030, "nonce": "'
            + nonce.encode()
            + b'"}'
        )
        extra = json.dumps(
            {'aud': 'portrait-studio', 'exp': 1_700_000_030, 'nonce': nonce, 'extra': 1},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        missing = json.dumps(
            {'aud': 'portrait-studio', 'exp': 1_700_000_030},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        bad_nonce = json.dumps(
            {'aud': 'portrait-studio', 'exp': 1_700_000_030, 'nonce': 'zz'},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        short_nonce = json.dumps(
            {'aud': 'portrait-studio', 'exp': 1_700_000_030, 'nonce': '00112233445566778899aabbccddeef'},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        upper_nonce = json.dumps(
            {'aud': 'portrait-studio', 'exp': 1_700_000_030, 'nonce': nonce.upper()},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        exp_cases = []
        for exp in (True, 1_700_000_030.0, '1700000030'):
            exp_cases.append(json.dumps(
                {'aud': 'portrait-studio', 'exp': exp, 'nonce': nonce},
                sort_keys=True, separators=(',', ':'),
            ).encode())
        ticket_payloads = (spaced, extra, missing, bad_nonce, short_nonce, upper_nonce, *exp_cases)
        for payload in ticket_payloads:
            with self.subTest(kind='ticket', payload=payload), self.assertRaises(remote_access.TicketError):
                remote_access.verify_ticket(SECRET, _signed(ticket_prefix, payload), now=0)

        session_spaced = b'{"aud": "portrait-studio-session", "exp": 1700288000}'
        session_extra = json.dumps(
            {'aud': 'portrait-studio-session', 'exp': 1_700_288_000, 'extra': 1, 'nonce': 'zz'},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        session_missing = json.dumps(
            {'aud': 'portrait-studio-session'},
            sort_keys=True, separators=(',', ':'),
        ).encode()
        session_payloads = [session_spaced, session_extra, session_missing]
        for exp in (True, 1_700_288_000.0, '1700288000'):
            session_payloads.append(json.dumps(
                {'aud': 'portrait-studio-session', 'exp': exp},
                sort_keys=True, separators=(',', ':'),
            ).encode())
        for payload in session_payloads:
            with self.subTest(kind='session', payload=payload):
                self.assertIs(
                    remote_access.session_valid(SECRET, _signed(session_prefix, payload), now=0),
                    False,
                )

    def test_nonce_claim_once_under_threads(self):
        store = remote_access.NonceStore()
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(32)

        def claim():
            barrier.wait(timeout=5)
            ok = store.claim(NONCE, exp=NOW + 30, now=NOW)
            with lock:
                results.append(ok)

        threads = [threading.Thread(target=claim) for _ in range(32)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(results), 32)
        self.assertEqual(results.count(True), 1)

    def test_nonce_store_expiry_and_cap(self):
        store = remote_access.NonceStore(limit=2)
        self.assertTrue(store.claim('old-a', exp=100, now=50))
        self.assertTrue(store.claim('old-b', exp=100, now=50))
        self.assertFalse(store.claim('new', exp=300, now=50))
        self.assertTrue(store.claim('fresh', exp=300, now=100))
        self.assertFalse(store.claim('fresh', exp=300, now=100))
        self.assertTrue(store.claim('fresh-2', exp=300, now=100))
        self.assertFalse(store.claim('fresh-3', exp=300, now=100))

    def test_limiter_blocks_after_ten_failures_and_recovers(self):
        limiter = remote_access.FailureLimiter()
        self.assertEqual(limiter.limit, 10)
        self.assertEqual(limiter.window, 60)
        now = 1_000.0
        client = '203.0.113.5'
        for _ in range(10):
            self.assertFalse(limiter.blocked(client, now))
            limiter.record(client, now)
        self.assertTrue(limiter.blocked(client, now))
        self.assertFalse(limiter.blocked('198.51.100.7', now))
        self.assertTrue(limiter.blocked(client, now + 59.999))
        self.assertFalse(limiter.blocked(client, now + 60))

    def test_limiter_caps_distinct_clients_fail_closed(self):
        limiter = remote_access.FailureLimiter()
        now = 1_000.0
        for index in range(4096):
            client = f'198.51.{index // 256}.{index % 256}'
            self.assertFalse(limiter.blocked(client, now))
            limiter.record(client, now)
        fresh = '203.0.113.9'
        self.assertTrue(limiter.blocked(fresh, now))
        limiter.record(fresh, now)
        self.assertTrue(limiter.blocked(fresh, now))
        self.assertFalse(limiter.blocked('198.51.0.0', now))
        self.assertFalse(limiter.blocked(fresh, now + 60))

    def test_redact_ticket_filter(self):
        filt = remote_access.RedactTicket()
        record = logging.LogRecord(
            name='uvicorn.access',
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=('127.0.0.1:1', 'GET', '/session?ticket=abc.def&next=/', '1.1', 303),
            exc_info=None,
        )
        self.assertTrue(filt.filter(record))
        self.assertEqual(record.args[2], '/session?ticket=REDACTED&next=/')
        self.assertNotIn('abc.def', record.args[2])

        plain = logging.LogRecord(
            name='uvicorn.access',
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s',
            args=('/api/people',),
            exc_info=None,
        )
        self.assertTrue(filt.filter(plain))
        self.assertEqual(plain.args, ('/api/people',))

        foreign = logging.LogRecord(
            name='portrait.access',
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s',
            args=('/session?ticket=abc.def&next=/',),
            exc_info=None,
        )
        self.assertTrue(filt.filter(foreign))
        self.assertEqual(foreign.args, ('/session?ticket=abc.def&next=/',))


def _signed(prefix: bytes, payload: bytes) -> str:
    mac = hmac.new(SECRET, prefix + payload, hashlib.sha256).digest()
    return f'{_b64(payload)}.{_b64(mac)}'


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


if __name__ == '__main__':
    unittest.main()
