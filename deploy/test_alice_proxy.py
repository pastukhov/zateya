"""Real nginx integration test; requires Docker, no secrets or vault."""
import json
import shutil
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request
import uuid

import yaml


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def ensure_image(image):
    local = subprocess.run(['docker', 'image', 'inspect', image], capture_output=True)
    if local.returncode == 0:
        return image
    try:
        docker('pull', image)
    except subprocess.CalledProcessError:
        mirror = f'mirror.gcr.io/library/{image}'
        docker('pull', mirror)
        return mirror
    return image


def test_proxy_boundary(tmp_path):
    root = Path(__file__).resolve().parents[1]
    template = root / 'deploy/alice.nginx.conf.template'
    assert template.exists(), 'Alice proxy config is missing'
    name = 'alice-test-' + uuid.uuid4().hex[:10]
    mock = tmp_path / 'mock.py'
    mock.write_text('''from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, sys
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path == '/api/voice/realtime':
   valid = self.headers.get('X-Conversation-Id') == 'c996850e-8150-4b9e-95d3-f7d417b0db69'
   self.send_response(204 if valid else 400); self.end_headers(); return
  if self.path == '/api/voice/audio-test':
   valid = (self.headers.get('Authorization') == 'Bearer test-marker'
            and self.headers.get('X-Device-Id') == 'test'
            and self.headers.get('Upgrade') == 'websocket'
            and self.headers.get('Connection') == 'upgrade')
   self.send_response(204 if valid else 401); self.end_headers(); return
  if self.path == '/api/voice/auth':
   if self.headers.get('Content-Length') is not None:
    self.send_response(400); self.end_headers(); return
   valid = self.headers.get('Authorization') == 'Bearer test-marker' and self.headers.get('X-Device-Id') == 'test'
   self.send_response(204 if valid else 401); self.end_headers(); return
  self.send_response(200); self.end_headers(); self.wfile.write(b'ok')
 def do_POST(self):
  body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
  result = json.dumps(dict(path=self.path, auth=self.headers.get('Authorization'), body=body.decode())).encode()
  self.send_response(200); self.end_headers(); self.wfile.write(result)
 def log_message(self, *args): pass
ThreadingHTTPServer(('0.0.0.0', int(sys.argv[1])), Handler).serve_forever()
''')
    backend_image = ensure_image('python:3.12-slim')
    proxy_image = ensure_image('nginx:stable-alpine')
    # Exercise the production Compose service with a private checkout and
    # a randomly allocated loopback port. The release checkout uses umask 077.
    config = yaml.safe_load((root / 'docker-compose.yml').read_text())
    service = config['services']['alice-proxy']
    service['image'] = name+':latest'
    service['ports'] = ['127.0.0.1::8080']
    service['environment']['VOICE_BIND_PORT'] = '8099'
    compose = tmp_path / 'docker-compose.yml'
    compose.write_text(yaml.safe_dump(config))
    context = tmp_path / 'deploy'
    context.mkdir()
    for source in (template, root / 'deploy/alice-nginx.conf'):
        shutil.copy(source, context / source.name)
        (context / source.name).chmod(0o600)
    dockerfile = 'alice.Dockerfile'
    (context / dockerfile).write_text(
        (root / 'deploy' / dockerfile).read_text().replace('nginx:stable-alpine', proxy_image))
    args = ('compose', '--env-file', '/dev/null', '-f', str(compose), '-p', name, '--profile', 'alice')
    try:
        docker(*args, 'up', '-d', '--no-deps', 'alice-proxy')
        proxy = docker(*args, 'ps', '-q', 'alice-proxy')
        assert proxy
        docker('run', '-d', '--name', name+'-backend', '--network', name+'_default',
               '--network-alias', 'backend', '-v', f'{mock}:/mock.py:ro',
               backend_image, 'python', '/mock.py', '8099')
        docker('run', '-d', '--name', name+'-semantic', '--network', name+'_default',
               '--network-alias', 'knowledge-semantic', '-v', f'{mock}:/mock.py:ro',
               backend_image, 'python', '/mock.py', '8091')
        port = docker('port', proxy, '8080/tcp').rsplit(':', 1)[1]
        base = f'http://127.0.0.1:{port}'
        def request(path, method='GET', body=None, token='test-marker', device='test', upgrade=False):
            headers = {'Content-Type': 'application/json'}
            if token is not None:
                headers.update({'Authorization': 'Bearer '+token, 'X-Device-Id': device})
            req = urllib.request.Request(base+path, data=body, method=method, headers=headers)
            if path == '/api/voice/realtime' and upgrade:
                req.add_header('X-Conversation-Id', 'c996850e-8150-4b9e-95d3-f7d417b0db69')
            if upgrade:
                req.add_header('Upgrade', 'websocket')
            try:
                with urllib.request.urlopen(req, timeout=3) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as error:
                return error.code, error.read()
        for _ in range(50):
            try:
                if request('/health/ready')[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(.1)
        else:
            raise AssertionError('Proxy and mock backend did not become ready')
        docker('exec', name+'-semantic', 'python', '-c', '''
import time
import urllib.request

deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen('http://127.0.0.1:8091/health/ready', timeout=0.5) as response:
            if response.status == 200:
                break
    except OSError:
        pass
    time.sleep(0.1)
else:
    raise SystemExit('Mock semantic did not become ready')
''')
        assert docker('exec', proxy, 'id', '-u') == '101'
        assert docker('exec', proxy, 'cat', '/etc/nginx/templates/default.conf.template') == template.read_text().strip()
        processes = docker('top', proxy, '-eo', 'pid,uid,gid,comm').splitlines()[1:]
        assert processes and all(line.split()[1:3] == ['101', '101'] for line in processes)
        for path in ['/', '/docs', '/metrics', '/health/live', '/data/foo',
                     '/api/voice/auth', '/_device_auth', '/api/alice/webhook/extra']:
            assert request(path)[0] == 404, path
        assert request('/api/alice/webhook')[0] == 405
        payload = '{"request":{"original_utterance":"тест"}}'.encode()
        status, body = request('/api/alice/webhook', 'POST', payload)
        assert status == 200, body
        assert json.loads(body) == dict(path='/api/alice/webhook',
                                        auth='Bearer test-marker', body=payload.decode())
        assert request('/api/alice/webhook', 'POST', b'x'*65537)[0] == 413
        assert request('/api/voice/realtime')[0] == 426
        assert request('/api/voice/realtime', 'POST', b'')[0] == 405
        assert request('/api/voice/audio-test')[0] == 426
        assert request('/api/voice/audio-test', 'POST', b'')[0] == 405
        assert request('/api/voice/audio-test?unexpected=1', upgrade=True)[0] == 400
        assert request('/api/voice/audio-test', upgrade=True)[0] == 204
        assert request('/api/voice/audio-test', upgrade=True, token='wrong')[0] == 401
        assert request('/api/voice/realtime', upgrade=True, token='phone')[0] == 204
        mobile = '/api/voice/mobile'
        login = mobile + '/login'
        credentials = b'{"login":"owner","password":"login-secret-marker"}'
        assert request(login, token=None)[0] == 405
        assert request(login + '/extra', 'POST', credentials, token=None)[0] == 404
        assert request(login + '?password=query-marker', 'POST', credentials, token=None)[0] == 400
        assert request(login, 'POST', b'x'*4097, token=None)[0] == 413
        status, body = request(login, 'POST', credentials, token=None)
        assert status == 200, body
        assert json.loads(body) == dict(path=login, auth=None, body=credentials.decode())
        # Changing credentials cannot reset the shared login budget.
        attempts = [request(login, 'POST', credentials, token=str(i), device=str(i))[0]
                    for i in range(5)]
        assert attempts == [200, 200, 200, 200, 429]
        lookup = mobile + '/requests/' + str(uuid.uuid4())
        for path in [mobile + '/profile', lookup, lookup + '/audio']:
            assert request(path)[0] == 200
            assert request(path, token='wrong')[0] == 401
            assert request(path, 'POST', b'')[0] == 405
        for path in [lookup + '/answer', mobile + '/history', mobile + '/requests/all']:
            assert request(path)[0] == 404
        upload = mobile + '/turns'
        assert request(upload)[0] == 405
        assert request(upload, 'POST', b'pcm', token='wrong')[0] == 401
        assert request(upload, 'POST', b'pcm')[0] == 200
        assert request(upload, 'POST', b'x'*19200001)[0] == 413
        assert request('/api/voice/turns')[0] == 405
        for path in ['/api/device/cues/generation', '/api/device/cues/mp3/'+'a'*64+'/listening.mp3', '/api/voice/history', '/api/voice/turns/'+str(uuid.uuid4())+'/answer', '/api/firmware/manifest', '/api/voice/turns/'+str(uuid.uuid4()),
                     '/api/device/cues/listening?codec=opus-v1', '/api/device/cues/audio/'+'a'*64+'.vop', '/api/device/cues/listening', '/api/device/cues/processing', '/api/device/cues/offline',
                     '/api/device/cues/ready', '/api/device/cues/done', '/api/device/cues/cancelled',
                     '/api/device/cues/transcribing', '/api/device/cues/thinking', '/api/device/cues/synthesizing',
                     '/api/device/cues/answering', '/api/device/cues/error', '/api/device/cues/timeout',
                     '/api/device/cues/recognition_error', '/api/device/cues/synthesis_error', '/api/firmware/images/'+'a'*64+'.bin']:
            assert request(path)[0] == 200, path
            assert request(path, token='wrong')[0] == 401, path
            assert request(path, device='other')[0] == 401, path
            time.sleep(.31)
        assert request('/api/voice/turns', 'POST', b'pcm', token='wrong')[0] == 401
        attacker_statuses = [request('/api/voice/turns', 'POST', b'', token='attacker')[0]
                             for _ in range(8)]
        assert set(attacker_statuses) == {401, 429}
        assert request('/api/voice/turns', 'POST', b'pcm')[0] == 200
        pcm = b'\x00\x01' * 32769
        status, body = request('/api/voice/turns', 'POST', pcm)
        assert status == 200, body
        assert json.loads(body) == dict(path='/api/voice/turns',
                                        auth='Bearer test-marker', body=pcm.decode())
        assert request('/api/voice/turns', 'POST', pcm, token='wrong')[0] == 401
        assert request('/api/voice/turns', 'POST', b'\x00' * 19200001)[0] == 413
        assert request('/api/devices/diagnostics', 'POST', b'x'*16385)[0] == 413
        logs = docker('logs', proxy)
        assert 'login-secret-marker' not in logs
        assert 'query-marker' not in logs
        assert 'test-marker' not in logs
        assert 'original_utterance' not in logs
    finally:
        subprocess.run(['docker', 'rm', '-f', name+'-backend'], capture_output=True)
        subprocess.run(['docker', 'rm', '-f', name+'-semantic'], capture_output=True)
        subprocess.run(['docker', *args, 'down'], capture_output=True)
        subprocess.run(['docker', 'image', 'rm', name+':latest'], capture_output=True)
