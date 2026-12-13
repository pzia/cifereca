"""Read-only manual loan choices. No authority to create or alter a binding."""
from ..plugin_api import AttentionRequired
from .source_context import source_context_epoch


def _unavailable():
    return AttentionRequired("Inventaire ADEPT indisponible.", code="adept_inventory_unavailable")


def _validate(payload, profiles):
    seen = set()
    for group in payload["profiles"]:
        name = group.get("profile") if type(group) is dict else None
        if (type(name) is not str or name not in profiles or name in seen
                or type(group.get("loans")) is not list):
            raise _unavailable()
        seen.add(name)
        ids = set()
        for loan in group["loans"]:
            key = loan.get("id") if type(loan) is dict else None
            if (type(key) is not str or not key.strip() or key in ids
                    or any(type(loan.get(k)) is not bool for k in ("expired", "returned", "token_present"))):
                raise _unavailable()
            ids.add(key)
    if payload["complete"] and seen != profiles.keys():
        raise _unavailable()


def read_choices(service, row, acquisition_id, references):
    manager = service._plugin_manager
    attachment = service._http_attachment_epoch
    source = source_context_epoch(service)
    read = service.adept_inventory_reader_for_acquisition(row, profile_references=references)
    # The existing reader admits one exact profile set. Never let a response
    # or the currently visible account broaden that set.
    _, generation, _, _, coordinates = read._inventory_cache_witness
    profiles = {name: ref for ref, name in coordinates}
    try:
        payload = read(list(profiles))
    except Exception:
        raise _unavailable() from None
    _validate(payload, profiles)
    if (service.storage.acquisition_get(acquisition_id) != row
            or service._plugin_manager is not manager
            or service._http_attachment_epoch != attachment
            or source_context_epoch(service) != source
            or manager.registry_generation != generation):
        raise _unavailable()
    return profiles, payload


def format_choices(profile_ids, inventory, provider_active):
    options = []
    for group in inventory["profiles"]:
        name = group["profile"]
        for loan in group["loans"]:
            conflict = bool(loan['returned'] and (loan['token_present'] or provider_active))
            state = ("Retour à vérifier · jeton présent" if loan['token_present'] else "Restitué côté ADEPT · prêt fournisseur encore actif") if conflict else ("Restitué" if loan["returned"] else ("Expiré" if loan["expired"] else ("Actif" if loan["token_present"] else "Sans jeton")))
            options.append({"profile_id": profile_ids[name], "profile_name": name,
                "loan_id": loan["id"], "title": loan.get("title") or "Titre non disponible",
                "state": state, "conflict": conflict, "validity": loan.get("validity"), "local_book": loan.get("local_book")})
    return {"options": options, "complete": inventory["complete"]}
