"""#8536: the retired release update broker cannot be obtained from Core."""
import cifereca.plugin_api as api
from cifereca.plugin_api import brokers, models
from cifereca.brokers import build_public_brokers


def test_retired_release_update_public_contract_absent():
    for name in ("ReleaseUpdateReadBroker", "ReleaseInstallationSnapshot", "ReleaseUpdatePreview"):
        for module in (api, brokers, models):
            assert not hasattr(module, name)
    # Broker construction is lazy with respect to the service; the original
    # read-only broker was registered even without a live service.
    assert "release.update.read" not in build_public_brokers(object())
