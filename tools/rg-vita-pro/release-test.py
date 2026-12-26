#!/usr/bin/env python3
"""Flash a Vita release candidate and collect guided acceptance results."""
import argparse
import datetime
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import device


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_image(manifest):
    image = manifest['images']['generic']
    name = image['image']
    device.require(Path(name).name == name and name.endswith('.img.xz'), 'The image filename is invalid.')
    for key in ('compressed_sha256', 'raw_sha256'):
        device.require(re.fullmatch('[a-f0-9]{64}', image[key]), 'The image checksum is invalid.')
    device.require(0 < image['raw_image_bytes'] < 128 * 1024**3, 'The image size is invalid.')
    device.require(manifest['hardware_boot'] in ('pending', 'pass'), 'The image audit is invalid.')
    device.require(all(image[k] == 'pass' for k in ('checksums', 'filesystem', 'contents', 'bootloader_bytes')),
                   'The image audit does not pass.')
    return image


def report(state, directory):
    results = state.get('results', {})
    latest = {name: attempts[-1] for name, attempts in results.items() if attempts}
    required = state.get('required', [])
    missing = [name for name in required if latest.get(name, {}).get('status') != 'pass']
    failed = [name for name, value in latest.items() if value['status'] in ('fail', 'error')]
    verdict = 'FAIL' if failed else 'INCOMPLETE' if missing else 'PASS'
    document = {'verdict': verdict, 'missing_or_unpassed': missing, 'failed': failed, **state}
    (directory / 'report.json').write_text(json.dumps(document, indent=2) + '\n')
    lines = ['# RG Vita Pro release acceptance', '', 'Result: **' + verdict + '**', '',
             'Image: ' + state['config']['image']['image'], '',
             'Source: `' + state['config']['release_commit'] + '`', '',
             '| Test | Result | Notes |', '|---|---|---|']
    for name in required + [n for n in latest if n not in required]:
        item = latest.get(name, {'status': 'pending', 'note': ''})
        note = item.get('note', '').replace('|', '/').replace('\n', ' ')
        lines.append(f'| {name} | {item["status"]} | {note} |')
    lines += ['', '## Release limitations', '',
              '- Chrome retains renderer seccomp. Chrome skips GPU seccomp during hardware decoding.',
              '- Microphone capture and Fairikabe validation remain deferred.',
              '- Firmware deep sleep remains unsupported. Test the installed freeze policy.',
              '- Other RK35xx boards remain untested.', '',
              'Logs can contain network names, device addresses, and monitor serials. Review logs before sharing.',
              'The report contains no Wi-Fi profile, private key, or password transcript.', '']
    (directory / 'report.md').write_text('\n'.join(lines))
    temp = directory / 'state.partial'
    temp.write_text(json.dumps(state, indent=2) + '\n')
    temp.replace(directory / 'state.json')
    return verdict


class Session:
    def __init__(self, directory, cfg, state=None):
        self.directory, self.cfg = directory, cfg
        self.state = state or {'schema': 1, 'config': cfg, 'results': {}, 'required': REQUIRED,
                               'started': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        self.state['required'] = REQUIRED
        self.bootstrap = True
        self.state.pop('interrupted', None)
        self.save()

    def save(self):
        self.state['config'] = self.cfg
        report(self.state, self.directory)

    def record(self, name, status, note='', evidence=None):
        item = {'status': status, 'note': note, 'time': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        if evidence is not None:
            path = self.directory / (name + '-' + str(time.time_ns()) + '.json')
            path.write_text(json.dumps(evidence, indent=2) + '\n')
            item['evidence'] = path.name
        self.state['results'].setdefault(name, []).append(item)
        self.save()
        print(f'{name}: {status}', flush=True)

    def passed(self, name):
        return self.state['results'].get(name, [{}])[-1].get('status') == 'pass'

    def args(self):
        cfg = self.cfg
        host = cfg['bootstrap_host'] if self.bootstrap else cfg['host']
        ipaddress.ip_address(host)
        known = cfg['bootstrap_known_hosts'] if self.bootstrap else str(self.directory / 'test-known_hosts')
        return ['-F', '/dev/null', '-i', cfg['identity'], '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
                '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=3',
                '-o', 'UserKnownHostsFile=' + known,
                '-o', 'StrictHostKeyChecking=' + ('yes' if self.bootstrap else 'accept-new')]

    def destination(self):
        return 'root@' + self.cfg['bootstrap_host' if self.bootstrap else 'host']

    def remote(self, args, timeout=60, capture=True, progress=False):
        result = subprocess.run(['ssh'] + self.args() + ([] if capture else ['-tt'])
                                + [self.destination(), shlex.join([str(a) for a in args])],
                              stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.PIPE if capture and not progress else None,
                              text=True, timeout=timeout)
        if result.returncode and capture:
            path = self.directory / ('command-error-' + str(time.time_ns()) + '.json')
            path.write_text(json.dumps({'command': [str(a) for a in args], 'exit': result.returncode,
                                        'stdout': result.stdout, 'stderr': result.stderr}, indent=2) + '\n')
        result.check_returncode()
        return result

    def put(self, source, name):
        subprocess.run(['scp'] + self.args() + [str(source), self.destination() + ':' + self.cfg['stage'] + '/' + name],
                       check=True, timeout=900)

    def get(self, name):
        target = self.directory / name
        subprocess.run(['scp'] + self.args() + [self.destination() + ':' + self.cfg['stage'] + '/' + name, str(target)],
                       check=True, timeout=1800)
        return target

    def exists(self, name):
        try:
            self.remote(['test', '-f', self.cfg['stage'] + '/' + name])
            return True
        except subprocess.CalledProcessError:
            return False

    def stage(self):
        self.remote(['install', '-d', '-m700', self.cfg['stage']])
        path = self.directory / 'config.json'
        path.write_text(json.dumps(self.cfg, indent=2) + '\n')
        for source, name in ((path, 'config.json'), (HERE / 'device.py', 'device.py'),
                             (HERE / 'media.py', 'media.py')):
            self.put(source, name)

    def action(self, name, timeout=60):
        p = self.remote(['python3', self.cfg['stage'] + '/device.py', name,
                         '--config', self.cfg['stage'] + '/config.json'], timeout, progress=name in ('flash', 'backup'))
        return json.loads(p.stdout)

    def evidence(self, label):
        try:
            data = self.action('snapshot')
            path = self.directory / (label + '-snapshot-' + str(time.time_ns()) + '.json')
            path.write_text(json.dumps(data, indent=2) + '\n')
            return data
        except Exception as error:
            (self.directory / (label + '-capture-error.txt')).write_text(str(error))
            return None

    def prompt(self, message):
        input(message + '\nPress Enter when ready. ')

    def start(self, name, instruction):
        if self.passed(name):
            print(name + ': already passes. Resume keeps this result.')
            return False
        print('\n' + name + '\n' + instruction)
        while True:
            answer = input('Run, skip, or quit? [r/s/q] ').strip().lower()
            if answer == 'q': raise KeyboardInterrupt
            if answer == 's':
                self.record(name, 'skip', input('Reason: ').strip())
                return False
            if answer in ('', 'r'): return True

    def visual(self, name, question, automatic=True, evidence=None):
        answer = input(question + ' [y/n/s] ').strip().lower()
        if answer == 's': status = 'skip'
        else: status = 'pass' if answer in ('y', 'yes') and automatic else 'fail'
        note = input('Add a note, or press Enter: ').strip() if status != 'pass' else ''
        if not automatic: note = 'Automatic checks fail. ' + note
        self.record(name, status, note, evidence)
        if status == 'fail':
            self.evidence(name + '-failure')


REQUIRED = ['flash', 'boot', 'setup-screen-touch', 'internal-desktop', 'brightness', 'controls', 'rumble', 'motion-rotation',
            'charging', 'speakers', 'headphones', 'bluetooth-audio', 'dock-configure', 'dock-unplug',
            'dock-replug', 'dock-reverse', 'usb-host', 'greeter-1', 'login-1', 'greeter-2', 'login-2',
            'greeter-restart', 'login-after-greeter-restart', 'bandwidth-rejection',
            'direct-dp', 'direct-dp-reverse', 'direct-hdmi', 'suspend-1', 'suspend-2', 'rumble-after-suspend',
            'firefox-h264', 'firefox-vp9', 'chrome-h264', 'chrome-vp9', 'youtube-4k', 'cold-boot',
            'dock-after-cold-boot']


def flash(session, erase_cid=None):
    if session.passed('flash'):
        print('The flash already passes. Resume does not erase the card again.')
        return
    session.bootstrap = True
    session.stage()
    done = json.loads(session.get('flash-result.json').read_text()) if session.exists('flash-result.json') else None
    if done:
        device.require(done['cid'] == session.cfg['target_cid'] and
                       done['raw_sha256'] == session.cfg['image']['raw_sha256'], 'The previous flash result differs.')
        session.record('flash', 'pass', 'Recovered the completed flash result.', done)
        return
    image = Path(session.cfg['images_dir']) / session.cfg['image']['image']
    device.require(sha(image) == session.cfg['image']['compressed_sha256'], 'The host image checksum differs.')
    probe = session.action('probe')
    device.validate_target(probe['target'], probe['root'], session.cfg['target_cid'])
    print('Erase TF2: ' + probe['target']['cid'] + ', ' + str(probe['target']['bytes']) + ' bytes.')
    if erase_cid is None:
        erase_cid = input('Type the full TF2 CID to authorize erasure: ').strip()
    device.require(erase_cid == session.cfg['target_cid'], 'The erase CID does not match.')
    if session.cfg.get('backup_mode') == 'none':
        session.record('recovery-backup', 'skip', 'The operator selects --no-backup.')
    else:
        if not session.exists('backup.json'):
            print('Saving the recovery archive. Keep the Vita powered.')
            session.action('backup', timeout=2100)
        session.get('backup.json')
        meta = json.loads((session.directory / 'backup.json').read_text())
        for name, key in (('recovery-rootfs.tar.zst', 'archive_sha256'), ('recovery-prefix.bin', 'prefix_sha256')):
            target = session.directory / name
            if not target.exists() or sha(target) != meta[key]:
                session.get(name)
            device.require(sha(target) == meta[key], 'The host recovery checksum differs.')
        subprocess.run(['zstd', '-t', '--quiet', str(session.directory / 'recovery-rootfs.tar.zst')], check=True)
        shutil.copyfile(session.directory / 'backup.json', session.directory / 'backup-host-verified.json')
        session.put(session.directory / 'backup-host-verified.json', 'backup-host-verified.json')
    session.put(image, image.name)
    public = Path(session.cfg['identity'] + '.pub')
    device.require(public.exists(), 'Provide the SSH public key beside the identity file.')
    session.put(public, 'test-access.pub')
    print('Writing RC image. Readback follows the write. Keep both cards inserted.')
    result = session.action('flash', timeout=2400)
    session.record('flash', 'pass' if result['status'] == 'pass' else 'fail', evidence=result)


def connect_test(session):
    session.bootstrap = False
    while True:
        print('Waiting for test-card SSH at ' + session.cfg['host'] + ' ...', flush=True)
        for _ in range(12):
            try:
                probe = session.remote(['python3', '-c',
                    "import subprocess; print(subprocess.check_output(['findmnt','-n','-o','UUID','/'],text=True).strip())"], 10)
                if probe.stdout.strip() == session.cfg['image']['root_uuid']:
                    session.stage()
                    return
            except (subprocess.SubprocessError, OSError):
                pass
            time.sleep(2)
        host = input('Enter the new Vita IP, or q to save and quit: ').strip()
        if host.lower() == 'q': raise KeyboardInterrupt
        ipaddress.ip_address(host)
        session.cfg['host'] = host
        session.save()


def boot_card(session):
    if not session.passed('boot'):
        session.bootstrap = True
        try:
            uuid = session.remote(['findmnt', '-n', '-o', 'UUID', '/'], 10).stdout.strip()
        except subprocess.SubprocessError:
            answer = input('Bootstrap SSH is unavailable. Is the RC card already booted in TF1? [y/n] ').strip().lower()
            device.require(answer in ('y', 'yes'), 'Reconnect the bootstrap system, or boot the RC card and resume.')
            uuid = session.cfg['image']['root_uuid']
        device.require(uuid in (session.cfg['bootstrap_uuid'], session.cfg['image']['root_uuid']),
                       'The connected root filesystem is unexpected.')
        if uuid == session.cfg['bootstrap_uuid']:
            session.prompt('Disconnect the dock and charger. Keep both cards inserted. Save open work.')
            session.action('shutdown-bootstrap')
            session.prompt('Wait until the Vita powers off. Store the TF1 card safely. Move TF2 into TF1.\n'
                           'Leave TF2 empty. Start the Vita with Power. Keep all cables disconnected.\n'
                           'Leave first-boot setup unfinished.')
    connect_test(session)
    data = session.action('boot')
    passed = (data['root']['cid'] == session.cfg['target_cid'] and
              data['root']['uuid'] == session.cfg['image']['root_uuid'] and
              data['kernel'] == session.cfg['kernel_release'] and
              ('BUILD_REPOSITORY_COMMIT=' + session.cfg['release_commit']) in data['release'] and
              data['hashes'] == session.cfg['boot_hashes'] and
              data['packages'] == {p['package']: p['version'] for p in session.cfg['media_packages']})
    session.record('boot', 'pass' if passed else 'fail', evidence=data)
    device.require(passed, 'The booted release identity differs.')


def display_ok(data, external=False, baseline=None):
    connectors = data.get('active_connectors', [])
    if external:
        valid = len(connectors) == 3 and all(c.startswith('DP-') for c in connectors)
    else:
        valid = connectors == ['DSI-1']
    clocks = []
    summaries = sorted(((path, text) for path, text in data.get('debug', {}).items()
                        if path.endswith('/summary') and text), key=lambda x: int(Path(x[0]).parent.name))
    for path, text in summaries[:1]:
        for block in re.split(r'(?=Video Port\d+:)', text):
            if not re.match(r'Video Port\d+: ACTIVE', block): continue
            pairs = re.findall(r'crtc_dclk\[(\d+) kHz\].*real_dclk\[(\d+) kHz\]', block)
            if not pairs:
                pairs = re.findall(r'dclk\[(\d+) kHz\].*real_dclk\[(\d+) kHz\]', block)
            if pairs: clocks.append(pairs[0])
    valid &= len(clocks) == (3 if external else 1) and all(abs(int(a) - int(b)) <= 1 for a, b in clocks)
    if external:
        payloads = []
        for path, text in data.get('debug', {}).items():
            if path.endswith('/dp_mst_info') and text:
                table = re.search(r'^payload table: ([0-9a-f ]+)$', text, re.M)
                if table: payloads = [int(x, 16) for x in table[1].split()[1:]]
        valid &= len(payloads) == 63 and len(set(payloads) - {0}) == 3
    if baseline:
        valid &= data['signature'] == baseline['signature']
        valid &= data['saved_sha256'] == baseline['saved_sha256']
    return valid


def guided(session, name, instruction, question, action='snapshot', validator=None):
    if not session.start(name, instruction): return
    try:
        data = session.action(action, timeout=90)
        session.visual(name, question, validator(data) if validator else True, data)
    except Exception as error:
        session.record(name, 'error', str(error))
        session.evidence(name)


def suite(session):
    boot_card(session)
    guided(session, 'setup-screen-touch', 'Keep setup unfinished. Check screen orientation and touch.',
           'Is setup upright, with accurate touch?', 'boot')
    if session.action('boot')['setup_pending']:
        session.prompt('Complete setup on the Vita, or use the private terminal prompts next.\n'
                       'Passwords stay outside test logs.')
        if session.action('boot')['setup_pending']:
            session.remote(['python3', session.cfg['stage'] + '/device.py', 'firstlogin',
                            '--config', session.cfg['stage'] + '/config.json'], timeout=None, capture=False)
    name = input('Enter the desktop username [' + session.cfg['user'] + ']: ').strip()
    if name:
        device.require(re.fullmatch('[a-z_][a-z0-9_-]*', name), 'The username is invalid.')
        session.cfg['user'] = name
        session.save()
        session.stage()
    session.prompt('Sign in and unlock GNOME. Keep docks disconnected.')
    session.action('inhibit')
    guided(session, 'internal-desktop', 'Check landscape, scale, and touch.',
           'Is the desktop clear, upright, and correctly scaled, with accurate touch?')
    guided(session, 'brightness', 'Move the GNOME brightness slider through low, medium, and high settings.\n'
           'Restore a comfortable brightness.', 'Does panel brightness change without flicker?')
    guided(session, 'controls', 'For 30 seconds, move both sticks fully. Press every gamepad button and stick click.\n'
           'Press Home and each D-pad direction. The capture starts now.',
           'Do the controls behave correctly?', 'controls',
           lambda d: sum(len(v['keys']) for v in d['devices'].values()) >= 17
           and sum(pair[0] != pair[1] for v in d['devices'].values() for pair in v['axes'].values()) >= 4)
    guided(session, 'rumble', 'Hold the Vita. Two short pulses start now.', 'Do you feel both pulses?', 'rumble')
    guided(session, 'motion-rotation', 'Tilt the Vita on all axes for 20 seconds.\n'
           'Then check landscape and portrait rotation with touch.',
           'Do landscape, portrait, and touch work?', 'sensors',
           lambda d: len({json.dumps(x, sort_keys=True) for x in d}) > 1)
    guided(session, 'charging', 'Connect the charger. Keep the dock disconnected.',
           'Does the battery indicator show external power?', 'power',
           lambda d: any(p['online'] == '1' for p in d.values()))
    for name, instruction in (
            ('speakers', 'Disconnect headphones. Select the speakers in Sound settings.'),
            ('headphones', 'Connect headphones. Select the headphone output in Sound settings.'),
            ('bluetooth-audio', 'Pair your Bluetooth speaker or headphones in GNOME. Select that output in Sound settings.')):
        guided(session, name, instruction + '\nLeft and right tones start after selecting Run.',
               'Are both channels clear on the selected output?', 'tones', lambda d: d['exit'] == 0)
        session.evidence(name)
    baseline_path = session.directory / 'accepted-displays.json'
    if session.start('dock-configure', 'Disconnect the charger. Connect powered HP G5 with all three monitors.\n'
            'Open GNOME Displays. Disable the built-in screen.\n'
            'Select P2720D: 2560×1440, 59.95 Hz. Select both P2213: 1680×1050, 60.00 Hz.\n'
            'Select each mode before enabling its monitor. Arrange screens. Apply and Keep Changes.'):
        data = session.action('display')
        session.visual('dock-configure', 'Are all three native desktops clear?', display_ok(data, True), data)
        if session.passed('dock-configure'):
            baseline_path.write_text(json.dumps(data, indent=2) + '\n')
    baseline = json.loads(baseline_path.read_text()) if baseline_path.exists() else None
    for name, instruction, external in (
            ('dock-unplug', 'Close Display Settings. Disconnect HP G5. Check the internal desktop and touch.', False),
            ('dock-replug', 'Reconnect HP G5 unchanged. Wait 30 seconds.', True),
            ('dock-reverse', 'Disconnect HP G5. Wait ten seconds. Flip USB-C and reconnect. Wait 30 seconds.', True),
            ('usb-host', 'Connect a keyboard and mouse through HP G5. Type text and move the pointer.', True),
            ('greeter-1', 'Save open work. Sign out. Keep HP G5 connected. Leave login visible.', False),
            ('login-1', 'Sign in and unlock GNOME. Keep HP G5 connected. Wait 30 seconds.', True),
            ('greeter-2', 'Sign out again. Keep HP G5 connected. Leave login visible.', False),
            ('login-2', 'Sign in and unlock GNOME. Wait 30 seconds.', True)):
        greeter = name.startswith('greeter')
        guided(session, name, instruction, 'Is login clear with accurate touch?' if greeter else
               'Does the expected desktop return, with correct scale, touch, and arrangement?',
               'greeter' if greeter else 'display',
               lambda d, e=external: display_ok(d, e, baseline if e else None) and (not e or baseline is not None))
        if name.startswith('login'):
            session.action('inhibit')
        if name == 'usb-host':
            session.evidence(name)
    guided(session, 'greeter-restart', 'Save work and sign out. Leave login visible.\n'
           'Select Run to restart GDM. Wait for login to return.',
           'Is login stable and clear, with accurate touch?', 'greeter-restart', lambda d: display_ok(d))
    guided(session, 'login-after-greeter-restart', 'Sign in and unlock GNOME. Wait 30 seconds.',
           'Do all three desktops and the saved arrangement return?', 'display',
           lambda d: baseline is not None and display_ok(d, True, baseline))
    session.action('inhibit')
    if session.start('bandwidth-rejection', 'Keep the accepted triple layout. Close Display Settings.'):
        since = session.remote(['date', '+%s']).stdout.strip()
        session.prompt('Open Displays.\n'
            'Select the original 59.95 Hz timing on both P2213 monitors. Keep P2720D native.\n'
            'Click Apply. Do not select Keep Changes. Allow the GNOME timeout to restore the layout.\n'
            'If needed, restore both P2213 monitors to 60.00 Hz. Close Display Settings.\n'
            'If displays stay blank, unplug the dock. Restore the accepted layout from the internal screen.')
        data = session.evidence('bandwidth-rejection')
        kernel = session.remote(['journalctl', '-k', '-b', '--no-pager', '--since=@' + since]).stdout
        detected = bool(re.search(r'(?i)ENOSPC|not enough.*bandwidth|insufficient.*bandwidth|required.*slots|No space left', kernel))
        unchanged = data is not None and baseline is not None and display_ok(data['display'], True, baseline)
        session.visual('bandwidth-rejection', 'Does the excess layout fail while the accepted layout returns?',
                       detected and unchanged, {'rejection_log_found': detected, 'restored': unchanged, 'kernel': kernel})
    for name, instruction in (
            ('direct-dp', 'Disconnect HP G5. Connect USB-C DP directly to P2720D. Select DP.\n'
                          'Select 2560×1440 in GNOME. Wait 30 seconds.'),
            ('direct-dp-reverse', 'Disconnect direct DP. Wait ten seconds. Flip USB-C and reconnect. Wait 30 seconds.'),
            ('direct-hdmi', 'Disconnect USB-C. Connect the Vita HDMI output directly to a monitor.\n'
                            'Select that monitor input. Wait 30 seconds.')):
        guided(session, name, instruction, 'Is the external desktop clear?', 'display',
               lambda d: any(not c.startswith('DSI') for c in d['active_connectors']))
    session.action('uninhibit')
    for cycle in (1, 2):
        name = 'suspend-' + str(cycle)
        if session.start(name, 'Disconnect every cable. Charge above 30 percent before starting.\n'
                'After darkness, wait 20 seconds. Press Power briefly. The RTC fallback wakes after 90 seconds.\n'
                'If wake fails, press RESET once. Restart this script with --resume. Do not select deep sleep.'):
            try:
                data = session.action('suspend', timeout=210)
                time.sleep(10)
                after = session.evidence(name)
                wifi = after is not None and bool(re.search(r'wifi:connected', after['network']['stdout']))
                session.visual(name, 'Does Power wake the Vita, with working touch, rotation, and Wi-Fi?',
                               data['pass'] and wifi, data)
            except Exception as error:
                session.record(name, 'error', str(error))
                session.prompt('Recover the Vita with RESET if needed. Confirm Wi-Fi reconnects.')
                connect_test(session)
    guided(session, 'rumble-after-suspend', 'Unlock GNOME. Hold the Vita for two rumble pulses.',
           'Do you feel both pulses?', 'rumble')
    session.prompt('Reconnect HP G5. Unlock GNOME. Confirm all three desktops return.')
    session.action('inhibit')
    prepare_clips(session)
    for browser in ('firefox', 'chrome'):
        for codec in ('h264', 'vp9'):
            name = browser + '-' + codec
            if not session.start(name, 'Keep the test browser visible. The silent pattern runs automatically.'): continue
            try:
                data = run_media(session, browser, codec)
                session.visual(name, 'Was the pattern clear and smooth?', data.get('pass', False), data)
            except Exception as error:
                session.record(name, 'error', str(error))
            finally:
                stop_media(session)
    if session.start('youtube-4k', 'Chrome opens the silent 4K frame-counter reference in the official YouTube player.\n'
            'Watch the pattern for three minutes. The test records the actual source resolution and decoder activity.'):
        try:
            data = run_media(session, 'chrome', 'youtube')
            session.visual('youtube-4k', 'Was the 4K source clear and smooth?', data.get('pass', False), data)
        except Exception as error:
            session.record('youtube-4k', 'error', str(error))
        finally:
            stop_media(session)
    if session.start('cold-boot', 'Save work. Disconnect every cable. The Vita shuts down after you select Run.'):
        session.action('uninhibit')
        before = session.action('snapshot')['boot_id']
        session.action('shutdown')
        session.prompt('Wait until power is off. Start the Vita with Power. Sign in. Keep cables disconnected.')
        connect_test(session)
        data = session.evidence('cold-boot')
        valid = data is not None and data['boot_id'] != before and display_ok(data['display'])
        valid &= data is not None and bool(re.search(r'wifi:connected', data['network']['stdout']))
        session.visual('cold-boot', 'Do the internal desktop, touch, rotation, and Wi-Fi return?', valid, data)
    guided(session, 'dock-after-cold-boot', 'Connect powered HP G5. Wait 30 seconds.',
           'Do all three desktops and the saved arrangement return?', 'display',
           lambda d: baseline is not None and display_ok(d, True, baseline))
    session.evidence('final')


def prepare_clips(session):
    clips = session.directory / 'clips'
    clips.mkdir(exist_ok=True)
    for codec, extension, options in (
            ('h264', 'mp4', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-movflags', '+faststart']),
            ('vp9', 'webm', ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-b:v', '0', '-crf', '32'])):
        path = clips / (codec + '.' + extension)
        if not path.exists():
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'lavfi', '-i',
                'testsrc2=size=1920x1080:rate=60:duration=20', '-an', '-pix_fmt', 'yuv420p', '-threads', '4']
                + options + [str(path)], check=True)
        session.put(path, path.name)


def run_media(session, browser, codec):
    try:
        p = session.remote(['python3', session.cfg['stage'] + '/media.py', browser, codec,
                            '--config', session.cfg['stage'] + '/config.json'], timeout=420)
        return json.loads(p.stdout)
    finally:
        for suffix in ('console.log', 'result.json'):
            try: session.get(browser + '-' + codec + '-' + suffix)
            except subprocess.SubprocessError: pass


def stop_media(session):
    try:
        session.remote(['python3', session.cfg['stage'] + '/media.py', 'stop',
                        '--config', session.cfg['stage'] + '/config.json'], timeout=30)
    except Exception:
        print('Test browser cleanup fails. Close the isolated test window manually.')


def main():
    sys.stdout.reconfigure(line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', choices=('all', 'flash', 'test', 'report'), default='all')
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--images-dir', type=Path)
    parser.add_argument('--host')
    parser.add_argument('--identity', type=Path)
    parser.add_argument('--known-hosts', type=Path)
    parser.add_argument('--user', default='lukah')
    parser.add_argument('--run-dir', type=Path)
    parser.add_argument('--resume', type=Path)
    parser.add_argument('--erase-cid', help='Authorize this exact TF2 CID for noninteractive flashing.')
    parser.add_argument('--no-backup', action='store_true', help='Erase without a recovery archive. Use for empty or disposable cards.')
    args = parser.parse_args()
    os.umask(0o077)
    if args.resume:
        directory = args.resume.resolve()
        lock = (directory / 'controller.lock').open('a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads((directory / 'state.json').read_text()) if (directory / 'state.json').exists() else None
        cfg = state['config'] if state else json.loads((directory / 'config.json').read_text())
        session = Session(directory, cfg, state)
        if args.no_backup:
            session.cfg['backup_mode'] = 'none'
            session.save()
        if args.host:
            ipaddress.ip_address(args.host)
            session.cfg['host'] = args.host
    else:
        device.require(all((args.manifest, args.images_dir, args.host, args.identity, args.known_hosts)),
                       'Provide --manifest, --images-dir, --host, --identity, and --known-hosts, or use --resume.')
        ipaddress.ip_address(args.host)
        manifest = json.loads(args.manifest.read_text())
        image = validate_image(manifest)
        run_id = datetime.datetime.now(datetime.timezone.utc).strftime('vita-%Y%m%dT%H%M%SZ')
        directory = (args.run_dir or Path('output/vita-tests') / run_id).resolve()
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        lock = (directory / 'controller.lock').open('a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cfg = {'schema': 1, 'run_id': run_id, 'stage': '/root/vita-release-test/' + run_id,
               'host': args.host, 'bootstrap_host': args.host, 'user': args.user,
               'identity': str(args.identity.resolve()), 'bootstrap_known_hosts': str(args.known_hosts.resolve()),
               'manifest': str(args.manifest.resolve()), 'images_dir': str(args.images_dir.resolve()),
               'image': image, 'release_commit': manifest['release_commit'], 'kernel_release': manifest['kernel_release'],
               'boot_hashes': {'kernel': manifest['kernel_sha256'], 'config': manifest['config_sha256'],
                               'dtb': image['dtb_sha256']},
               'media_packages': manifest.get('media_packages', {}).get('packages', [])}
        cfg['backup_mode'] = 'none' if args.no_backup else 'files'
        session = Session(directory, cfg)
        session.remote(['install', '-d', '-m700', cfg['stage']])
        session.put(HERE / 'device.py', 'device.py')
        probe = json.loads(session.remote(['python3', cfg['stage'] + '/device.py', 'probe']).stdout)
        device.require(probe['target'] is not None, 'Insert the authorized test card into TF2.')
        cfg.update(bootstrap_cid=probe['root']['cid'], bootstrap_uuid=probe['root']['uuid'],
                   target_cid=probe['target']['cid'])
        session.save()
    if args.action == 'report':
        print(report(session.state, directory))
        print(directory / 'report.md')
        return
    if args.action != 'flash':
        device.require(sys.stdin.isatty(), 'Run interactive testing in a terminal.')
    print('Reports: ' + str(directory))
    print('Resume: python3 ' + str(HERE / 'release-test.py') + ' all --resume ' + str(directory))
    try:
        if args.action in ('all', 'flash'):
            flash(session, args.erase_cid)
        if args.action in ('all', 'test'):
            suite(session)
        if 'runner' in session.state['results']:
            session.record('runner', 'pass', 'The resumed runner completes.')
    except KeyboardInterrupt:
        session.state['interrupted'] = True
        print('\nProgress saved. Resume with the command above.')
    except Exception as error:
        session.record('runner', 'error', str(error))
        raise
    finally:
        if not session.bootstrap:
            try: session.action('uninhibit')
            except Exception: pass
        session.save()
        print('Report: ' + str(directory / 'report.md'))


if __name__ == '__main__':
    main()
