from types import SimpleNamespace
import pytest

from cifereca.core.provider_health_replay import ReplayUnavailable, _declared_producer


class Plugin:
    pass


def record(service):
    return SimpleNamespace(service=service, descriptor=SimpleNamespace(id='biblioaccess.la-rochelle'))


def test_legacy_default():
    assert _declared_producer(record(Plugin())) == 'biblioaccess.la-rochelle'


def test_declared_literal_and_change():
    class Declared:
        health_replay_producer = 'provider.biblioaccess'
    current = record(Declared())
    assert _declared_producer(current) == 'provider.biblioaccess'
    Declared.health_replay_producer = 'provider.other'
    assert _declared_producer(current) == 'provider.other'


def test_no_dynamic_getter():
    class Declared:
        @property
        def health_replay_producer(self):
            raise AssertionError('must not evaluate')
    with pytest.raises(ReplayUnavailable, match='replay_producer'):
        _declared_producer(record(Declared()))


@pytest.mark.parametrize('bad', (None, '', '*', 'provider.*', 'https://x', 'a\n', 'a b', ['x'], 'x'*129, True))
def test_refuses_invalid(bad):
    class Declared:
        health_replay_producer = bad
    with pytest.raises(ReplayUnavailable, match='replay_producer'):
        _declared_producer(record(Declared()))
