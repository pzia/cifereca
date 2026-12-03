"""Contract of the optional delivery lease shared by the two PNB adapters."""
from cifereca.plugin_api.delivery_admission import optional_admission_current


def test_optional_legacy_and_exact_true():
    assert optional_admission_current(None) is True
    assert optional_admission_current(lambda: True) is True
    for value in (False, 1, "true", None, [], object()):
        assert optional_admission_current(lambda: value) is False
    assert optional_admission_current(True) is False


def test_revocation_is_observed_without_caching():
    live = [True]
    lease = lambda: live[0]
    assert optional_admission_current(lease) is True
    live[0] = False
    assert optional_admission_current(lease) is False


def test_exception_fails_closed():
    def unavailable():
        raise RuntimeError("unavailable")
    assert optional_admission_current(unavailable) is False
