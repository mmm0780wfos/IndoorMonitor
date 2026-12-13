"""Local USB-to-HTTP bridge for the web dashboard.

Run: python bridge.py --port COM7
Use the same USB port and CSV packet format as desktop.py.
LAN: --host 0.0.0.0 enables QR pairing. Use a trusted LAN only.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from conditions import assess
from core import Monitor, parse_packet
from pairing import Pairing, lan_address, handle_pairing_post

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'vendor'))
FIELDS = ['timestamp','elapsed_s','device_ms','co2_ppm','temp_c','rh_pct','valid','error']

def iso():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')

class Bridge:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.monitor = Monitor()
        self.values = None
        self.last_sample = None
        self.timestamp = None
        self.device_ms = None
        self.connected = False
        self.message = 'Waiting for the USB monitor'
        self.history = deque(maxlen=720)
        self.recording = None

    def sample(self, ms, values, error=0, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.device_ms is not None and ms is not None and ms < self.device_ms:
                self.monitor = Monitor()
            self.device_ms = ms
            if values is None:
                self.monitor.invalidate()
            else:
                self.monitor.accept(now, values)
            self.values, self.last_sample, self.timestamp = values, now, iso()
            row = dict(timestamp=self.timestamp, co2=values[0] if values else None,
                       temperature=values[1] if values else None, humidity=values[2] if values else None)
            self.history.append(row)
            if self.recording:
                r = self.recording
                r['writer'].writerow([self.timestamp, round(now-r['start'],3), ms if ms is not None else '',
                                     *(values or ('','','')), int(values is not None), error])
                r['file'].flush()

    def snapshot(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            age = None if self.last_sample is None else max(0, now-self.last_sample)
            fresh = self.connected and age is not None and age <= 7 and self.values is not None
            return dict(schema_version=1, source='sensor',
                        connected=self.connected, fresh=fresh, age_seconds=age,
                        timestamp=self.timestamp, message=self.message,
                        assessment=assess(self.values, fresh),
                        timed_ventilation_alert=self.monitor.vent if fresh and self.monitor.mean else None,
                        session=self.recording['meta'] if self.recording else None,
                        history=list(self.history))

    def start_session(self, room, kind):
        with self.lock:
            if self.recording:
                raise ValueError('Finish the current recording before starting another.')
            if kind not in ('trial', 'study'):
                raise ValueError('Choose trial or study.')
            room = room.strip()
            if not room or len(room) > 80:
                raise ValueError('Enter a room name of 1–80 characters.')
            session_id = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f') + '_' + kind
            folder = self.root / 'data' / session_id
            folder.mkdir(parents=True)
            meta = dict(id=session_id, kind=kind, room=room, started_at=iso(), completed=False,
                        duration_s=0, hardware='Arduino Uno R3 + SCD41')
            (folder/'session.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
            stream = (folder/'readings.csv').open('w', newline='', encoding='utf-8')
            writer = csv.writer(stream); writer.writerow(FIELDS); stream.flush()
            self.recording = dict(meta=meta, folder=folder, file=stream, writer=writer, start=time.monotonic())
            return meta

    def finish_session(self):
        with self.lock:
            if not self.recording:
                raise ValueError('No recording is active.')
            r = self.recording
            r['meta'].update(completed=True, ended_at=iso(), duration_s=round(time.monotonic()-r['start'],3))
            r['file'].close()
            (r['folder']/'session.json').write_text(json.dumps(r['meta'], indent=2), encoding='utf-8')
            self.recording = None
            return r['meta']

    def sessions(self):
        result = []
        for path in sorted((self.root/'data').glob('*/session.json'), reverse=True):
            try:
                item = json.loads(path.read_text(encoding='utf-8'))
                result.append(dict(id=path.parent.name, room=item.get('room','Room'),
                                   kind=item.get('kind','trial'), started_at=item.get('started_at',''),
                                   completed=bool(item.get('completed')), duration_s=item.get('duration_s',0)))
            except (OSError, ValueError):
                continue
        return result[:100]

    def session_csv(self, session_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', session_id):
            raise ValueError('Invalid session identifier.')
        base = (self.root/'data').resolve()
        path = (base/session_id/'readings.csv').resolve()
        if not path.is_relative_to(base):
            raise ValueError('Invalid session path.')
        return path.read_bytes()

    def run(self, port):
        try:
            import serial
        except ImportError:
            self.message = 'Install pyserial: python -m pip install pyserial'
            return
        while not self.stop.is_set():
            try:
                with serial.Serial(port, 115200, timeout=.5) as device:
                    with self.lock:
                        self.connected = True; self.values = None
                        self.monitor = Monitor(); self.device_ms = None
                        self.message = f'USB monitor connected on {port}'
                    deadline = time.monotonic()+9
                    while not self.stop.is_set():
                        raw = device.readline().decode('utf-8', errors='replace').strip()
                        if raw and not raw.startswith(('#','device_ms,')):
                            try:
                                ms, values, error = parse_packet(raw)
                            except (ValueError, OverflowError):
                                ms, values, error = None, None, 'MALFORMED'
                            self.sample(ms, values, error)
                            deadline = time.monotonic()+7
                        if time.monotonic() >= deadline:
                            self.sample(None, None, 'MISSING'); deadline = time.monotonic()+5
            except (OSError, serial.SerialException):
                with self.lock:
                    self.connected = False; self.message = f'Cannot read {port}. Check USB and close other serial apps.'
                self.sample(None, None, 'DISCONNECTED')
                self.stop.wait(3)

def make_handler(state, token='', pairing=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log authentication headers or pairing tokens.

        def reply(self, status, data, mime='application/json; charset=utf-8', attachment=False):
            body = json.dumps(data, allow_nan=False).encode() if not isinstance(data, bytes) else data
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'")
            if attachment: self.send_header('Content-Disposition', 'attachment; filename="readings.csv"')
            self.end_headers(); self.wfile.write(body)

        def network_allowed(self):
            host = self.headers.get('Host', '')
            if pairing and not pairing.allowed_request(host, self.client_address[0]):
                self.reply(403, {'error':'Use localhost or the configured private LAN address.'}); return False
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + host:
                self.reply(403, {'error':'Cross-origin requests are not allowed.'}); return False
            return True

        def allowed(self, write=False):
            if not self.network_allowed(): return False
            # Reject cross-origin browser requests, including DNS-rebinding hosts.
            host = urlsplit('//'+self.headers.get('Host','')).hostname
            if not token and host not in ('localhost','127.0.0.1','::1'):
                self.reply(403, {'error':'Use localhost to connect.'}); return False
            origin = self.headers.get('Origin')
            if origin and urlsplit(origin).netloc != self.headers.get('Host'):
                self.reply(403, {'error':'Cross-origin requests are not allowed.'}); return False
            authorization = self.headers.get('Authorization','')
            local = pairing and pairing.admin(self.headers.get('Host',''), self.client_address[0])
            paired = pairing and authorization.startswith('Bearer ') and pairing.authorized(authorization[7:])
            master = token and secrets.compare_digest(authorization.encode('utf-8'), ('Bearer '+token).encode('utf-8'))
            if token and not (local or master or paired):
                self.reply(401, {'error':'Scan a new QR code or enter the bridge access token in Settings.'}); return False
            if write and self.headers.get('Content-Type','').split(';')[0] != 'application/json':
                self.reply(415, {'error':'Send JSON.'}); return False
            return True

        def do_GET(self):
            if not self.network_allowed(): return
            path = urlsplit(self.path).path
            if path.startswith('/api/'):
                if not self.allowed(): return
                try:
                    if path == '/api/status': self.reply(200, state.snapshot())
                    elif path == '/api/sessions': self.reply(200, state.sessions())
                    elif re.fullmatch(r'/api/sessions/[A-Za-z0-9_-]+/csv', path):
                        self.reply(200, state.session_csv(path.split('/')[3]), 'text/csv; charset=utf-8', True)
                    else: self.reply(404, {'error':'Not found'})
                except (FileNotFoundError, ValueError): self.reply(404, {'error':'Session not found'})
                return
            files = {'/':'index.html','/index.html':'index.html','/app.js':'app.js','/style.css':'style.css','/icon.svg':'icon.svg'}
            files.update({'/enclosure.js': 'enclosure.js', '/case/base.stl': 'case/base.stl',
                          '/case/lid.stl': 'case/lid.stl'})
            files.update({'/pairing.js':'pairing.js', '/pairing.css':'pairing.css', '/Indoor.png':'../Indoor.png'})
            if path not in files:
                self.reply(404, {'error':'Not found'}); return
            file = state.root/'web'/files[path]
            mime = {'html':'text/html','js':'text/javascript','css':'text/css','stl':'model/stl','svg':'image/svg+xml','png':'image/png','webmanifest':'application/manifest+json'}[file.suffix[1:]]
            self.reply(200, file.read_bytes(), mime if file.suffix in ('.stl', '.png') else mime+'; charset=utf-8')

        def do_POST(self):
            if self.path.startswith('/api/pair/'):
                if pairing:
                    handle_pairing_post(self, pairing)
                else:
                    self.reply(403, {'error':'Start the bridge in LAN mode to pair a device.'})
                return
            if not self.allowed(write=True): return
            try:
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 4096: raise ValueError('Invalid request size.')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict): raise ValueError('Expected a JSON object.')
                if self.path == '/api/sessions/start':
                    if not isinstance(body.get('room'),str) or not isinstance(body.get('kind'),str):
                        raise ValueError('Room and session type are required.')
                    self.reply(200, state.start_session(body['room'], body['kind']))
                elif self.path == '/api/sessions/finish': self.reply(200, state.finish_session())
                else: self.reply(404, {'error':'Not found'})
            except (ValueError, TypeError): self.reply(400, {'error':'Check the room and session type; finish any active recording first.'})

    return Handler

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default='COM7')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--http-port', default=8765, type=int)
    parser.add_argument('--lan-ip', help='Override the detected private Wi-Fi IPv4 address')
    args = parser.parse_args()
    token = os.environ.get('INDOOR_MONITOR_TOKEN','')
    pairing = None
    if args.host not in ('127.0.0.1','localhost'):
        if args.host != '0.0.0.0':
            parser.error('Use --host 0.0.0.0 for LAN pairing.')
        if token and len(token) < 16:
            parser.error('INDOOR_MONITOR_TOKEN must be at least 16 characters.')
        try:
            pairing = Pairing(lan_address(args.lan_ip), args.http_port)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        token = token or secrets.token_urlsafe(32)
    state = Bridge()
    server = ThreadingHTTPServer((args.host,args.http_port), make_handler(state,token,pairing))
    worker = threading.Thread(target=state.run, args=(args.port,), daemon=True); worker.start()
    print(f'Indoor Monitor: http://localhost:{args.http_port}', flush=True)
    print(f'USB source: {args.port}', flush=True)
    if pairing:
        print(f'LAN: http://{pairing.lan_host} (scan QR from localhost; trusted Wi-Fi only)', flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        state.stop.set(); worker.join(2); server.server_close()
        if state.recording: state.finish_session()

if __name__ == '__main__': main()
