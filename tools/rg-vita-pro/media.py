#!/usr/bin/env python3
"""Measure isolated browser playback through the installed launchers."""
import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import signal
import socket
import stat
import struct
import subprocess
import threading
import time
import urllib.request
from urllib.parse import urlsplit, parse_qs

import device


class CDP:
    def __init__(self, port):
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=5) as response:
            target = next(t for t in json.load(response) if t['type'] == 'page')
        url = urlsplit(target['webSocketDebuggerUrl'])
        self.socket = socket.create_connection((url.hostname, url.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((f'GET {url.path} HTTP/1.1\r\nHost: {url.hostname}:{url.port}\r\n'
             f'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
             'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        self.buffer = b''
        while b'\r\n\r\n' not in self.buffer:
            self.buffer += self.socket.recv(4096)
        header, self.buffer = self.buffer.split(b'\r\n\r\n', 1)
        expected = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        device.require(header.startswith(b'HTTP/1.1 101') and expected in header, 'CDP handshake fails.')
        self.counter, self.events = 0, []
        self.media_sources, self.pending = set(), []
        self.guard, self.hold = False, False

    def exact(self, count):
        while len(self.buffer) < count:
            block = self.socket.recv(max(4096, count - len(self.buffer)))
            device.require(block, 'CDP closes early.')
            self.buffer += block
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def send_frame(self, data, opcode=1):
        mask = os.urandom(4)
        size = len(data)
        header = bytes([0x80 | opcode, 0x80 | size]) if size < 126 else (
            bytes([0x80 | opcode, 0xfe]) + struct.pack('!H', size) if size < 65536 else
            bytes([0x80 | opcode, 0xff]) + struct.pack('!Q', size))
        self.socket.sendall(header + mask + bytes(v ^ mask[i % 4] for i, v in enumerate(data)))

    def receive(self):
        result = b''
        while True:
            first, second = self.exact(2)
            size = second & 127
            if size == 126: size = struct.unpack('!H', self.exact(2))[0]
            if size == 127: size = struct.unpack('!Q', self.exact(8))[0]
            device.require(size < 16 * 1024**2, 'The CDP frame is too large.')
            mask = self.exact(4) if second & 128 else None
            payload = self.exact(size)
            if mask: payload = bytes(v ^ mask[i % 4] for i, v in enumerate(payload))
            opcode = first & 15
            if opcode == 8: raise RuntimeError('CDP closes.')
            if opcode == 9:
                self.send_frame(payload, 10)
                continue
            if opcode == 10: continue
            result += payload
            if first & 128: return json.loads(result)

    def send(self, method, params=None):
        self.counter += 1
        self.send_frame(json.dumps({'id': self.counter, 'method': method, 'params': params or {}}).encode())
        return self.counter

    def event(self, data):
        if data.get('method') == 'Fetch.requestPaused' and self.guard:
            event = data['params']
            url = urlsplit(event['request']['url'])
            identity = (url.hostname, url.path, parse_qs(url.query).get('id', [''])[0])
            if self.hold:
                self.pending.append(data)
            elif identity[2] and identity in self.media_sources:
                self.send('Fetch.continueRequest', {'requestId': event['requestId']})
            else:
                self.send('Fetch.failRequest', {'requestId': event['requestId'], 'errorReason': 'BlockedByClient'})
        elif data.get('method', '').startswith('Media.'):
            self.events.append(data)

    def call(self, method, params=None):
        self.socket.settimeout(30)
        wanted = self.send(method, params)
        while True:
            data = self.receive()
            self.event(data)
            if data.get('id') == wanted:
                device.require('error' not in data, 'CDP command fails: ' + json.dumps(data.get('error')))
                return data.get('result', {})

    def evaluate(self, script):
        result = self.call('Runtime.evaluate', {'expression': script, 'returnByValue': True, 'awaitPromise': True})
        device.require('exceptionDetails' not in result, 'The browser script fails.')
        return result.get('result', {}).get('value')


def family(profile, uid):
    table, roots = {}, set()
    for path in Path('/proc').iterdir():
        if not path.name.isdigit(): continue
        try:
            status = dict(line.split(':', 1) for line in (path / 'status').read_text().splitlines() if ':' in line)
            if int(status['Uid'].split()[0]) != uid: continue
            fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
            command = (path / 'cmdline').read_bytes().decode(errors='replace')
            pid = int(path.name)
            table[pid] = {'pid': pid, 'ppid': int(fields[1]), 'start': int(fields[19]),
                          'cpu_seconds': (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'),
                          'seccomp': status['Seccomp'].strip(), 'name': status['Name'].strip(),
                          'no_new_privs': status['NoNewPrivs'].strip(), 'command': command.replace('\0', ' ')}
            if str(profile) in command: roots.add(pid)
        except (OSError, ValueError, KeyError): pass
    while True:
        expanded = roots | {pid for pid, row in table.items() if row['ppid'] in roots}
        if expanded == roots: break
        roots = expanded
    return [table[p] for p in roots]


def stop(profile, uid):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for item in family(profile, uid):
            try:
                proc = Path('/proc') / str(item['pid'])
                fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
                if int(fields[19]) == item['start']: os.kill(item['pid'], sig)
            except OSError: pass
        time.sleep(1)


def decoder_state(profile, uid):
    result = []
    for item in family(profile, uid):
        proc = Path('/proc') / str(item['pid'])
        try:
            fds = set()
            for path in (proc / 'fd').iterdir():
                try:
                    value = str(path.readlink())
                    if value.startswith(('/dev/mpp_service', '/dev/dma_heap/')): fds.add(value)
                except OSError: pass
            item['devices'] = sorted(fds)
            item['libraries'] = sorted({line.rsplit(' ', 1)[-1] for line in (proc / 'maps').read_text().splitlines()
                                         if '/opt/armbian-vita-media/' in line})
            result.append(item)
        except OSError: pass
    return result


def interrupts():
    total = 0
    for line in Path('/proc/interrupts').read_text().splitlines():
        if '27b00100.rkvdec' in line:
            for value in line.split(':', 1)[1].split():
                if not value.isdigit(): break
                total += int(value)
    return total


def temperature():
    return max(int(p.read_text()) for p in Path('/sys/class/thermal').glob('thermal_zone*/temp')) / 1000


def firefox_preferences(port):
    client = socket.create_connection(('127.0.0.1', port), timeout=10)
    stream = client.makefile('rb')
    def receive():
        size = b''
        while not size.endswith(b':'):
            value = stream.read(1)
            device.require(value, 'Marionette closes.')
            size += value
        return json.loads(stream.read(int(size[:-1])))
    receive()
    count = 0
    def call(name, params):
        nonlocal count
        count += 1
        data = json.dumps([0, count, name, params]).encode()
        client.sendall(str(len(data)).encode() + b':' + data)
        response = receive()
        device.require(response[2] is None, 'Marionette command fails.')
        return response[3]
    try:
        call('WebDriver:NewSession', {'capabilities': {}})
        call('Marionette:SetContext', {'value': 'chrome'})
        data = call('WebDriver:ExecuteScript', {'script': "return Object.fromEntries(['media.hardware-video-decoding.enabled',"
            "'media.hardware-video-decoding.force-enabled','media.ffmpeg.vaapi.enabled','media.rdd-ffmpeg.enabled'].map(n=>"
            "[n,{value:Services.prefs.getBoolPref(n),userValue:Services.prefs.prefHasUserValue(n)}]));",
            'args': [], 'newSandbox': True, 'sandbox': 'system'})
        call('WebDriver:DeleteSession', {})
        return data['value']
    finally:
        stream.close()
        client.close()


def server(stage, metrics):
    page = '''<!doctype html><meta charset="utf-8"><title>Vita release video test</title>
<style>body{background:#222;color:white;font:20px sans-serif}video{width:85vw;max-height:80vh}</style>
<h1>Silent 1080p60 test</h1><video autoplay loop muted playsinline controls></video><pre></pre>
<script>const v=document.querySelector('video');v.muted=true;v.src=location.search.includes('vp9')?'/vp9.webm':'/h264.mp4';
v.play().catch(()=>{});setInterval(()=>{let q=v.getVideoPlaybackQuality();let s={time:performance.now(),
frames:q.totalVideoFrames,dropped:q.droppedVideoFrames,width:v.videoWidth,height:v.videoHeight,paused:v.paused};
document.querySelector('pre').textContent=JSON.stringify(s);fetch('/metrics',{method:'POST',body:JSON.stringify(s)});},1000);</script>'''.encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/': data, content = page, 'text/html'
            elif path in ('/h264.mp4', '/vp9.webm'):
                data = (stage / path[1:]).read_bytes()
                content = 'video/mp4' if path.endswith('mp4') else 'video/webm'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', content)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try: self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError): pass
        def do_POST(self):
            count = int(self.headers.get('Content-Length', '0'))
            if self.path != '/metrics' or not 0 < count < 4096:
                self.send_error(400)
                return
            data = json.loads(self.rfile.read(count))
            data['received'] = time.monotonic()
            metrics.append(data)
            self.send_response(204)
            self.end_headers()
    srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def youtube(client):
    client.guard = client.hold = True
    client.call('Network.enable')
    client.call('Media.enable')
    client.call('Fetch.enable', {'patterns': [{'urlPattern': '*googlevideo.com*'}, {'urlPattern': '*videoplayback*'}]})
    client.call('Network.setBlockedURLs', {'urls': ['*doubleclick.net*', '*googleadservices.com*']})
    client.call('Page.navigate', {'url': 'https://www.youtube.com/watch?v=OLxY0HDakRk'})
    metadata = None
    for _ in range(45):
        time.sleep(1)
        if 'consent.youtube.com' in (client.evaluate('location.href') or ''):
            client.evaluate("[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='Reject all')?.click()")
            continue
        metadata = client.evaluate('''(()=>{const p=window.ytInitialPlayerResponse;
          if(p?.videoDetails?.videoId!=='OLxY0HDakRk')return null;
          return {title:p.videoDetails.title,description:p.videoDetails.shortDescription,
          urls:[p.streamingData?.serverAbrStreamingUrl,...(p.streamingData?.adaptiveFormats||[]).map(f=>f.url),
          ...(p.streamingData?.formats||[]).map(f=>f.url)].filter(Boolean)};})()''')
        if metadata: break
    device.require(metadata and 'does not contain any audio channels' in metadata['description'],
                   'The silent reference metadata is unavailable.')
    for value in metadata.pop('urls'):
        url = urlsplit(value)
        identity = (url.hostname, url.path, parse_qs(url.query).get('id', [''])[0])
        if identity[0].endswith('.googlevideo.com') and identity[2]: client.media_sources.add(identity)
    device.require(client.media_sources, 'The reference media identity is unavailable.')
    client.hold = False
    for item in client.pending: client.event(item)
    client.pending = []
    return metadata


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('browser', choices=('firefox', 'chrome', 'stop'))
    parser.add_argument('codec', nargs='?', choices=('h264', 'vp9', 'youtube'))
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    device.test_guard(cfg)
    account = pwd.getpwnam(cfg['user'])
    base = Path('/var/tmp') / ('vita-browser-' + cfg['run_id'])
    base.mkdir(mode=0o711, exist_ok=True)
    device.require(not base.is_symlink() and base.stat().st_uid == 0, 'The browser test directory is not root-owned.')
    for browser in ('firefox', 'chrome'): stop(base / browser, account.pw_uid)
    if args.browser == 'stop':
        print('{}')
        return
    device.require(args.codec, 'Select a codec.')
    profile = base / args.browser
    profile.mkdir(mode=0o700, exist_ok=True)
    device.require(not profile.is_symlink(), 'The test profile is a symlink.')
    os.chown(profile, account.pw_uid, account.pw_gid)
    stage, metrics = args.config.parent, []
    srv = server(stage, metrics)
    runtime = Path('/run/user') / str(account.pw_uid)
    sockets = [p for p in runtime.glob('wayland-*') if stat.S_ISSOCK(p.stat().st_mode)]
    device.require(len(sockets) == 1, 'Unlock one GNOME Wayland session.')
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        port = reserve.getsockname()[1]
    url = f'http://127.0.0.1:{srv.server_port}/?{args.codec}'
    if args.browser == 'firefox':
        prefs = f'user_pref("marionette.port", {port});\n' + (
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("browser.startup.homepage_override.mstone", "ignore");\n')
        subprocess.run(['runuser', '-u', cfg['user'], '--', 'python3', '-c',
                        'from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.stdin.read())',
                        str(profile / 'user.js')], input=prefs, text=True, check=True)
        command = ['vita-firefox', '--no-remote', '--profile', str(profile), '--marionette',
                   '--remote-allow-system-access', '--new-window', url]
    else:
        command = ['vita-chrome', '--user-data-dir=' + str(profile), '--no-first-run',
                   '--no-default-browser-check', '--remote-debugging-address=127.0.0.1',
                   '--remote-debugging-port=' + str(port), '--new-window', 'about:blank' if args.codec == 'youtube' else url]
    env = dict(os.environ)
    for key in ('LD_PRELOAD', 'LD_LIBRARY_PATH', 'LIBVA_DRIVER_NAME', 'LIBVA_DRIVERS_PATH',
                'MOZ_DISABLE_RDD_SANDBOX', 'MOZ_DISABLE_CONTENT_SANDBOX', 'MESA_SHADER_CACHE_DISABLE'):
        env.pop(key, None)
    env.update(XDG_RUNTIME_DIR=str(runtime), DBUS_SESSION_BUS_ADDRESS='unix:path=' + str(runtime / 'bus'),
               WAYLAND_DISPLAY=sockets[0].name, XDG_SESSION_TYPE='wayland')
    result = {'browser': args.browser, 'codec': args.codec, 'launcher': command[0], 'samples': [], 'pass': False}
    client = None
    log = (stage / (args.browser + '-' + args.codec + '-console.log')).open('a')
    process = subprocess.Popen(['runuser', '-u', cfg['user'], '--'] + command, env=env,
                               cwd='/var/tmp', stdout=log, stderr=log)
    try:
        time.sleep(20)
        if args.browser == 'firefox': result['preferences'] = firefox_preferences(port)
        if args.codec == 'youtube':
            client = CDP(port)
            result['reference'] = youtube(client)
            for _ in range(60):
                client.evaluate("(()=>{const p=document.getElementById('movie_player'),v=document.querySelector('video');"
                    "p?.setPlaybackQualityRange?.('hd2160','hd2160');if(v){v.muted=true;v.loop=true;v.play().catch(()=>{});}})()")
                size = client.evaluate("[document.querySelector('video')?.videoWidth,document.querySelector('video')?.videoHeight]")
                if size == [3840, 2160]: break
                time.sleep(1)
            device.require(size == [3840, 2160], 'YouTube does not select a 4K source.')
        start, first_irq = time.monotonic(), interrupts()
        previous_cpu, cpu = {}, 0.0
        for _ in range(150 if client else 30):
            if client:
                state = client.evaluate("(()=>{const v=document.querySelector('video'),q=v?.getVideoPlaybackQuality();"
                    "return {frames:q?.totalVideoFrames,dropped:q?.droppedVideoFrames,width:v?.videoWidth,height:v?.videoHeight,"
                    "paused:v?.paused,received:performance.now()/1000};})()")
                metrics.append(state)
            heat = temperature()
            for item in family(profile, account.pw_uid):
                key = (item['pid'], item['start'])
                if key in previous_cpu: cpu += max(0, item['cpu_seconds'] - previous_cpu[key])
                previous_cpu[key] = item['cpu_seconds']
            result['samples'].append({'elapsed': time.monotonic() - start, 'temperature_c': heat,
                                      'decoder_interrupts': interrupts() - first_irq, 'cpu_seconds': cpu})
            if heat >= 85:
                result['thermal_abort'] = True
                break
            time.sleep(1)
        result['metrics'] = [m for m in metrics if client or m['received'] >= start]
        result['processes'] = decoder_state(profile, account.pw_uid)
        result['decoder_interrupts'] = interrupts() - first_irq
        result['cpu_cores'] = cpu / (time.monotonic() - start)
        if client: result['media_events'] = client.events
        values = result['metrics']
        device.require(len(values) >= 10, 'The browser reports no continuous playback metrics.')
        first, last = values[0], values[-1]
        frames, dropped = last['frames'] - first['frames'], last['dropped'] - first['dropped']
        seconds = last['received'] - first['received']
        result.update(frames=frames, dropped=dropped, seconds=seconds, rendered_fps=(frames - dropped) / seconds)
        decoding = [p for p in result['processes'] if '/dev/mpp_service' in p['devices'] and p['libraries']]
        sandbox = any(p['seccomp'] == '2' and p['name'] == 'RDD Process' for p in decoding) if args.browser == 'firefox' else (
            bool(decoding) and any('--type=renderer' in p['command'] and p['seccomp'] == '2' for p in result['processes']))
        prefs = all(v['value'] and not v['userValue'] for v in result.get('preferences', {}).values())
        forbidden = ('--no-sandbox', '--disable-gpu-sandbox', '--disable-seccomp-filter-sandbox')
        flags_ok = not any(flag in p['command'] for p in result['processes'] for flag in forbidden)
        result['pass'] = (result['decoder_interrupts'] > 100 and sandbox and prefs and not result.get('thermal_abort')
                          and flags_ok and frames > 0 and dropped / frames < 0.2 and result['rendered_fps'] > 45
                          and all(m['height'] == (2160 if client else 1080) and not m['paused'] for m in values))
    except Exception as error:
        result['error'] = str(error)
    finally:
        if client: client.socket.close()
        srv.shutdown()
        stop(profile, account.pw_uid)
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.terminate()
        log.close()
        (stage / (args.browser + '-' + args.codec + '-result.json')).write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
