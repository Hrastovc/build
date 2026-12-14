import copy
import importlib.machinery
import importlib.util
from pathlib import Path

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
