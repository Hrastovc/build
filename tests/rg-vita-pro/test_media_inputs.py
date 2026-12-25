import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'config/optional/boards/anbernic-rg-vita-pro/media/image-packages.py'
loader = importlib.machinery.SourceFileLoader('media_inputs', str(HELPER))
media = importlib.util.module_from_spec(importlib.util.spec_from_loader('media_inputs', loader))
loader.exec_module(media)


def manifest(directory, entries, sources=None):
    data = {'schema': 1, 'sources_sha256': sources or media.digest(media.HERE / 'sources.json'), 'packages': entries}
    (directory / 'packages.json').write_text(json.dumps(data))


def entries():
    return [{'package': name, 'version': version, 'file': name + '.deb', 'sha256': '0' * 64}
            for name, version in media.EXPECTED.items()]


def test_media_inputs_reject_a_different_source_tree(tmp_path):
    manifest(tmp_path, entries(), sources='0' * 64)
    with pytest.raises(ValueError, match='source tree'):
        media.verify(tmp_path)


def test_media_inputs_require_three_distinct_packages(tmp_path):
    manifest(tmp_path, [entries()[0]] * 3)
    with pytest.raises(ValueError, match='exactly three'):
        media.verify(tmp_path)


def test_media_inputs_reject_paths_outside_the_package_directory(tmp_path):
    items = entries()
    items[0]['file'] = '../other.deb'
    manifest(tmp_path, items)
    with pytest.raises(ValueError, match='leaves'):
        media.verify(tmp_path)


def test_media_inputs_reject_a_changed_package(tmp_path):
    items = entries()
    (tmp_path / items[0]['file']).write_bytes(b'changed package')
    manifest(tmp_path, items)
    with pytest.raises(ValueError, match='checksum'):
        media.verify(tmp_path)
