#!/usr/bin/env python3
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time


HERE = Path(__file__).resolve().parent
INPUTS = json.loads((HERE / 'sources.json').read_text())
PREFIX = Path(INPUTS['prefix'])


def run(command, **kwargs):
    subprocess.run([str(value) for value in command], check=True, **kwargs)


def build(command, log):
    with log.open('w') as stream:
        process = subprocess.Popen([str(value) for value in command], stdout=stream, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            while process.poll() is None:
                temperatures = []
                for path in Path('/sys/class/thermal').glob('thermal_zone*/temp'):
                    try:
                        temperatures.append(int(path.read_text()))
                    except OSError:
                        pass
                if max(temperatures, default=0) >= 85000:
                    raise RuntimeError('The build reaches the temperature limit.')
                time.sleep(1)
            if process.returncode:
                raise RuntimeError(f'Build fails. Read {log}.')
        finally:
            if process.poll() is None:
                import signal
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=20)


def extract(archives, destination):
    epoch = 0
    for source in INPUTS['sources']:
        data = gzip.decompress((archives / source['archive']).read_bytes())
        if hashlib.sha256(data).hexdigest() != source['tar_sha256']:
            raise ValueError('Source archive does not match: ' + source['name'])
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            if archive.pax_headers.get('comment') != source['revision']:
                raise ValueError('Source commit does not match.')
            members = archive.getmembers()
            if any(not (m.name == source['name'] or m.name.startswith(source['name'] + '/')) for m in members):
                raise ValueError('Archive path is invalid.')
            epoch = max(epoch, *(int(m.mtime) for m in members))
            if destination is not None:
                archive.extractall(destination, filter='data')
    return epoch


def package(args):
    if subprocess.check_output(['dpkg', '--print-architecture'], text=True).strip() != 'arm64':
        raise ValueError('Use an ARM64 Debian 13 build environment.')
    release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    if release.get('ID', '').strip('"') != 'debian' or release.get('VERSION_CODENAME', '').strip('"') != 'trixie':
        raise ValueError('Use Debian 13 to retain the image library ABI.')
    if not 1 <= args.jobs <= 8:
        raise ValueError('Use between one and eight build jobs.')
    args.work.mkdir(parents=True, exist_ok=args.assemble_only)
    args.output.mkdir(parents=True, exist_ok=True)
    source = args.work / 'source'
    source.mkdir(exist_ok=args.assemble_only)
    os.environ['SOURCE_DATE_EPOCH'] = str(extract(args.archives, None if args.assemble_only else source))
    stage = args.work / 'install'
    installed = stage / PREFIX.relative_to('/')
    if not args.assemble_only:
        flags = '-ffile-prefix-map=' + str(args.work) + '=/usr/src/armbian-vita-media'
        run(['cmake', '-S', source / 'mpp', '-B', args.work / 'mpp-build', '-DCMAKE_BUILD_TYPE=Release',
             '-DCMAKE_INSTALL_PREFIX=' + str(PREFIX), '-DCMAKE_INSTALL_LIBDIR=lib', '-DBUILD_TEST=OFF',
             '-DCMAKE_C_FLAGS=' + flags, '-DCMAKE_CXX_FLAGS=' + flags,
             '-DCMAKE_INSTALL_RPATH=$ORIGIN'])
        build(['cmake', '--build', args.work / 'mpp-build', '--parallel', args.jobs], args.work / 'mpp-build.log')
        run(['cmake', '--install', args.work / 'mpp-build'], env=dict(os.environ, DESTDIR=str(stage)))
        cflags = ['-O2', '-Wall', '-Wextra', '-fPIC', '-shared', flags,
                  '-I' + str(installed / 'include'), '-I' + str(installed / 'include/rockchip')]
        cflags += shlex.split(subprocess.check_output(['pkg-config', '--cflags', 'libva'], text=True))
        ldflags = ['-L' + str(installed / 'lib'), "-Wl,-rpath,'$$ORIGIN/../lib'",
                   '-lva', '-lrockchip_mpp', '-lpthread', '-ldl', '-Wl,-z,defs']
        build(['make', '-C', source / 'rockchip-vaapi', '-j' + str(args.jobs), 'RGA=no',
               'CFLAGS=' + ' '.join(cflags), 'LDFLAGS=' + ' '.join(ldflags)], args.work / 'vaapi-build.log')
    root = Path(tempfile.mkdtemp(prefix='package-', dir=args.work))
    root.chmod(0o755)
    runtime = root / PREFIX.relative_to('/')
    (runtime / 'lib').mkdir(parents=True)
    (runtime / 'dri').mkdir()
    for path in sorted((installed / 'lib').glob('librockchip*.so*')):
        if path.is_symlink():
            if not path.resolve().is_relative_to(installed):
                raise ValueError('Library symlink leaves the installation.')
            (runtime / 'lib' / path.name).symlink_to(path.readlink())
        else:
            shutil.copyfile(path, runtime / 'lib' / path.name)
    shutil.copyfile(source / 'rockchip-vaapi/rockchip_drv_video.so', runtime / 'dri/rockchip_drv_video.so')
    allowed = {'libc.so.6', 'libm.so.6', 'libdl.so.2', 'libpthread.so.0', 'libstdc++.so.6',
               'libgcc_s.so.1', 'libva.so.2', 'libdrm.so.2'}
    allowed |= {path.name for path in (runtime / 'lib').iterdir()}
    for path in runtime.rglob('*'):
        if path.is_file() and not path.is_symlink():
            needed = set(re.findall(r'\(NEEDED\).*\[(.*?)\]', subprocess.check_output(['readelf', '-d', str(path)], text=True)))
            if not needed <= allowed:
                raise ValueError('Undeclared runtime dependency: ' + str(needed - allowed))
            run(['strip', '--strip-unneeded', path])
            path.chmod(0o644)
    shutil.copytree(HERE / 'payload', root, dirs_exist_ok=True)
    doc = root / 'usr/share/doc/armbian-vita-media'
    doc.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / 'sources.json', doc / 'sources.json')
    shutil.copyfile(source / 'rockchip-vaapi/debian/copyright', doc / 'copyright')
    shutil.copyfile(source / 'mpp/debian/copyright', doc / 'copyright.mpp')
    control = root / 'DEBIAN'
    control.mkdir(exist_ok=True)
    (control / 'control').write_text(
        'Package: armbian-vita-media\nVersion: ' + INPUTS['version'] + '\nArchitecture: arm64\n'
        'Maintainer: Armbian Community <info@armbian.com>\nSection: video\nPriority: optional\n'
        'Depends: libc6 (>= 2.41), libgcc-s1, libstdc++6 (>= 14), libva2 (>= 2.22), libdrm2 (>= 2.4.124), '
        'firefox-esr (>= ' + INPUTS['firefox']['version'] + '), google-chrome-stable (>= ' + INPUTS['chrome']['minimum_version'] + ')\n'
        'Description: RG Vita Pro browser video decoding\n'
        ' Provide MPP and VA-API decoding for the vendor kernel.\n')
    output = args.output / ('armbian-vita-media_' + INPUTS['version'] + '_arm64.deb')
    for path in root.rglob('*'):
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o755)
    run(['dpkg-deb', '--root-owner-group', '--build', root, output])
    result = {'package': output.name, 'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
              'inputs': INPUTS, 'rga': False, 'source_date_epoch': os.environ['SOURCE_DATE_EPOCH']}
    (args.output / 'runtime-build.json').write_text(json.dumps(result, indent=2) + '\n')
    print(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--archives', required=True, type=Path)
    parser.add_argument('--work', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--jobs', type=int, default=2)
    parser.add_argument('--assemble-only', action='store_true')
    arguments = parser.parse_args()
    for name in ('archives', 'work', 'output'):
        setattr(arguments, name, getattr(arguments, name).resolve())
    package(arguments)
