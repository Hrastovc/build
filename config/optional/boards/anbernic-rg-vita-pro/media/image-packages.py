#!/usr/bin/env python3
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import tempfile


HERE = Path(__file__).resolve().parent
INPUTS = json.loads((HERE / 'sources.json').read_text())
EXPECTED = {
    'armbian-vita-media': INPUTS['version'],
    'firefox-esr': INPUTS['firefox']['version'],
    'google-chrome-stable': INPUTS['chrome']['minimum_version'],
}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fields(path):
    return {name: subprocess.check_output(['dpkg-deb', '--field', str(path), name], text=True).strip()
            for name in ('Package', 'Version', 'Architecture')}


def audit(path, name):
    required = {
        'opt/armbian-vita-media/dri/rockchip_drv_video.so',
        'opt/armbian-vita-media/lib/librockchip_mpp.so.0',
        'usr/bin/vita-firefox', 'usr/bin/vita-chrome',
        'usr/share/applications/firefox-esr.desktop', 'usr/share/applications/google-chrome.desktop',
        'usr/lib/firefox-esr/defaults/pref/vita-media.js',
    }
    seen = set()
    policy = False
    process = subprocess.Popen(['dpkg-deb', '--fsys-tarfile', str(path)], stdout=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=process.stdout, mode='r|') as archive:
            for member in archive:
                entry = member.name.removeprefix('./')
                parts = PurePosixPath(entry).parts
                if member.name.startswith('/') or '..' in parts:
                    raise ValueError('Package contains an invalid path.')
                if name == 'armbian-vita-media':
                    if parts and parts[0] not in ('opt', 'usr'):
                        raise ValueError('Media package contains an unexpected path.')
                    if member.mode & 0o6000 or member.uid or member.gid:
                        raise ValueError('Media package has unexpected ownership or permissions.')
                    if 'libvita-drm-cache' in entry or 'vita-video-test' in entry:
                        raise ValueError('Experimental files enter the media package.')
                    seen.add(entry)
                    if member.issym() and (member.linkname.startswith('/') or '..' in PurePosixPath(member.linkname).parts):
                        raise ValueError('Library symlink leaves the private prefix.')
                    if member.isfile():
                        stream = archive.extractfile(member)
                        if entry.startswith('opt/'):
                            header = stream.read(20)
                            if header[:6] != b'\x7fELF\x02\x01' or int.from_bytes(header[18:20], 'little') != 183:
                                raise ValueError('Runtime library is not ARM64 ELF.')
                        elif (HERE / 'payload' / entry).is_file():
                            data = stream.read()
                            if data != (HERE / 'payload' / entry).read_bytes():
                                raise ValueError('Packaged browser configuration does not match.')
                            if entry.startswith('usr/bin/') and any(value in data for value in (
                                    b'MOZ_DISABLE_RDD_SANDBOX=1', b'--no-sandbox', b'--disable-gpu-sandbox')):
                                raise ValueError('Launcher disables a browser sandbox.')
                elif name == 'firefox-esr' and member.isfile() and entry == 'usr/lib/firefox-esr/libxul.so':
                    stream = archive.extractfile(member)
                    tail = b''
                    while block := stream.read(1024 * 1024):
                        data = tail + block
                        policy |= b'/proc/mpp_service/supports-cmd' in data
                        tail = data[-128:]
        if process.wait():
            raise ValueError('Package archive cannot be read.')
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
        process.stdout.close()
    if name == 'armbian-vita-media' and not required <= seen:
        raise ValueError('Media package omits required files.')
    if name == 'armbian-vita-media':
        with tempfile.TemporaryDirectory(prefix='vita-control-') as directory:
            subprocess.run(['dpkg-deb', '--control', str(path), directory], check=True)
            for script in ('preinst', 'postrm'):
                if (Path(directory) / script).read_bytes() != (HERE / 'payload/DEBIAN' / script).read_bytes():
                    raise ValueError('Package installer does not match the source.')
    if name == 'firefox-esr' and not policy:
        raise ValueError('Firefox omits the Rockchip RDD policy.')


def verify(directory):
    manifest = json.loads((directory / 'packages.json').read_text())
    if manifest.get('schema') != 1 or manifest.get('sources_sha256') != digest(HERE / 'sources.json'):
        raise ValueError('Package inputs do not match this source tree.')
    entries = manifest['packages']
    if len(entries) != 3 or {item['package'] for item in entries} != EXPECTED.keys():
        raise ValueError('The image needs exactly three media packages.')
    for item in entries:
        name = item['file']
        if Path(name).name != name or not name.endswith('.deb'):
            raise ValueError('Package filename leaves the package directory.')
        path = directory / name
        if path.is_symlink() or digest(path) != item['sha256']:
            raise ValueError('Package checksum does not match.')
        control = fields(path)
        if (control['Package'] != item['package'] or control['Version'] != EXPECTED[item['package']] or
                control['Architecture'] != 'arm64'):
            raise ValueError('Package identity does not match.')
        if control['Version'] != item['version']:
            raise ValueError('Manifest version does not match.')
        if item['package'] != 'google-chrome-stable':
            audit(path, item['package'])
    return entries


def collect(directory, packages):
    directory.mkdir(parents=True, exist_ok=True)
    entries = []
    for path in packages:
        control = fields(path)
        name = control['Package']
        if name not in EXPECTED or control['Version'] != EXPECTED[name] or control['Architecture'] != 'arm64':
            raise ValueError('Select the tested package versions for ARM64.')
        filename = f"{name}_{control['Version']}_arm64.deb"
        target = directory / filename
        if path.resolve() != target.resolve():
            shutil.copyfile(path, target)
        entries.append({'package': name, 'version': control['Version'], 'file': filename, 'sha256': digest(target)})
    manifest = {'schema': 1, 'sources_sha256': digest(HERE / 'sources.json'), 'packages': entries}
    (directory / 'packages.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--collect', nargs=3, type=Path, metavar=('RUNTIME', 'FIREFOX', 'CHROME'))
    parser.add_argument('--list', action='store_true')
    args = parser.parse_args()
    if args.collect:
        collect(args.directory.resolve(), args.collect)
    entries = verify(args.directory.resolve())
    if args.list:
        for item in entries:
            print(item['file'])
    else:
        print('Media package verification passes.')
