import copy
import importlib.util
import json
from pathlib import Path
import sys
import socket
import struct

import pytest


TOOLS = Path(__file__).resolve().parents[2] / 'tools/rg-vita-pro'
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location('release_runner', TOOLS / 'release-test.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
import media


@pytest.fixture
def target():
    return {'path': '/dev/mmcblk2', 'type': 'SD', 'cid': 'spare', 'mounted': False,
            'swap': False, 'holders': [], 'readonly': False}


@pytest.mark.parametrize('change', [
    {'path': '/dev/mmcblk0'}, {'type': 'MMC'}, {'cid': 'other'}, {'mounted': True},
    {'swap': True}, {'holders': ['dm-0']}, {'readonly': True},
])
def test_flash_rejects_an_unsafe_target(target, change):
    target.update(change)
    with pytest.raises(RuntimeError):
        runner.device.validate_target(target, {'disk': 'mmcblk1', 'cid': 'working'}, 'spare')


def test_flash_rejects_the_running_card(target):
    with pytest.raises(RuntimeError, match='running system'):
        runner.device.validate_target(target, {'disk': 'mmcblk2', 'cid': 'spare'}, 'spare')


def test_flash_rejects_a_root_card_cid_alias(target):
    with pytest.raises(RuntimeError, match='running system'):
        runner.device.validate_target(target, {'disk': 'mmcblk1', 'cid': 'spare'}, 'spare')


def test_flash_accepts_only_the_unused_authorized_card(target):
    runner.device.validate_target(target, {'disk': 'mmcblk1', 'cid': 'working'}, 'spare')


@pytest.mark.parametrize('status,expected', [('pass', 'PASS'), ('skip', 'INCOMPLETE'),
                                            ('fail', 'FAIL'), ('error', 'FAIL'), (None, 'INCOMPLETE')])
def test_report_never_counts_a_skipped_or_missing_test_as_pass(tmp_path, status, expected):
    state = {'required': ['touch'], 'config': {'image': {'image': 'rc.img.xz'}, 'release_commit': 'abc'},
             'results': {'touch': [{'status': status}]} if status else {}}
    assert runner.report(state, tmp_path) == expected
    assert json.loads((tmp_path / 'report.json').read_text())['verdict'] == expected


def test_report_retains_failed_attempts_after_a_successful_retry(tmp_path):
    state = {'required': ['touch'], 'config': {'image': {'image': 'rc.img.xz'}, 'release_commit': 'abc'},
             'results': {'touch': [{'status': 'fail'}, {'status': 'pass'}]}}
    assert runner.report(state, tmp_path) == 'PASS'
    assert len(json.loads((tmp_path / 'report.json').read_text())['results']['touch']) == 2


def test_display_check_requires_clock_evidence():
    assert not runner.display_ok({'active_connectors': ['DSI-1'], 'debug': {}})


def test_display_check_rejects_the_panel_clock_regression():
    data = {'active_connectors': ['DSI-1'], 'debug': {
        '/sys/kernel/debug/dri/0/summary': 'Video Port0: ACTIVE\n dclk[148500 kHz] real_dclk[125000 kHz]'}}
    assert not runner.display_ok(data)


def test_display_check_does_not_count_the_render_node_twice():
    text = 'Video Port0: ACTIVE\n dclk[142857 kHz] real_dclk[142857 kHz]'
    data = {'active_connectors': ['DSI-1'], 'debug': {
        '/sys/kernel/debug/dri/0/summary': text, '/sys/kernel/debug/dri/128/summary': text}}
    assert runner.display_ok(data)


def test_display_check_uses_the_adjusted_panel_clock():
    text = 'Video Port1: ACTIVE\n dclk[152000 kHz] crtc_dclk[142858 kHz] real_dclk[142857 kHz]'
    assert runner.display_ok({'active_connectors': ['DSI-1'], 'debug': {'/dri/0/summary': text}})


def test_display_check_rejects_an_incorrect_adjusted_panel_clock():
    text = 'Video Port1: ACTIVE\n dclk[152000 kHz] crtc_dclk[142858 kHz] real_dclk[125000 kHz]'
    assert not runner.display_ok({'active_connectors': ['DSI-1'], 'debug': {'/dri/0/summary': text}})


def test_display_check_rejects_a_changed_saved_layout():
    baseline = {'active_connectors': ['DP-2', 'DP-5', 'DP-6'], 'signature': ['native'], 'saved_sha256': 'abc',
        'debug': {'/dri/0/summary': '\n'.join(f'Video Port{i}: ACTIVE\n dclk[125000 kHz] real_dclk[125000 kHz]'
                                           for i in range(3)),
                  '/dri/0/dp_mst_info': 'payload table: 00 ' + ' '.join(['01'] * 20 + ['02'] * 20 + ['03'] * 20 + ['00'] * 3)}}
    assert runner.display_ok(baseline, True, baseline)
    changed = copy.deepcopy(baseline)
    changed['signature'] = ['fallback']
    assert not runner.display_ok(changed, True, baseline)


def test_report_action_preserves_evidence_after_interruption(tmp_path):
    state = {'required': ['boot', 'touch'], 'config': {'image': {'image': 'rc.img.xz'}, 'release_commit': 'abc'},
             'results': {'boot': [{'status': 'pass'}]}, 'interrupted': True}
    assert runner.report(state, tmp_path) == 'INCOMPLETE'
    assert json.loads((tmp_path / 'state.json').read_text())['interrupted']


def test_browser_transport_reads_fragmented_metrics():
    client, server = socket.socketpair()
    cdp = media.CDP.__new__(media.CDP)
    cdp.socket, cdp.buffer = client, b''
    try:
        server.sendall(b'\x01\x05{"id"' + b'\x80\x03:1}')
        assert cdp.receive() == {'id': 1}
    finally:
        client.close()
        server.close()


@pytest.mark.parametrize('size', [10, 300, 70000])
def test_browser_transport_masks_outgoing_commands(size):
    client, server = socket.socketpair()
    cdp = media.CDP.__new__(media.CDP)
    cdp.socket = client
    payload = b'x' * size
    try:
        cdp.send_frame(payload)
        stream = server.makefile('rb')
        first, second = stream.read(2)
        assert first == 0x81 and second & 128
        length = second & 127
        if length == 126: length = struct.unpack('!H', stream.read(2))[0]
        if length == 127: length = struct.unpack('!Q', stream.read(8))[0]
        mask, encoded = stream.read(4), stream.read(length)
        assert bytes(v ^ mask[i % 4] for i, v in enumerate(encoded)) == payload
    finally:
        client.close()
        server.close()


def test_image_validation_rejects_an_unaudited_image():
    manifest = {'hardware_boot': 'pending', 'images': {'generic': {
        'image': 'rc.img.xz', 'compressed_sha256': 'a' * 64, 'raw_sha256': 'b' * 64,
        'raw_image_bytes': 1024, 'checksums': 'fail', 'filesystem': 'pass',
        'contents': 'pass', 'bootloader_bytes': 'pass'}}}
    with pytest.raises(RuntimeError, match='audit'):
        runner.validate_image(manifest)


def test_image_validation_rejects_a_filename_escape():
    with pytest.raises(RuntimeError, match='filename'):
        runner.validate_image({'images': {'generic': {'image': '../other.img.xz'}}})
