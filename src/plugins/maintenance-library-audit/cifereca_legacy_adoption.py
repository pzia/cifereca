"""Confirme l’adoption legacy via le broker public Core (#8778)."""
from __future__ import annotations

from cifereca.plugin_api import (
    LibraryMutationPlan,
    LibraryMutationRequest,
    LibraryMutationResult,
    MaintenancePlan,
    MaintenanceResult,
    MaintenanceToolInfo,
)

_MAX_PAIRS = 1000
_MAX_GROUPS = 5000
_FACT_NAMES = {
    "identity_id",
    "inventory_status",
    "pairs",
    "blocked_pairs",
    "blocked_groups",
    "deferred",
    "read_failures",
}


class LegacyAdoptionTool:
    info = MaintenanceToolInfo(
        id="library.legacy.adoption",
        title="Adopter les placements legacy",
        description=(
            "Efface uniquement les anciens labels provider/item des placements "
            "legacy vérifiés ; aucun fichier ni historique n’est supprimé."
        ),
        icon_name="document-save-symbolic",
        scope="identity",
        danger_level="destructive",
        supports_dry_run=True,
        cancellable=True,
    )

    def __init__(self):
        self.context = None

    def activate(self, context):
        self.context = context
        return self

    def deactivate(self):
        self.context = None

    def describe(self):
        return self.info

    def _broker(self):
        if self.context is None:
            raise RuntimeError("maintenance_unavailable")
        broker = self.context.broker("library.maintenance")
        if (
            broker is None
            or not callable(getattr(broker, "canonical_placement_inventory", None))
            or not callable(getattr(broker, "plan", None))
            or not callable(getattr(broker, "run", None))
        ):
            raise RuntimeError("legacy_adoption_unavailable")
        return broker

    @staticmethod
    def _valid_id(value):
        return (
            type(value) is str
            and 0 < len(value) <= 256
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
        )

    @staticmethod
    def _valid_token(value):
        return (
            type(value) is str
            and len(value) == 64
            and all(char in "0123456789abcdef" for char in value)
        )

    @staticmethod
    def _valid_reason(value):
        return (
            type(value) is str
            and 0 < len(value) <= 128
            and value.isascii()
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
        )

    @staticmethod
    def _request(candidate_id, keeper_id, action):
        options = {"action": "preview"}
        if action == "commit":
            options = {"action": "commit", "confirmed": True}
        return LibraryMutationRequest(
            "legacy_adopt",
            placement_id=candidate_id,
            keep_placement_id=keeper_id,
            options=options,
        )

    @staticmethod
    def _matching_plan(prepared, request, action):
        expected_changes = () if action == "preview" else (request.placement_id,)
        return (
            type(prepared) is LibraryMutationPlan
            and prepared.operation == "legacy_adopt"
            and type(prepared.request) is LibraryMutationRequest
            and prepared.request == request
            and prepared.destructive is (action == "commit")
            and prepared.changes == expected_changes
            and type(prepared.facts) is dict
            and prepared.facts.get("action") == action
        )

    @classmethod
    def _preview_admission(cls, prepared, request):
        if not cls._matching_plan(prepared, request, "preview"):
            return None
        facts = prepared.facts
        status = facts.get("status")
        reason = facts.get("reason")
        if (
            status == "review_required"
            and reason == "verified_pair_source_scope"
            and cls._valid_token(facts.get("review_token"))
        ):
            return "admitted"
        if (
            status == "blocked"
            and cls._valid_reason(reason)
            and facts.get("review_token") == ""
        ):
            return "blocked"
        return None

    @classmethod
    def _commit_plan_valid(cls, prepared, request):
        return (
            cls._matching_plan(prepared, request, "commit")
            and prepared.facts.get("status") == "review_required"
            and prepared.facts.get("reason") == "verified_pair_source_scope"
            and cls._valid_token(prepared.facts.get("review_token"))
        )

    @classmethod
    def _candidates(cls, inventory):
        status = getattr(inventory, "status", None)
        groups = getattr(inventory, "groups", None)
        if status not in ("reviewed", "partial"):
            return [], 0, 0, 1, "unavailable"
        if type(groups) not in (tuple, list) or len(groups) > _MAX_GROUPS:
            return [], 0, 0, 1, status
        candidates = []
        blocked_groups = 0
        failures = 0
        for group in groups:
            try:
                group_status = getattr(group, "status", None)
                reason = getattr(group, "reason", None)
                if group_status == "blocked":
                    if not cls._valid_reason(reason):
                        failures += 1
                    else:
                        blocked_groups += 1
                    continue
                if group_status == "unique":
                    continue
                if group_status != "candidate_review":
                    failures += 1
                    continue
                if reason == "physical_and_reference_review_required":
                    continue
                if reason != "legacy_adoption_required":
                    failures += 1
                    continue
                rows = getattr(group, "placements", None)
                if type(rows) not in (tuple, list) or len(rows) != 2:
                    failures += 1
                    continue
                parsed = []
                for row in rows:
                    placement_id = getattr(row, "placement_id", None)
                    state = getattr(row, "state", None)
                    bound = getattr(row, "legacy_source_bound", None)
                    if (
                        not cls._valid_id(placement_id)
                        or state != "present"
                        or type(bound) is not bool
                    ):
                        raise ValueError("invalid_inventory_row")
                    parsed.append((placement_id, bound))
                if (
                    parsed[0][0] == parsed[1][0]
                    or sorted(bound for _placement_id, bound in parsed) != [False, True]
                ):
                    raise ValueError("invalid_legacy_pair")
                legacy = next(item for item in parsed if item[1])
                canonical = next(item for item in parsed if not item[1])
                candidates.append((legacy[0], canonical[0]))
            except Exception:
                failures += 1
        candidates.sort()
        seen_candidates = set()
        seen_keepers = set()
        for candidate_id, keeper_id in candidates:
            if (
                candidate_id in seen_candidates
                or keeper_id in seen_keepers
                or candidate_id in seen_keepers
                or keeper_id in seen_candidates
            ):
                failures += 1
            seen_candidates.add(candidate_id)
            seen_keepers.add(keeper_id)
        deferred = max(0, len(candidates) - _MAX_PAIRS)
        return candidates[:_MAX_PAIRS], blocked_groups, deferred, failures, status

    @staticmethod
    def _warnings(pairs, blocked_pairs, blocked_groups, deferred, read_failures):
        if read_failures:
            return ("Inventaire ou aperçu Core incomplet : aucune adoption.",)
        warnings = []
        if pairs:
            warnings.append(
                "Chaque adoption est revérifiée par Core sous verrou ; "
                "aucun fichier n’est supprimé."
            )
        if blocked_pairs:
            warnings.append(f"{blocked_pairs} paire(s) legacy bloquée(s) par Core.")
        if blocked_groups:
            warnings.append(
                f"{blocked_groups} groupe(s) de l’inventaire restent bloqués "
                "et ne sont pas modifiés."
            )
        if deferred:
            warnings.append(
                f"{deferred} paire(s) sont reportées à une prochaine prévisualisation."
            )
        return tuple(warnings)

    def _unavailable_plan(self, identity_id, inventory_status="unavailable"):
        facts = {
            "identity_id": identity_id,
            "inventory_status": inventory_status,
            "pairs": (),
            "blocked_pairs": 0,
            "blocked_groups": 0,
            "deferred": 0,
            "read_failures": 1,
        }
        return MaintenancePlan(
            tool_id=self.info.id,
            summary="Adoption legacy indisponible : inventaire ou aperçu incomplet.",
            warnings=self._warnings((), 0, 0, 0, 1),
            facts=facts,
        )

    def plan(self, context):
        return self._plan(context, None)

    def plan_with_progress(self, context, control):
        return self._plan(context, control)

    def _plan(self, context, control):
        identity_id = getattr(context, "identity_id", None)
        if not self._valid_id(identity_id):
            return self._unavailable_plan(None)
        broker = self._broker()
        if control is not None:
            control.check_cancelled()
            control.report(message="Adoption legacy : chargement de l’inventaire")
        try:
            inventory = broker.canonical_placement_inventory(identity_id=identity_id)
            candidates, blocked_groups, deferred, failures, status = self._candidates(
                inventory
            )
        except Exception:
            if control is not None:
                control.check_cancelled()
            return self._unavailable_plan(identity_id)
        pairs = []
        blocked_pairs = 0
        total = len(candidates)
        for index, (candidate_id, keeper_id) in enumerate(candidates, start=1):
            if control is not None:
                control.check_cancelled()
                control.report(
                    current=index - 1,
                    total=total,
                    message=f"Adoption legacy : analyse {index}/{total}",
                )
            try:
                request = self._request(candidate_id, keeper_id, "preview")
                admission = self._preview_admission(broker.plan(request), request)
            except Exception:
                if control is not None:
                    control.check_cancelled()
                failures += 1
                break
            if admission == "admitted":
                pairs.append((candidate_id, keeper_id))
            elif admission == "blocked":
                blocked_pairs += 1
            else:
                failures += 1
                break
        if control is not None:
            control.check_cancelled()
        if failures:
            return self._unavailable_plan(identity_id, status)
        facts = {
            "identity_id": identity_id,
            "inventory_status": status,
            "pairs": tuple(pairs),
            "blocked_pairs": blocked_pairs,
            "blocked_groups": blocked_groups,
            "deferred": deferred,
            "read_failures": 0,
        }
        return MaintenancePlan(
            tool_id=self.info.id,
            summary=(
                f"{len(pairs)} adoption(s) legacy à confirmer ; "
                "aucun fichier ne sera supprimé."
            ),
            changes=tuple(
                f"Adopter le placement legacy n°{index} (aucun fichier supprimé)"
                for index in range(1, min(len(pairs), 100) + 1)
            ),
            warnings=self._warnings(
                pairs, blocked_pairs, blocked_groups, deferred, 0
            ),
            facts=facts,
        )

    def _invalid_result(self, control):
        control.check_cancelled()
        control.report(message="Adoption legacy impossible : plan invalide")
        control.check_cancelled()
        return MaintenanceResult(
            ok=False,
            changed=0,
            summary="Aucune adoption legacy : plan invalide.",
            warnings=("Plan invalide : aucune mutation.",),
            facts={
                "planned": 0,
                "completed": 0,
                "failures": 1,
                "invalid_plan": 1,
            },
        )

    def _valid_plan(self, plan):
        if (
            type(plan) is not MaintenancePlan
            or type(plan.tool_id) is not str
            or plan.tool_id != self.info.id
        ):
            return None
        facts = plan.facts
        if type(facts) is not dict or set(facts) != _FACT_NAMES:
            return None
        identity_id = facts["identity_id"]
        inventory_status = facts["inventory_status"]
        if (
            not self._valid_id(identity_id)
            or type(inventory_status) is not str
            or inventory_status not in ("reviewed", "partial")
            or type(facts["pairs"]) is not tuple
            or len(facts["pairs"]) > _MAX_PAIRS
        ):
            return None
        limits = {
            "blocked_pairs": _MAX_PAIRS,
            "blocked_groups": _MAX_GROUPS,
            "deferred": _MAX_GROUPS,
            "read_failures": _MAX_GROUPS,
        }
        for name, limit in limits.items():
            value = facts[name]
            if type(value) is not int or not 0 <= value <= limit:
                return None
        if (
            facts["read_failures"] != 0
            or len(facts["pairs"]) + facts["blocked_pairs"] > _MAX_PAIRS
        ):
            return None
        pairs = []
        candidates = set()
        keepers = set()
        for pair in facts["pairs"]:
            if type(pair) is not tuple or len(pair) != 2:
                return None
            candidate_id, keeper_id = pair
            if (
                not self._valid_id(candidate_id)
                or not self._valid_id(keeper_id)
                or candidate_id == keeper_id
                or candidate_id in candidates
                or keeper_id in keepers
                or candidate_id in keepers
                or keeper_id in candidates
            ):
                return None
            candidates.add(candidate_id)
            keepers.add(keeper_id)
            pairs.append((candidate_id, keeper_id))
        return identity_id, pairs, facts

    def run(self, plan, control):
        control.check_cancelled()
        validated = self._valid_plan(plan)
        if validated is None:
            return self._invalid_result(control)
        _identity_id, pairs, facts = validated
        broker = self._broker()
        blocked_pairs = facts["blocked_pairs"]
        blocked_groups = facts["blocked_groups"]
        deferred = facts["deferred"]
        warnings = list(self._warnings(pairs, blocked_pairs, blocked_groups, deferred, 0))
        completed = 0
        failures = 0
        total = len(pairs)
        if not total:
            control.report(message="Aucune adoption legacy à exécuter")
        for index, (candidate_id, keeper_id) in enumerate(pairs, start=1):
            control.check_cancelled()
            control.report(
                current=index - 1,
                total=total,
                message=f"Adoption legacy {index}/{total}",
            )
            try:
                request = self._request(candidate_id, keeper_id, "commit")
                prepared = broker.plan(request)
                if not self._commit_plan_valid(prepared, request):
                    raise ValueError("unverifiable_legacy_adoption_plan")
                outcome = broker.run(prepared, control)
                outcome_facts = getattr(outcome, "facts", None)
                if (
                    type(outcome) is not LibraryMutationResult
                    or getattr(outcome, "ok", None) is not True
                    or type(getattr(outcome, "changed", None)) is not int
                    or outcome.changed != 1
                    or type(outcome_facts) is not dict
                    or outcome_facts.get("action") != "commit"
                    or outcome_facts.get("status") != "migrated"
                    or outcome_facts.get("removed_file") is not False
                ):
                    raise ValueError("unverifiable_legacy_adoption_outcome")
                completed += 1
            except Exception:
                control.check_cancelled()
                failures += 1
                warnings.append(f"Adoption legacy n°{index} : échec du service")
        control.check_cancelled()
        incomplete = bool(failures or blocked_pairs or deferred)
        if total:
            control.report(
                current=total,
                total=total,
                message=(
                    "Adoptions legacy terminées"
                    if not incomplete
                    else (
                        f"Adoption legacy partielle : {failures} échec(s), "
                        f"{blocked_pairs} bloquée(s), {deferred} reportée(s)"
                    )
                ),
            )
        summary = (
            f"{completed} placement(s) legacy adopté(s) ; aucun fichier supprimé."
        )
        if incomplete:
            summary += (
                f" {failures} échec(s), {blocked_pairs} paire(s) bloquée(s), "
                f"{deferred} reportée(s)."
            )
        return MaintenanceResult(
            ok=not incomplete,
            changed=completed,
            summary=summary,
            warnings=tuple(warnings),
            facts={
                "planned": total,
                "completed": completed,
                "failures": failures,
                "blocked_pairs": blocked_pairs,
                "blocked_groups": blocked_groups,
                "deferred": deferred,
                "read_failures": 0,
            },
        )


LEGACY_ADOPTION = LegacyAdoptionTool()
