"""Read-only manual choices using installed, independently replaceable ZIPs."""
from zipfile import ZipFile
import json

import pytest

from cifereca.plugin_api import AttentionRequired
from tests.test_http_plain_delivery import core as core
from tests.test_runtime_contract_status import HISTORICAL, install

PROFILES = """
class Profiles:
    def activate(self, context):
        return self
    def profiles(self):
        return {"profiles": [{"profile_id": "bound", "name": "local"},
                             {"profile_id": "other", "name": "foreign"}]}
PLUGIN = Profiles()
"""
READER = """
class Reader:
    def activate(self, context):
        self.calls = []
        self.after = None
        self.case = None
        self.group = "local"
        return self
    def loan_inventories(self, names):
        self.calls.append(tuple(names))
        if self.after:
            self.after()
        loan = dict(id="sample", returned=False, expired=False, token_present=False)
        if self.case == "invalid":
            loan["expired"] = "false"
        if self.case == "error":
            raise RuntimeError("internal detail")
        if self.case in ("partial", "missing"):
            return {"complete": self.case == "missing", "profiles": []}
        loans = [loan, loan] if self.case == "duplicate" else [loan]
        return {"complete": True, "profiles": [{"profile": self.group, "loans": loans}]}
PLUGIN = Reader()
"""


def reader(core, name):
    package = "org.test." + name
    module = name.replace(".", "_")
    row = dict(id=name, version="1.0.0", type="runtime.adapter",
               entrypoint=module + ":PLUGIN", display_name=name, instantiation="singleton_public",
               enabled_by_default=True, capabilities=["loan.inventory.readonly"])
    doc = {"manifest": 1, "package": dict(id=package, version="1.0.0", name=name,
           publisher="test", plugin_api=">=1,<2"), "plugins": [row]}
    path = core.config.path.parent / (module + ".zip")
    with ZipFile(path, "w") as archive:
        archive.writestr("cifereca-plugin.json", json.dumps(doc))
        archive.writestr(module + ".py", READER)
    core.plugins.install(path)
    assert core.plugins.status(name).state == "ready"
    return core.plugins.service(name)


@pytest.mark.parametrize("case", ["alternative", "absent", "ambiguous", "disabled", "aba", "foreign",
                                  "partial", "missing", "duplicate", "invalid", "error", "disconnect"])
def test_scoped_choices(core, case):
    install(core, HISTORICAL, module=PROFILES, capable=False)
    producer = None if case == "absent" else reader(core, "runtime.inventory")
    if producer is not None:
        producer.case = case
    if case == "disconnect":
        producer.after = core.library.disconnect_configured
    elif case == "ambiguous":
        other = reader(core, "runtime.second")
    elif case == "disabled":
        core.plugins.set_enabled("runtime.inventory", False)
    elif case == "aba":
        def replace():
            core.plugins.set_enabled("runtime.inventory", False)
            core.plugins.set_enabled("runtime.inventory", True)
        producer.after = replace
    elif case == "foreign":
        producer.group = "foreign"
    db = core.storage
    aid = db.acquisition_put(dict(
        acquisition_id="sample", identity_id="test", provider_id="test", credential_id="synthetic",
        account_id="local", item_id="book", title="EPUB", status="complete",
        metadata={"adept_binding": {"adept_profile_id": "bound"}},
    ))
    before = db.acquisition_get(aid)

    def choices():
        return core.library.adept_loan_choices(aid, profile_references=["other"])

    if case == "partial":
        assert choices() == {"complete": False, "options": []}
    elif case == "alternative":
        result = choices()
        assert result["complete"] is True
        (option,) = result["options"]
        assert (option["profile_id"], option["loan_id"]) == ("bound", "sample")
    else:
        with pytest.raises(AttentionRequired) as exc:
            choices()
        assert exc.value.code == "adept_inventory_unavailable"
    if producer is not None:
        assert producer.calls == ([("local",)] if case not in ("ambiguous", "disabled") else [])
    if case == "ambiguous":
        assert not other.calls
    assert db.acquisition_get(aid) == before
    assert not db.placements()
