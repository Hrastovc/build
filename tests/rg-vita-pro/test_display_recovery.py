import copy
import importlib.machinery
import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest


HELPER = (Path(__file__).resolve().parents[2] /
          'config/optional/boards/anbernic-rg-vita-pro/_packages/bsp-cli/usr/bin/vita-display-recovery')
loader = importlib.machinery.SourceFileLoader('recovery', str(HELPER))
recovery = importlib.util.module_from_spec(importlib.util.spec_from_loader('recovery', loader))
loader.exec_module(recovery)


@pytest.fixture
def state():
    monitors = []
    logical = []
    for index, (width, height) in enumerate(((1680, 1050), (2560, 1440), (1680, 1050), (1080, 1920))):
        name = f'DP-{index + 10}' if index < 3 else 'DSI-1'
        spec = (name, 'vendor', f'monitor-{index}', f'unit-{index}')
        mode = (f'{width}x{height}@60', width, height, 60., 1., [1., 1.25],
                {'is-current': index < 3, 'is-preferred': True})
        monitors.append((spec, [mode], {'is-builtin': index == 3, 'color-mode': 0}))
        if index < 3:
            logical.append((index * 2560, 0, 1.25, index % 2, index == 1, [spec], {}))
    return [1, monitors, logical, {'layout-mode': 1}]


class Client:
    def __init__(self, state):
        self.current = copy.deepcopy(state)
        self.requests = []

    def state(self):
        return copy.deepcopy(self.current)

    def awake(self):
        return True

    def apply(self, state, request):
        self.requests.append(copy.deepcopy(request))
        selected = {name: mode for logical in request for name, mode, props in logical[5]}
        specs = {spec[0]: spec for spec, modes, props in self.current[1]}
        for spec, modes, props in self.current[1]:
            for mode in modes:
                mode[-1]['is-current'] = selected.get(spec[0]) == mode[0]
        self.current[2] = [(*logical[:5], [specs[name] for name, mode, props in logical[5]], {})
                           for logical in request]
        self.current[0] += 1


def test_order_retains_all_requested_display_settings(state):
    before = copy.deepcopy(state)
    original = recovery.layout(state)
    ordered = recovery.ordered_layout(state)
    assert ordered[0][5][0][0] == 'DP-11'
    assert recovery.signature(ordered) == recovery.signature(original)
    assert ordered[0][0:5] == (2560, 0, 1.25, 1, True)
    assert ordered[0][5][0][2] == {'color-mode': 0}
    assert state == before


def test_internal_fallback_uses_saved_orientation_after_external_layout(state):
    saved = b'''<monitors><configuration><logicalmonitor/><logicalmonitor/></configuration>
    <configuration><logicalmonitor><scale>1.25</scale><transform><rotation>right</rotation>
    <flipped>yes</flipped></transform><monitor><monitorspec><connector>DSI-1</connector>
    </monitorspec><mode><width>1080</width><height>1920</height></mode></monitor>
    </logicalmonitor></configuration></monitors>'''
    fallback, = recovery.internal_layout(state, saved)
    assert fallback[:5] == (0, 0, 1.25, 7, True)
    assert fallback[5][0][0] == 'DSI-1'


def test_internal_fallback_retains_scale_from_a_mixed_saved_layout(state):
    saved = b'''<monitors><configuration><logicalmonitor><scale>1.25</scale>
    <monitor><monitorspec><connector>DSI-1</connector></monitorspec>
    <mode><width>1080</width><height>1920</height></mode></monitor></logicalmonitor>
    <logicalmonitor/></configuration></monitors>'''
    fallback, = recovery.internal_layout(state, saved)
    assert fallback[2:4] == (1.25, 0)


def test_internal_fallback_uses_gnome_scale_and_oriented_mode_without_saved_settings(state):
    state[1][-1][1][0] = ('1920x1080@60', 1920, 1080, 60., 1.5, [1., 1.5], {'is-preferred': True})
    fallback, = recovery.internal_layout(state, b'')
    assert fallback[2:4] == (1.5, 0)
    assert fallback[5][0][1] == '1920x1080@60'


def test_recovery_restores_the_complete_requested_layout(monkeypatch, state):
    client = Client(state)
    monkeypatch.setattr(recovery.time, 'sleep', lambda delay: None)
    monkeypatch.setattr(recovery, 'kms_outputs', lambda card: {
        f'DP-{index}': (index, True) for index in (10, 11, 12)})
    assert recovery.recover(client, state, 'card', b'')
    assert len(client.requests) == 2
    assert recovery.signature(client.requests[-1]) == recovery.signature(recovery.layout(state))


def test_recovery_keeps_a_usable_internal_layout_after_rejection(monkeypatch, state):
    client = Client(state)
    monkeypatch.setattr(recovery.time, 'sleep', lambda delay: None)
    monkeypatch.setattr(recovery, 'kms_outputs', lambda card: {'DSI-1': (1, True)})
    assert not recovery.recover(client, state, 'card', b'')
    assert len(client.requests) == 3
    assert client.requests[-1] == client.requests[0]


@pytest.mark.parametrize('change', ['topology', 'layout'])
def test_recovery_stops_when_the_user_or_topology_changes(monkeypatch, state, change):
    client = Client(state)
    apply = client.apply

    def changed(state, request):
        apply(state, request)
        if change == 'layout':
            client.current[2][0] = (20, *client.current[2][0][1:])
        else:
            client.current[1].pop(0)

    client.apply = changed
    monkeypatch.setattr(recovery.time, 'sleep', lambda delay: None)
    assert not recovery.recover(client, state, 'card', b'')
    assert len(client.requests) == 1


@pytest.fixture
def saved(state):
    document = ET.Element('monitors', version='2')
    config = ET.SubElement(document, 'configuration')
    ET.SubElement(config, 'layoutmode').text = 'logical'
    for index, logical in enumerate(state[2]):
        node = ET.SubElement(config, 'logicalmonitor')
        x, y, scale, transform, primary = logical[:5]
        for tag, value in (('x', x), ('y', y), ('scale', scale), ('primary', 'yes' if primary else 'no')):
            ET.SubElement(node, tag).text = str(value)
        rotation = ET.SubElement(node, 'transform')
        ET.SubElement(rotation, 'rotation').text = 'left' if transform else 'normal'
        monitor = ET.SubElement(node, 'monitor')
        spec = ET.SubElement(monitor, 'monitorspec')
        values = (f'DP-{index + 2}', *state[1][index][0][1:])
        for tag, value in zip(('connector', 'vendor', 'product', 'serial'), values):
            ET.SubElement(spec, tag).text = value
        mode = ET.SubElement(monitor, 'mode')
        for tag, value in zip(('width', 'height', 'rate'), state[1][index][1][0][1:4]):
            ET.SubElement(mode, tag).text = str(value)
    disabled = ET.SubElement(ET.SubElement(config, 'disabled'), 'monitorspec')
    for tag, value in zip(('connector', 'vendor', 'product', 'serial'), state[1][-1][0]):
        ET.SubElement(disabled, tag).text = value
    client = Client(state)
    client.apply(state, recovery.internal_layout(state, b''))
    state[:] = client.state()
    return document


def test_saved_layout_uses_monitor_identity_and_preserves_settings(state, saved):
    before = copy.deepcopy(state)
    request = recovery.saved_layout(state, ET.tostring(saved))
    assert [logical[5][0][0] for logical in request] == ['DP-11', 'DP-10', 'DP-12']
    assert request[0][:5] == (2560, 0, 1.25, 1, True)
    assert request[0][5] == [('DP-11', '2560x1440@60', {'color-mode': 0})]
    assert state == before


def test_saved_layout_accepts_equivalent_profiles_from_different_dock_ports(state, saved):
    duplicate = copy.deepcopy(saved.find('configuration'))
    for index, node in enumerate(duplicate.findall('logicalmonitor/monitor/monitorspec/connector')):
        node.text = f'DP-{index + 20}'
    saved.append(duplicate)
    assert recovery.saved_layout(state, ET.tostring(saved)) is not None
    duplicate.find('logicalmonitor/x').text = '25'
    assert recovery.saved_layout(state, ET.tostring(saved)) is None


def test_saved_layout_respects_an_exact_internal_only_profile(state, saved):
    config = ET.SubElement(saved, 'configuration')
    for spec, modes, props in state[1]:
        node = ET.SubElement(ET.SubElement(config, 'disabled'), 'monitorspec')
        for tag, value in zip(('connector', 'vendor', 'product', 'serial'), spec):
            ET.SubElement(node, tag).text = value
    assert recovery.saved_layout(state, ET.tostring(saved)) is None


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'unknown', 'rate', 'scale', 'setting', 'layout', 'interlace'])
def test_saved_layout_rejects_unsafe_matches(state, saved, change):
    if change == 'missing':
        state[1].pop(0)
    elif change == 'duplicate':
        state[1][1] = (('DP-11', *state[1][0][0][1:]), *state[1][1][1:])
    elif change == 'unknown':
        state[1][0] = ((*state[1][0][0][:3], 'unknown'), *state[1][0][1:])
    elif change == 'rate':
        saved.find('.//mode/rate').text = '59.94'
    elif change == 'scale':
        saved.find('.//scale').text = '2'
    elif change == 'setting':
        ET.SubElement(saved.find('.//monitor'), 'underscanning').text = 'yes'
    elif change == 'layout':
        saved.find('.//layoutmode').text = 'physical'
    elif change == 'interlace':
        state[1][0][1][0][-1]['is-interlaced'] = True
    assert recovery.saved_layout(state, ET.tostring(saved)) is None


def test_saved_layout_leaves_active_external_monitors_unchanged(state):
    assert recovery.saved_layout(state, b'<monitors/>') is None


def test_saved_layout_rejects_invalid_xml(state, saved):
    assert recovery.saved_layout(state, b'<monitors>') is None


def test_recovery_applies_the_saved_layout_after_connector_renaming(monkeypatch, state, saved):
    request = recovery.saved_layout(state, ET.tostring(saved))
    client = Client(state)
    monkeypatch.setattr(recovery.time, 'sleep', lambda delay: None)
    monkeypatch.setattr(recovery, 'kms_outputs', lambda card: {
        f'DP-{index}': (index, True) for index in (10, 11, 12)})
    assert recovery.recover(client, state, 'card', ET.tostring(saved), request)
    assert client.requests[-1] == request


def test_recreated_mst_connectors_allow_restoration_with_unchanged_names(state, saved):
    outputs = {spec[0]: (index + 200, False) for index, (spec, modes, props) in enumerate(state[1])}
    cycle = recovery.RecoveryCycle()
    cycle.observe(state, outputs, True)
    cycle.handled = True
    previous = cycle.number
    recreated = {name: (identifier + 10 if name.startswith('DP-') else identifier, active)
                 for name, (identifier, active) in outputs.items()}
    cycle.observe(state, recreated, True)
    assert cycle.number != previous
    assert not cycle.handled
    assert recovery.saved_layout(state, ET.tostring(saved)) is not None


def test_display_wake_allows_restoration_without_a_connector_change(state, saved):
    outputs = {spec[0]: (index + 200, False) for index, (spec, modes, props) in enumerate(state[1])}
    cycle = recovery.RecoveryCycle()
    cycle.observe(state, outputs, True)
    cycle.handled = True
    previous = cycle.number
    cycle.observe(state, outputs, False)
    cycle.observe(state, outputs, True)
    assert cycle.number != previous
    assert not cycle.handled
    assert recovery.saved_layout(state, ET.tostring(saved)) is not None


def test_manual_internal_layout_does_not_restart_restoration(state, saved):
    outputs = {spec[0]: (index + 200, False) for index, (spec, modes, props) in enumerate(state[1])}
    cycle = recovery.RecoveryCycle()
    cycle.observe(state, outputs, True)
    cycle.handled = True
    previous = cycle.number
    cycle.observe(state, outputs, True)
    assert cycle.number == previous
    assert cycle.handled


def test_encoder_changes_do_not_create_a_new_connection(state):
    outputs = {spec[0]: (index + 200, True) for index, (spec, modes, props) in enumerate(state[1])}
    cycle = recovery.RecoveryCycle()
    cycle.observe(state, outputs, True)
    cycle.handled = True
    previous = cycle.number
    cycle.observe(state, {name: (identifier, False) for name, (identifier, active) in outputs.items()}, True)
    assert cycle.number == previous
    assert cycle.handled


def test_kms_card_requires_the_complete_gnome_topology(monkeypatch, state):
    cards = [Path('/dev/dri/card0'), Path('/dev/dri/card1'), Path('/dev/dri/card2')]
    outputs = {spec[0]: (index + 200, False) for index, (spec, modes, props) in enumerate(state[1])}
    monkeypatch.setattr(recovery.Path, 'glob', lambda path, pattern: cards)

    def read(card):
        if card == cards[0]:
            raise OSError('Device changed.')
        return outputs if card == cards[2] else {'DSI-1': (203, False)}

    monkeypatch.setattr(recovery, 'kms_outputs', read)
    assert recovery.kms_card(state) == (cards[2], outputs)
