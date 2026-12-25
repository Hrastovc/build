#!/usr/bin/env python3
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile


def prepare(destination):
    inputs = json.loads(Path(__file__).with_name('sources.json').read_text())
    destination.mkdir(parents=True, exist_ok=True)
    for source in inputs['sources']:
        output = destination / source['archive']
        if output.exists():
            data = gzip.decompress(output.read_bytes())
            if hashlib.sha256(data).hexdigest() != source['tar_sha256']:
                raise ValueError(f'Archive does not match: {output.name}')
            continue
        with tempfile.TemporaryDirectory(prefix='vita-source-') as directory:
            repo = Path(directory)
            subprocess.run(['git', 'init', '--quiet', str(repo)], check=True)
            subprocess.run(['git', '-C', str(repo), 'fetch', '--quiet', '--depth=1',
                            source['url'], source['revision']], check=True)
            commit = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'FETCH_HEAD'], text=True).strip()
            if commit != source['revision']:
                raise ValueError('Source commit does not match.')
            data = subprocess.check_output(['git', '-C', str(repo), 'archive', '--format=tar',
                                            '--prefix=' + source['name'] + '/', commit])
        if hashlib.sha256(data).hexdigest() != source['tar_sha256']:
            raise ValueError('Source archive content does not match.')
        output.write_bytes(gzip.compress(data, mtime=0))
    print(destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    prepare(parser.parse_args().destination.resolve())
