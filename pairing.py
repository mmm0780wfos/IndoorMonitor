"""Single-use local-network pairing for Indoor Monitor."""
import hashlib
import hmac
import ipaddress
import secrets
import socket
import threading
import time
from collections import deque

PRIVATE = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def private_ip(value):
    try:
        ip = ipaddress.IPv4Address(value)
        return any(ip in network for network in PRIVATE)
    except ValueError:
        return False


def lan_address(override=None):
    if override:
        address = override
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 9))  # Select route; send no packet.
            address = sock.getsockname()[0]
    if not private_ip(address):
        raise ValueError('No private LAN IPv4 address found. Use --lan-ip with your Wi-Fi IPv4 address.')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((address, 0))  # Ensure the chosen address belongs to this computer.
    return address


def digest(value):
    return hashlib.sha256(value.encode('ascii')).digest()


class PairingError(Exception):
    pass


class Pairing:
    def __init__(self, address, port=8765, code_ttl=120, session_ttl=86400,
                 clock=time.monotonic, wall_clock=time.time):
        if not private_ip(address) or not 1 <= port <= 65535:
            raise ValueError('Invalid LAN address or HTTP port.')
        self.address, self.port = address, port
        self.code_ttl, self.session_ttl = code_ttl, session_ttl
        self.clock, self.wall_clock = clock, wall_clock
        self.lock = threading.Lock()
        self.pending = None
        self.sessions = {}
        self.attempts = deque()
        self.lan_host = f'{address}:{port}'
        self.local_hosts = {f'localhost:{port}', f'127.0.0.1:{port}'}
        if port == 80:
            self.local_hosts.update(('localhost', '127.0.0.1'))

    def admin(self, host, peer):
        return peer == '127.0.0.1' and host in self.local_hosts

    def allowed_host(self, host):
        return host in self.local_hosts or host == self.lan_host or (self.port == 80 and host == self.address)

    def allowed_request(self, host, peer):
        return self.allowed_host(host) and (self.admin(host, peer) or
            (host not in self.local_hosts and private_ip(peer)))

    def create(self):
        import qrcode
        code = secrets.token_urlsafe(32)
        url = f'http://{self.lan_host}/#pair={code}'
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
        qr.add_data(url)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        with self.lock:
            self.pending = (digest(code), self.clock() + self.code_ttl)
        return {'matrix': matrix, 'expiresIn': self.code_ttl, 'address': self.lan_host}

    def _prune(self, now):
        self.sessions = {k: v for k, v in self.sessions.items() if v['expires'] > now}

    def exchange(self, code, peer, label='Mobile browser'):
        with self.lock:
            now = self.clock()
            while self.attempts and self.attempts[0][0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 120 or sum(p == peer for _, p in self.attempts) >= 12:
                raise PairingError('Too many attempts. Try again in one minute.')
            self.attempts.append((now, peer))
            try:
                candidate = digest(code) if isinstance(code, str) and len(code) <= 128 else b''
            except UnicodeEncodeError:
                candidate = b''
            if (self.pending is None or self.pending[1] <= now or
                    not hmac.compare_digest(self.pending[0], candidate)):
                raise PairingError('Invalid or expired pairing code. Scan a new QR code.')
            self._prune(now)
            if len(self.sessions) >= 32:
                raise PairingError('Device limit reached. Disconnect an old device first.')
            self.pending = None
            token = secrets.token_urlsafe(32)
            wall = self.wall_clock()
            self.sessions[digest(token)] = {
                'id': secrets.token_hex(12), 'label': str(label)[:100],
                'created': wall, 'lastSeen': wall, 'expires': now + self.session_ttl,
            }
            return {'token': token, 'expiresIn': self.session_ttl}

    def authorized(self, token):
        if not isinstance(token, str) or len(token) > 128:
            return False
        try:
            key = digest(token)
        except UnicodeEncodeError:
            return False
        with self.lock:
            self._prune(self.clock())
            session = self.sessions.get(key)
            if session is None:
                return False
            session['lastSeen'] = self.wall_clock()
            return True

    def devices(self):
        with self.lock:
            self._prune(self.clock())
            return [{k: v for k, v in session.items() if k != 'expires'}
                    for session in self.sessions.values()]

    def revoke(self, device_id):
        with self.lock:
            for key, session in list(self.sessions.items()):
                if session['id'] == device_id:
                    del self.sessions[key]
                    return True
        return False

    def revoke_all(self):
        with self.lock:
            self.sessions.clear()
            self.pending = None


def handle_pairing_post(handler, pairing):
    path = handler.path
    if not path.startswith('/api/pair/'):
        return False
    action = path.removeprefix('/api/pair/')
    routes = {'create', 'exchange', 'devices', 'revoke', 'revoke-all'}
    if action not in routes:
        handler.reply(404, {'error': 'Not found'})
        return True
    host = handler.headers.get('Host', '')
    peer = handler.client_address[0]
    if not pairing.allowed_request(host, peer) or handler.headers.get('Origin') != 'http://' + host:
        handler.reply(403, {'error': 'Forbidden'})
        return True
    if action != 'exchange' and not pairing.admin(host, peer):
        handler.reply(403, {'error': 'Manage devices from localhost on the laptop.'})
        return True
    if action == 'exchange' and host in pairing.local_hosts:
        handler.reply(403, {'error': 'Open the QR link using the LAN address.'})
        return True
    if handler.headers.get_content_type() != 'application/json':
        handler.reply(415, {'error': 'Expected application/json'})
        return True
    import json
    try:
        size = int(handler.headers.get('Content-Length', '0'))
        if not 0 < size <= 4096 or handler.headers.get('Transfer-Encoding'):
            raise ValueError()
        data = json.loads(handler.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError()
    except (ValueError, UnicodeError):
        handler.close_connection = True
        handler.reply(400, {'error': 'Invalid JSON'})
        return True
    try:
        if action == 'create':
            handler.reply(200, pairing.create())
        elif action == 'exchange':
            agent = handler.headers.get('User-Agent', '').lower()
            label = 'iPhone' if 'iphone' in agent else 'iPad' if 'ipad' in agent else 'Android' if 'android' in agent else 'Browser'
            handler.reply(200, pairing.exchange(data.get('code'), peer, label))
        elif action == 'devices':
            handler.reply(200, {'devices': pairing.devices()})
        elif action == 'revoke-all':
            pairing.revoke_all()
            handler.reply(200, {'ok': True})
        else:
            found = pairing.revoke(data.get('id'))
            handler.reply(200 if found else 404, {'ok': found})
    except PairingError as exc:
        handler.reply(429 if str(exc).startswith('Too many') else 400, {'error': str(exc)})
    except ImportError:
        handler.reply(503, {'error': 'Install qrcode with python -m pip install qrcode.'})
    return True
