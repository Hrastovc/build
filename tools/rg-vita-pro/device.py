#!/usr/bin/env python3
"""Run guarded release checks on the Vita."""
import argparse
import configparser
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave


def run(*args, timeout=30):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return {'exit': p.returncode, 'stdout': p.stdout, 'stderr': p.stderr}


def output(*args):
    p = run(*args)
    require(p['exit'] == 0, p['stderr'] or 'Command fails: ' + args[0])
    return p['stdout'].strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path, length=None):
    h, size = hashlib.sha256(), 0
    with Path(path).open('rb') as stream:
        while length is None or size < length:
            data = stream.read(4 * 1024**2 if length is None else min(4 * 1024**2, length - size))
            if not data:
                break
            h.update(data)
            size += len(data)
    require(length is None or size == length, 'The card read ends early.')
    return h.hexdigest()


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def root_info():
    source = output('findmnt', '-n', '-o', 'SOURCE', '/')
    blocks = output('lsblk', '-s', '-n', '-r', '-o', 'NAME,TYPE', source).splitlines()
    disks = [line.split()[0] for line in blocks if line.split()[-1] == 'disk']
    require(len(disks) == 1, 'The root disk is ambiguous.')
    disk = disks[0]
    return {'source': source, 'disk': disk, 'cid': read('/sys/class/block/' + disk + '/device/cid'),
            'uuid': output('findmnt', '-n', '-o', 'UUID', '/')}


def validate_target(target, current, expected_cid):
    require(target['path'] == '/dev/mmcblk2', 'Only TF2 can be flashed.')
    require(target['type'] == 'SD', 'TF2 is not an SD card.')
    require(target['cid'] == expected_cid, 'The TF2 CID changes.')
    require(current['disk'] != 'mmcblk2' and current['cid'] != target['cid'], 'TF2 contains the running system.')
    require(not target['mounted'] and not target['swap'] and not target['holders'], 'TF2 is in use.')
    require(not target['readonly'], 'TF2 is read-only.')


def target_info():
    path = '/dev/mmcblk2'
    require(Path(path).exists(), 'Insert the authorized card into TF2.')
    return {'path': path, 'cid': read('/sys/class/block/mmcblk2/device/cid'),
            'type': read('/sys/class/block/mmcblk2/device/type'),
            'bytes': int(output('blockdev', '--getsize64', path)),
            'readonly': output('blockdev', '--getro', path) != '0',
            'mounted': bool(output('lsblk', '-n', '-r', '-o', 'MOUNTPOINTS', path)),
            'swap': any(line.split()[0].startswith(path) for line in Path('/proc/swaps').read_text().splitlines()[1:]),
            'holders': [str(p) for block in Path('/sys/class/block').glob('mmcblk2*')
                        for p in (block / 'holders').iterdir()]}


def flash_guard(cfg):
    current, target = root_info(), target_info()
    require(current['cid'] == cfg['bootstrap_cid'] and current['uuid'] == cfg['bootstrap_uuid'],
            'The bootstrap system changes.')
    validate_target(target, current, cfg['target_cid'])
    require(target['bytes'] > cfg['image']['raw_image_bytes'], 'The image exceeds TF2 capacity.')
    return target


def test_guard(cfg):
    info = root_info()
    require(info['cid'] == cfg['target_cid'] and info['uuid'] == cfg['image']['root_uuid'],
            'Boot the flashed test card from TF1.')


def backup(cfg, stage):
    target = flash_guard(cfg)
    archive, prefix = stage / 'recovery-rootfs.tar.zst', stage / 'recovery-prefix.bin'
    require(not archive.exists(), 'A recovery archive already exists. Verify or use a new run directory.')
    require(shutil.disk_usage(stage).free > 12 * 1024**3, 'The bootstrap card needs 12 GiB free.')
    mount = stage / 'backup-mount'
    mount.mkdir(exist_ok=True)
    output('mount', '-o', 'ro,noload,nosuid,nodev,noexec', '/dev/mmcblk2p1', str(mount))
    try:
        used = shutil.disk_usage(mount).used
        require(shutil.disk_usage(stage).free > used + 1024**3, 'The recovery archive needs more space.')
        uuid = output('blkid', '-s', 'UUID', '-o', 'value', '/dev/mmcblk2p1')
        subprocess.run(['tar', '--one-file-system', '--numeric-owner', '--acls', '--xattrs', '--sparse',
                        '--zstd', '-cpf', str(archive), '-C', str(mount), '.'], check=True, timeout=1800)
    finally:
        output('umount', str(mount))
    with open('/dev/mmcblk2', 'rb') as src, prefix.open('xb') as dst:
        dst.write(src.read(16 * 1024**2))
    result = {'cid': target['cid'], 'bytes': target['bytes'], 'root_uuid': uuid,
              'archive_sha256': digest(archive), 'prefix_sha256': digest(prefix), 'used_bytes': used}
    (stage / 'backup.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def provision(cfg, mount, stage):
    active = output('nmcli', '-t', '-f', 'UUID,TYPE', 'connection', 'show', '--active').splitlines()
    active = [line.split(':', 1)[0] for line in active if line.endswith(':802-11-wireless')]
    require(len(active) == 1, 'Connect one Wi-Fi network before flashing.')
    profiles = []
    for path in Path('/etc/NetworkManager/system-connections').glob('*'):
        if not path.is_file():
            continue
        c = configparser.ConfigParser(interpolation=None)
        c.read(path)
        if c.get('connection', 'uuid', fallback='') == active[0]:
            profiles.append(path)
    require(len(profiles) == 1, 'The active Wi-Fi profile is not unique.')
    destination = mount / 'etc/NetworkManager/system-connections' / profiles[0].name
    shutil.copyfile(profiles[0], destination)
    destination.chmod(0o600)
    key = stage / 'test-access.pub'
    output('ssh-keygen', '-l', '-f', str(key))
    ssh = mount / 'root/.ssh'
    ssh.mkdir(mode=0o700, exist_ok=True)
    ssh.chmod(0o700)
    with (ssh / 'authorized_keys').open('x') as stream:
        stream.write(key.read_text().strip() + '\n')
    (ssh / 'authorized_keys').chmod(0o600)


def flash(cfg, stage):
    import lzma
    flash_guard(cfg)
    image = stage / cfg['image']['image']
    require(digest(image) == cfg['image']['compressed_sha256'], 'The staged image checksum differs.')
    if cfg.get('backup_mode') != 'none':
        verified = json.loads((stage / 'backup-host-verified.json').read_text())
        original = json.loads((stage / 'backup.json').read_text())
        require(verified == original and original['cid'] == cfg['target_cid'], 'Verify the recovery backup on the host.')
    require(not (stage / 'flash-result.json').exists(), 'This run already flashes a card.')
    flash_guard(cfg)
    h, total, last = hashlib.sha256(), 0, time.monotonic()
    fd = os.open('/dev/mmcblk2', os.O_WRONLY | os.O_EXCL)
    try:
        with lzma.open(image, 'rb') as stream:
            while data := stream.read(4 * 1024**2):
                require(total + len(data) <= cfg['image']['raw_image_bytes'], 'The image exceeds its declared size.')
                h.update(data)
                view = memoryview(data)
                while view:
                    count = os.write(fd, view)
                    require(count > 0, 'The card write stops early.')
                    view = view[count:]
                total += len(data)
                if time.monotonic() - last > 15:
                    print(f'Written {total // 1024**2} MiB.', file=sys.stderr, flush=True)
                    last = time.monotonic()
        os.fsync(fd)
    finally:
        os.close(fd)
    require(total == cfg['image']['raw_image_bytes'] and h.hexdigest() == cfg['image']['raw_sha256'],
            'The decoded image checksum differs.')
    output('blockdev', '--flushbufs', '/dev/mmcblk2')
    require(digest('/dev/mmcblk2', total) == cfg['image']['raw_sha256'], 'Card readback fails.')
    output('blockdev', '--rereadpt', '/dev/mmcblk2')
    output('udevadm', 'settle', '--timeout=30')
    require(output('blkid', '-s', 'UUID', '-o', 'value', '/dev/mmcblk2p1') == cfg['image']['root_uuid'],
            'The new root UUID differs.')
    mount = stage / 'flash-mount'
    mount.mkdir(exist_ok=True)
    output('mount', '-o', 'nosuid,nodev,noexec', '/dev/mmcblk2p1', str(mount))
    try:
        provision(cfg, mount, stage)
        os.sync()
    finally:
        output('umount', str(mount))
    result = {'status': 'pass', 'cid': cfg['target_cid'], 'bytes': total, 'raw_sha256': h.hexdigest(),
              'readback': 'pass', 'test_access': 'Wi-Fi and SSH public key on this card only.'}
    (stage / 'flash-result.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def user_command(cfg, command):
    account = pwd.getpwnam(cfg['user'])
    runtime = '/run/user/' + str(account.pw_uid)
    environment = {'XDG_RUNTIME_DIR': runtime, 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + runtime + '/bus'}
    shells = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit(): continue
        try:
            if proc.stat().st_uid == account.pw_uid and (proc / 'comm').read_text().strip() == 'gnome-shell':
                shells.append(proc)
        except OSError: pass
    if len(shells) == 1:
        try:
            values = dict(item.split(b'=', 1) for item in (shells[0] / 'environ').read_bytes().split(b'\0') if b'=' in item)
            for key in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_SESSION_TYPE'):
                if key.encode() in values: environment[key] = values[key.encode()].decode()
        except OSError: pass
    return ['runuser', '-u', cfg['user'], '--', 'env'] + [k + '=' + v for k, v in environment.items()] + command


DISPLAY_CLIENT = '''
import json
from gi.repository import Gio,GLib
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
state=bus.call_sync('org.gnome.Mutter.DisplayConfig','/org/gnome/Mutter/DisplayConfig',
 'org.gnome.Mutter.DisplayConfig','GetCurrentState',None,None,Gio.DBusCallFlags.NONE,10000,None)
def plain(v):
 if isinstance(v,GLib.Variant):return plain(v.unpack())
 if isinstance(v,dict):return {k:plain(x) for k,x in v.items()}
 if isinstance(v,(tuple,list)):return [plain(x) for x in v]
 return v
print(json.dumps(plain(state)))
'''


def display(cfg, user=None):
    if user:
        cfg = dict(cfg, user=user)
    p = run(*user_command(cfg, ['python3', '-c', DISPLAY_CLIENT]))
    result = {'gnome_call': p, 'signature': [], 'active_connectors': []}
    if p['exit'] == 0:
        state = json.loads(p['stdout'])
        result['gnome'] = state
        modes = {tuple(spec): [m[0] for m in choices if m[-1].get('is-current')]
                 for spec, choices, props in state[1]}
        for x, y, scale, transform, primary, specs, props in state[2]:
            result['active_connectors'] += [spec[0] for spec in specs]
            result['signature'].append({'x': x, 'y': y, 'scale': scale, 'transform': transform,
                'primary': primary, 'monitors': sorted([{'identity': spec[1:], 'modes': modes.get(tuple(spec))}
                    for spec in specs], key=lambda s: s['identity'])})
        result['signature'].sort(key=lambda s: (s['x'], s['y']))
    result['debug'] = {str(p): read(p) for pattern in ('*/*', '*/*/*')
                       for p in Path('/sys/kernel/debug/dri').glob(pattern)
                       if p.name in ('summary', 'dp_status', 'dp_mst_info') and p.is_file()}
    result['saved_sha256'] = None
    home = Path(pwd.getpwnam(cfg['user']).pw_dir)
    if (home / '.config/monitors.xml').exists():
        result['saved_sha256'] = digest(home / '.config/monitors.xml')
    return result


def snapshot(cfg):
    commands = {
        'kernel': ['uname', '-a'], 'packages': ['dpkg-query', '-W', '-f=${Package}\t${Version}\n'],
        'services': ['systemctl', '--failed', '--no-pager'],
        'kernel_log': ['journalctl', '-k', '-b', '--no-pager', '-n', '1800'],
        'display_log': ['journalctl', '-b', '--no-pager', '-n', '400', '-u', 'gdm', '-u', 'gdm3',
                        '-u', 'armbian-firstrun-gui', '-u', 'iio-sensor-proxy', '-u', 'vita-panel-touch-fix'],
        'sessions': ['loginctl', 'list-sessions', '--no-legend'],
        'network': ['nmcli', '-t', '-f', 'DEVICE,TYPE,STATE', 'device'],
        'rfkill': ['rfkill', 'list'], 'audio': user_command(cfg, ['wpctl', 'status']),
        'input': ['cat', '/proc/bus/input/devices'], 'storage': ['lsblk', '-b', '-o', 'NAME,SIZE,TYPE,MOUNTPOINTS'],
        'usb': ['lsusb', '-t'],
    }
    result = {name: run(*cmd) for name, cmd in commands.items()}
    result.update(root=root_info(), boot_id=read('/proc/sys/kernel/random/boot_id'),
                  release=read('/etc/armbian-release'), display=display(cfg),
                  power=power(), sensors=sensors(), sleep_policy=run('systemd-analyze', 'cat-config', 'systemd/sleep.conf'))
    result['device_tree'] = read('/sys/firmware/devicetree/base/model')
    result['backlight'] = {p.name: {k: read(p / k) for k in ('brightness', 'actual_brightness', 'max_brightness')}
                           for p in Path('/sys/class/backlight').iterdir()}
    return result


def idle(cfg, stop=False):
    unit = 'vita-test-idle-' + cfg['run_id']
    if stop:
        return run(*user_command(cfg, ['systemctl', '--user', 'stop', unit]))
    active = run(*user_command(cfg, ['systemctl', '--user', 'is-active', '--quiet', unit]))
    if active['exit'] == 0:
        return {'exit': 0, 'stdout': 'The test idle inhibitor is active.', 'stderr': ''}
    return run(*user_command(cfg, ['systemd-run', '--user', '--collect', '--unit=' + unit,
        '--property=RuntimeMaxSec=3600', '--property=PartOf=graphical-session.target',
        '/usr/bin/gnome-session-inhibit', '--inhibit-only', '--inhibit', 'idle',
        '--app-id=org.armbian.VitaReleaseTest', '--reason=Release acceptance']))


def greeter_restart(cfg):
    uid = str(pwd.getpwnam(cfg['user']).pw_uid)
    for line in output('loginctl', 'list-sessions', '--no-legend').splitlines():
        fields = line.split()
        require(not (len(fields) > 3 and fields[1] == uid and fields[3] == 'seat0'),
                'Sign out before restarting GDM.')
    output('systemctl', 'restart', 'display-manager.service')
    time.sleep(10)
    return display(cfg, 'Debian-gdm')


def power():
    return {p.name: {key: read(p / key) for key in ('type', 'online', 'status', 'capacity', 'voltage_now',
             'current_now', 'charge_full_design', 'charge_full', 'temp')} for p in Path('/sys/class/power_supply').iterdir()}


def sensors():
    return {p.name: {q.name: read(q) for q in p.glob('*')
                    if re.fullmatch(r'name|in_(accel|anglvel)_[xyz]_raw|in_temp_raw|in_.*scale', q.name)}
            for p in Path('/sys/bus/iio/devices').glob('iio:device*')}


def controls():
    import evdev
    devices = [evdev.InputDevice(path) for path in evdev.list_devices()]
    selected = [d for d in devices if any(term in d.name.lower() for term in ('gamepad', 'joypad', 'adc-keys', 'gpio-keys'))]
    require(selected, 'The gamepad input device is missing.')
    counts = {d.path: {'name': d.name, 'keys': [], 'axes': {}, 'capabilities': d.capabilities()} for d in selected}
    start = time.monotonic()
    try:
        while time.monotonic() - start < 30:
            ready, _, _ = select.select(selected, [], [], 1)
            for device in ready:
                for event in device.read():
                    item = counts[device.path]
                    if event.type == evdev.ecodes.EV_KEY and event.value == 1 and event.code not in item['keys']:
                        item['keys'].append(event.code)
                    if event.type == evdev.ecodes.EV_ABS:
                        pair = item['axes'].setdefault(str(event.code), [event.value, event.value])
                        pair[:] = [min(pair[0], event.value), max(pair[1], event.value)]
    finally:
        for d in devices:
            d.close()
    return {'devices': counts}


def rumble():
    from evdev import InputDevice, list_devices, ecodes, ff
    devices = [InputDevice(p) for p in list_devices()]
    matches = [d for d in devices if ecodes.FF_RUMBLE in d.capabilities().get(ecodes.EV_FF, [])]
    try:
        require(len(matches) == 1, 'The rumble device is not unique.')
        d = matches[0]
        for strong, weak, ms in ((65535, 0, 250), (0, 65535, 500)):
            effect = ff.Effect(ecodes.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(ms, 0),
                               ff.EffectType(ff_rumble_effect=ff.Rumble(strong, weak)))
            eid = d.upload_effect(effect)
            try:
                d.write(ecodes.EV_FF, eid, 1)
                time.sleep(ms / 1000 + 1)
            finally:
                d.erase_effect(eid)
        return {'device': d.name, 'pulses': 2}
    finally:
        for d in devices:
            d.close()


def tones(cfg, stage):
    path = stage / 'stereo.wav'
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        for channel in (0, 1):
            for i in range(48000):
                value = int(3000 * math.sin(2 * math.pi * 440 * i / 48000))
                stream.writeframesraw(struct.pack('<hh', value if channel == 0 else 0, value if channel == 1 else 0))
            stream.writeframesraw(bytes(48000))
    path.chmod(0o644)
    # The user needs directory traversal, without access to root logs.
    fd, name = tempfile.mkstemp(prefix='vita-tones-', suffix='.wav', dir='/var/tmp')
    public = Path(name)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(path.read_bytes())
    public.chmod(0o644)
    try:
        return run(*user_command(cfg, ['pw-play', '--volume=0.25', str(public)]))
    finally:
        public.unlink(missing_ok=True)


def suspend(cfg, stage):
    require('SuspendState=freeze' in output('systemd-analyze', 'cat-config', 'systemd/sleep.conf'),
            'The installed policy does not select freeze.')
    require('[none]' in read('/sys/power/pm_test'), 'A PM test is active.')
    supplies = power()
    require(all(p['online'] != '1' for p in supplies.values()), 'Disconnect external power and docks.')
    require(any(p['type'] == 'Battery' and int(p['capacity'] or 0) >= 30 for p in supplies.values()),
            'Charge the battery above 30 percent.')
    alarm = Path('/sys/class/rtc/rtc0/wakealarm')
    require(read(alarm) in ('', '0'), 'Another RTC alarm is armed.')
    require(read('/sys/class/rtc/rtc0/device/power/wakeup') == 'enabled', 'RTC wake is disabled.')
    def snap():
        return {'boot_id': read('/proc/sys/kernel/random/boot_id'), 'monotonic': time.monotonic(),
                'boottime': time.clock_gettime(time.CLOCK_BOOTTIME),
                'success': int(read('/sys/power/suspend_stats/success') or 0),
                'fail': int(read('/sys/power/suspend_stats/fail') or 0),
                'wakeup_irq': read('/sys/power/pm_wakeup_irq'), 'wifi': run('nmcli', '-t', '-f', 'TYPE,STATE', 'device')}
    before = snap()
    (stage / 'suspend-before.json').write_text(json.dumps(before))
    alarm.write_text('+90\n')
    armed = read(alarm)
    try:
        result = run('systemctl', 'suspend', timeout=150)
        after = snap()
        elapsed = (after['boottime'] - before['boottime']) - (after['monotonic'] - before['monotonic'])
        report = {'command': result, 'before': before, 'after': after, 'sleep_seconds': elapsed,
                  'pass': result['exit'] == 0 and after['success'] == before['success'] + 1
                          and after['fail'] == before['fail'] and after['boot_id'] == before['boot_id'] and 1 < elapsed < 75}
        (stage / 'suspend-result.json').write_text(json.dumps(report, indent=2))
        return report
    finally:
        if read(alarm) == armed:
            alarm.write_text('0\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('probe', 'backup', 'flash', 'snapshot', 'display', 'greeter', 'controls',
                        'rumble', 'sensors', 'tones', 'suspend', 'power', 'shutdown', 'shutdown-bootstrap', 'boot',
                        'firstlogin', 'inhibit', 'uninhibit', 'greeter-restart'))
    parser.add_argument('--config', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    require(os.geteuid() == 0, 'Run the device helper as root.')
    if args.action == 'probe':
        result = {'root': root_info(), 'target': target_info() if Path('/dev/mmcblk2').exists() else None}
    else:
        cfg = json.loads(args.config.read_text())
        stage = args.config.parent
        if args.action in ('backup', 'flash'):
            result = globals()[args.action](cfg, stage)
        elif args.action == 'shutdown-bootstrap':
            current = root_info()
            require(current['cid'] == cfg['bootstrap_cid'] and current['uuid'] == cfg['bootstrap_uuid'],
                    'The bootstrap system changes.')
            require((stage / 'flash-result.json').exists(), 'Flash verification is missing.')
            result = run('systemd-run', '--on-active=5', '--unit=vita-release-shutdown', '/usr/bin/systemctl', 'poweroff')
        else:
            test_guard(cfg)
            if args.action == 'boot':
                result = {'root': root_info(), 'kernel': output('uname', '-r'), 'release': read('/etc/armbian-release'),
                          'setup_pending': Path('/root/.not_logged_in_yet').exists(),
                          'hashes': {key: digest(path) for key, path in {
                              'kernel': '/boot/vmlinuz-' + cfg['kernel_release'],
                              'config': '/boot/config-' + cfg['kernel_release'],
                              'dtb': '/boot/dtb-' + cfg['kernel_release'] + '/rockchip/rk3576-anbernic-rg-vita-pro.dtb'}.items()},
                          'packages': {p['package']: output('dpkg-query', '-W', '-f=${Version}', p['package'])
                                       for p in cfg.get('media_packages', [])}}
            elif args.action in ('inhibit', 'uninhibit'): result = idle(cfg, args.action == 'uninhibit')
            elif args.action == 'greeter-restart': result = greeter_restart(cfg)
            elif args.action == 'firstlogin':
                require(sys.stdin.isatty(), 'Run account setup with a terminal.')
                subprocess.run(['systemctl', 'stop', 'armbian-firstrun-gui.service'], check=True)
                os.execv('/bin/bash', ['bash', '/usr/lib/armbian/armbian-firstlogin'])
            elif args.action == 'snapshot': result = snapshot(cfg)
            elif args.action == 'display': result = display(cfg)
            elif args.action == 'greeter': result = display(cfg, 'Debian-gdm')
            elif args.action == 'controls': result = controls()
            elif args.action == 'rumble': result = rumble()
            elif args.action == 'sensors':
                result = []
                for _ in range(40):
                    result.append(sensors())
                    time.sleep(0.5)
            elif args.action == 'tones': result = tones(cfg, stage)
            elif args.action == 'suspend': result = suspend(cfg, stage)
            elif args.action == 'power': result = power()
            elif args.action == 'shutdown':
                result = run('systemd-run', '--on-active=5', '--unit=vita-release-shutdown', '/usr/bin/systemctl', 'poweroff')
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
