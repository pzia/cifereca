from types import SimpleNamespace as NS

from cifereca.brokers import IdentityBrokerImpl
from cifereca.gui.consultation_capacity_host import read_capacity_for_window
from cifereca.plugin_api import consultation_capacity_lines
from cifereca.core.consultation_scope import ConsultationGroup
from tests.test_core_p1_6002_digital_loan_availability import account, active_loan, configured, runtime, spec


def state():
    a = account("paris", "secret-coordinate", "")
    b = account("bnf", "b", "reader", identity="bob")
    service = runtime([a, b], [configured("paris", "secret-coordinate"), configured("bnf", "b", "bob")],
                      [spec("paris"), spec("bnf")], [active_loan(a, "one")])
    service.identities = [NS(identity_id="alice", label="Alice"), NS(identity_id="bob", label="Bob")]
    service.current_identity = service.identities[0]
    service.config.consultation_groups = lambda: {"g": ConsultationGroup("Famille", frozenset({"bob"}))}
    return service


def test_public_broker_and_shared_lines():
    service = state()
    broker = IdentityBrokerImpl(service)
    summary, details = consultation_capacity_lines(broker.consultation_loan_capacity(kind="ensemble"))
    assert "Ensemble" in summary and "8 (2/2 comptes)" in summary
    assert "observés : 1" in summary and "reste inconnu" in summary
    assert "Alice" in str(details) and "Bob" in str(details)
    assert "secret-coordinate" not in str(details) and "Quota serveur : inconnu" in str(details)
    summary, details = consultation_capacity_lines(broker.consultation_loan_capacity(kind="group", key="g"))
    assert "Famille" in summary and "4 (1/1 comptes)" in summary and "Alice" not in str(details)
    assert broker.consultation_loan_capacity(kind="group", key="missing") is None


def test_known_no_lender_and_unavailable_distinct():
    service = state()
    service.config.provider_accounts = lambda: []
    broker = IdentityBrokerImpl(service)
    assert "aucun compte" in consultation_capacity_lines(broker.consultation_loan_capacity(kind="ensemble"))[0]
    service.config.provider_accounts = lambda: None
    summary, details = consultation_capacity_lines(broker.consultation_loan_capacity(kind="ensemble"))
    assert "aucun compte" not in summary and "indisponible" in str(details)


def test_scope_aba_during_read(monkeypatch):
    service = state()
    window = NS(service=service, config=service.config, _library_all_profiles=True,
                _library_consultation_group="g", _library_scope_generation=1)
    original = IdentityBrokerImpl.consultation_loan_capacity
    def change(self, **kw):
        window._library_scope_generation += 2
        return original(self, **kw)
    monkeypatch.setattr(IdentityBrokerImpl, "consultation_loan_capacity", change)
    assert read_capacity_for_window(window) is None
