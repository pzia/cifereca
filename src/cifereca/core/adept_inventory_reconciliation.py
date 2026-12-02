"""Reconcile local acquisition provenance against the public ADEPT inventory.

No fulfillment, profile creation, return command or local file mutation occurs
here. Preserve the facade's existing cache, profile candidate ordering, exact
recorded loan ID precedence, ambiguity rules and ledger writes. The facade
imports the path matcher at call time and injects exception/clock seams.
"""


def _same_inventory_producer(previous, current):
    """Registry identity is not a native inventory generation or fresh read."""
    return (
        type(previous) is tuple and len(previous) == 5
        and type(current) is tuple and len(current) == 5
        and type(previous[1]) is int and type(current[1]) is int
        and previous[0] is current[0] and previous[1] == current[1]
        and previous[2] == current[2] and previous[3] is current[3]
        and previous[4] == current[4]
    )


def reconcile_adept_acquisition(
    self, row, *, profile_references=None, cache=None,
    match_local_book, AttentionRequired, time,
):
    metadata = dict(row.get("metadata") or {})
    binding = dict(metadata.get("adept_binding") or {})
    path = self._adept_acquisition_path(row)
    if not path or not path.is_file():
        return {"status": "artifact_missing", "acquisition_id": row["acquisition_id"]}
    cache = cache if cache is not None else {}
    from .diagnostic_adept import adept_read_caller
    with adept_read_caller("reconciliation_candidates"):
        candidates = self.adept_inventory_candidates_for_acquisition(
            row, profile_references=profile_references, cache=cache,
        )
    if not candidates:
        return {"status": "profile_missing", "acquisition_id": row["acquisition_id"]}
    names = tuple(self._adept_profile_name(p) for p in candidates)
    # Each reconciliation must obtain an exact-origin, runtime-attested read
    # lease, including when a batch cache already contains prior inventory.
    # No vendor-specific adapter or ambient UI session is consulted here.
    with adept_read_caller("reconciliation_lease"):
        inventory_fn = self.adept_inventory_reader_for_acquisition(
            row, profile_references=profile_references,
        )
    if not callable(inventory_fn):
        raise AttentionRequired(
            "Inventaire ADEPT indisponible.", code="adept_inventory_unavailable",
        )
    # Profile names are not globally unique: one batch can process distinct
    # provider accounts, credentials, or identities. Never reuse an inventory
    # obtained for one provenance scope to attest another scope.
    scope = tuple(row.get(field) for field in (
        "identity_id", "provider_id", "credential_id", "account_id",
    ))
    inventory_key = ("adept_inventory", scope, names)
    witness = getattr(inventory_fn, "_inventory_cache_witness", None)
    if witness is not None:
        # Cached candidate rows cannot cross a same-name rebind.
        from .adept_profiles import profile_reference
        coordinates = tuple((profile_reference(p), self._adept_profile_name(p))
                            for p in candidates)
        if coordinates != witness[4]:
            raise AttentionRequired(
                "Inventaire ADEPT indisponible.", code="adept_inventory_unavailable",
            )
    witness_key = ("adept_inventory_producer", scope, names)
    previous = cache.get(witness_key)
    reusable = inventory_key in cache and (
        (witness is None and previous is None) or
        _same_inventory_producer(previous, witness)
    )
    if not reusable:
        # Never leave an old payload available after a failed replacement.
        cache.pop(inventory_key, None)
        cache.pop(witness_key, None)
        try:
            with adept_read_caller("reconciliation_inventory"):
                cache[inventory_key] = inventory_fn(list(names))
            if witness is not None:
                cache[witness_key] = witness
        except Exception:
            binding.update(inventory_status="inventory_error", return_available=False, return_verification="verification_failed")
            metadata["adept_binding"] = binding
            self.storage.acquisition_put({**row, "metadata": metadata})
            raise
    inventory = cache[inventory_key]
    # The recorded ID already takes precedence over path matches. Avoid
    # resolving every inventory path when that exact evidence exists, even
    # when multiple profiles attest the ID (which remains ambiguous).
    # No path cache, no changed lease or inventory freshness contract.
    matches = []
    if binding.get("adept_loan_id"):
        matches = [{"profile": group["profile"], "loan": loan} for group in inventory.get("profiles", [])
                   for loan in group.get("loans", []) if loan["id"] == binding["adept_loan_id"]]
    if not matches:
        matches = match_local_book(path, inventory)
    # A partial inventory cannot establish a globally unique binding.
    status = "inventory_error" if not inventory.get("complete") else ("unresolved" if not matches else ("ambiguous" if len(matches) != 1 else "resolved"))
    if status == "resolved":
        match = matches[0]; loan = match["loan"]
        profile = next(p for p in candidates if self._adept_profile_name(p) == match["profile"])
        # A prior authoritative ID is never replaced by a different candidate.
        if binding.get("adept_loan_id") and binding["adept_loan_id"] != loan["id"]:
            status = "binding_conflict"
        else:
            returned = loan["returned"]
            state = "returned" if returned else ("expired" if loan["expired"] else "active")
            binding.update(adept_profile_id=self._adept_profile_ref(profile), adept_profile_name=match["profile"],
                adept_loan_id=loan["id"], loan_state=state, token_present=loan["token_present"],
                expired=loan["expired"], validity=loan.get("validity"), inventory_status="resolved",
                inventory_checked_at=int(time.time()), return_verification=("verification_failed" if loan["token_present"] else "confirmed") if returned else "active_confirmed", binding_source=binding.get("binding_source") if binding.get("binding_source") == "manual_selection" else "public_inventory",
                return_available=False)
    if status != "resolved":
        # Keep historical IDs and files, record absence/ambiguity separately.
        binding.update(inventory_status=status, inventory_checked_at=int(time.time()), return_available=False, return_verification="verification_failed")
    metadata["adept_binding"] = binding
    self.storage.acquisition_put({**row, "metadata": metadata})
    self.diagnostics.add("ADEPT", "inventory reconciliation", "ok" if status == "resolved" else "warning",
                         detail={"status": status, "profiles": len(names), "matches": len(matches)}, level="normal")
    return {"status": status, "acquisition_id": row["acquisition_id"], "matches": len(matches), "return_available": binding.get("return_available", False)}

