import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from bridge import Bridge, make_handler
from pairing import Pairing, PairingError


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.p = Pairing('192.168.1.42', clock=lambda: self.now)

    def issue(self, code='example-code'):
        with patch('pairing.secrets.token_urlsafe', return_value=code):
            result = self.p.create()
        self.assertTrue(result['matrix'])
        self.assertEqual(result['expiresIn'], 120)
        return code

    def test_single_use_and_revocation(self):
        code = self.issue()
        token = self.p.exchange(code, '192.168.1.43')['token']
        self.assertTrue(self.p.authorized(token))
        with self.assertRaises(PairingError):
            self.p.exchange(code, '192.168.1.43')
        self.assertTrue(self.p.revoke(self.p.devices()[0]['id']))
        self.assertFalse(self.p.authorized(token))

    def test_expired_and_replaced_code(self):
        first = self.issue('first')
        second = self.issue('second')
        with self.assertRaises(PairingError):
            self.p.exchange(first, '192.168.1.43')
        self.now += 120
        with self.assertRaises(PairingError):
            self.p.exchange(second, '192.168.1.43')

    def test_session_expiry(self):
        token = self.p.exchange(self.issue(), '192.168.1.43')['token']
        self.now += 86400
        self.assertFalse(self.p.authorized(token))
        self.assertEqual(self.p.devices(), [])

    def test_atomic_exchange(self):
        code = self.issue()
        def exchange(_):
            try:
                self.p.exchange(code, '192.168.1.43')
                return True
            except PairingError:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(exchange, range(8))), 1)

    def test_rate_limit_and_revoke_all(self):
        code = self.issue()
        token = self.p.exchange(code, '192.168.1.43')['token']
        for _ in range(11):
            with self.assertRaises(PairingError):
                self.p.exchange('wrong', '192.168.1.43')
        with self.assertRaisesRegex(PairingError, 'Too many'):
            self.p.exchange('wrong', '192.168.1.43')
        self.p.revoke_all()
        self.assertFalse(self.p.authorized(token))

    def test_host_and_peer(self):
        self.assertTrue(self.p.admin('localhost:8765', '127.0.0.1'))
        self.assertFalse(self.p.admin('localhost:8765', '192.168.1.43'))
        self.assertFalse(self.p.allowed_request('evil.example:8765', '127.0.0.1'))
        self.assertFalse(self.p.allowed_request(self.p.lan_host, '8.8.8.8'))
        self.assertTrue(self.p.allowed_request(self.p.lan_host, '192.168.1.43'))


class PairingHTTPTests(unittest.TestCase):
    def setUp(self):
        self.state = Bridge()
        self.p = Pairing('192.168.1.42')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.state, 'master-test-token', self.p))
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()

    def request(self, path, method='GET', host='localhost:8765', origin=None, token=None, body=None):
        headers = {'Host': host}
        if origin is not None:
            headers['Origin'] = origin
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body)
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            conn.request(method, path, body, headers)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            conn.close()

    def test_local_dashboard_and_admin_origin(self):
        self.assertEqual(self.request('/api/status')[0], 200)
        self.assertEqual(self.request('/api/pair/create', 'POST', body={})[0], 403)
        self.assertEqual(self.request('/api/pair/create', 'POST', origin='http://evil.example', body={})[0], 403)
        self.assertEqual(self.request('/api/pair/create', 'POST', origin='http://localhost:8765', body={})[0], 200)
        self.assertEqual(self.request('/api/status', host='evil.example')[0], 403)

    def test_revocation_is_enforced_by_bridge(self):
        with patch('pairing.secrets.token_urlsafe', return_value='code'):
            self.p.create()
        token = self.p.exchange('code', '192.168.1.43')['token']
        # Simulate the LAN host and peer checks without requiring a second NIC.
        with patch.object(self.p, 'allowed_request', return_value=True):
            host = self.p.lan_host
            self.assertEqual(self.request('/api/status', host=host)[0], 401)
            self.assertEqual(self.request('/api/status', host=host, token=token)[0], 200)
            self.assertEqual(self.request('/api/pair/devices', 'POST', host=host, origin='http://'+host, token=token, body={})[0], 403)
            self.p.revoke_all()
            self.assertEqual(self.request('/api/status', host=host, token=token)[0], 401)


if __name__ == '__main__':
    unittest.main()
