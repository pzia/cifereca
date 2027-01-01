"""Shared presentation of the Organizer's public, non-authorizing summary."""
from .library_organizer import OrganizerInventorySummary

ORGANIZER_VIEWS = (
    ("candidates", "Candidats à vérifier"),
    ("rename", "Renommage / classement à vérifier"),
    ("keeper", "Doublons à vérifier"),
    ("blocked", "Blocages SQL / limites"),
    ("all", "Tous les groupes"),
)


def organizer_integrity_relevant(summary):
    """An audit can inform local integrity, not attest placement recovery."""
    if (type(summary) is not OrganizerInventorySummary
            or summary.placement_count is None or summary.group_count is None):
        return False
    return (any(name in ("missing", "unavailable") and count > 0
                for name, count in summary.states)
            or any(reason in ("catalogue_scope_mismatch", "placement_or_artifact_unverified")
                   and groups > 0 for reason, groups, _ in summary.reasons))


def organizer_summary_lines(summary, reasons):
    if type(summary) is not OrganizerInventorySummary:
        return []
    if summary.placement_count is None or summary.group_count is None:
        return [("Inventaire au-delà de la limite de 5 000 placements. "
                 if summary.status == "over_budget" else "Inventaire SQL indisponible. ")
                + "Total et candidats inconnus ; aucune conclusion d’absence."]
    lines = [
        f"Bilan global SQL : {summary.placement_count} placements · {summary.group_count} groupes",
        f"À vérifier : {summary.rename_candidates} renommage/classement "
        f"(dont {summary.local_rename_candidates} occurrences locales) · "
        f"{summary.keeper_candidates} doublons · {summary.blocked_groups} bloqués",
        "Couverture SQL complète dans la limite prévue ; les blocages ne sont pas un inventaire tronqué.",
        "Potentiel SQL uniquement ; aucun avis global ni autorisation.",
    ]
    for reason, groups, placements in summary.reasons:
        lines.append(f"  {reasons.get(reason, reason)} : {groups} groupe(s) / {placements} placement(s)")
    if summary.copy_budget_groups:
        lines.append(f"  {summary.copy_budget_groups} groupe(s) au-delà de la limite de copies.")
    states = dict(summary.states)
    if any(states.get(key) for key in ("missing", "unavailable", "dedup_cleanup_pending")):
        lines.append(f"États SQL : {states.get('missing', 0)} manquants déclarés · "
                     f"{states.get('unavailable', 0)} indisponibles · "
                     f"{states.get('dedup_cleanup_pending', 0)} retraits en attente. "
                     "L’état SQL ne prouve pas l’absence physique.")
        if states.get("missing", 0) or states.get("unavailable", 0):
            lines.append("Un diagnostic ciblé des placements reste nécessaire ; "
                         "l’audit local ne prouve pas une récupération possible.")
        if states.get("dedup_cleanup_pending", 0):
            lines.append("Reprise bloquée depuis cette revue : un retrait en attente "
                         "ne prouve pas un tombstone canonique enregistré et vérifié.")
    if any(reason == "legacy_adoption_required" for reason, _, _ in summary.reasons):
        lines.append("Paire legacy/canonique : adoption puis déduplication canonique "
                     "requises ; cette revue n’autorise aucun retrait. Les historiques "
                     "sont conservés sans constituer un veto autonome (#8776).")
    if any(reason == "legacy_source_scope_unbound" for reason, _, _ in summary.reasons):
        lines.append("Provenance historique : diagnostic de portée exact requis ; "
                     "aucun parcours de résolution établi depuis cet inventaire. "
                     "L’adoption exige une paire historique/canonique vérifiée ; "
                     "le placement reste bloqué sans cette preuve et la capacité adaptée.")
    if any(reason in ("catalogue_scope_mismatch", "placement_or_artifact_unverified")
           for reason, _, _ in summary.reasons):
        lines.append("Incohérence ou preuve insuffisante : preuve locale d’intégrité "
                     "requise ; aucune réparation implicite.")
    lines.append(f"Filtre : {dict(ORGANIZER_VIEWS).get(summary.view, 'inconnu')} · {summary.view_count} groupe(s)")
    lines.append(f"Sur cette page : {summary.page_examined_groups} groupe(s) examinés, "
                 f"{summary.page_verified_groups} vérifiés physiquement · "
                 f"{summary.page_rename_advice} avis nom/classement · "
                 f"{summary.page_keeper_advice} avis de conservation.")
    lines.append("Vérification physique globale non effectuée : "
                 f"{summary.group_count-summary.page_examined_groups} groupe(s) hors examen physique de cette page.")
    if not summary.view_count:
        lines.append("Aucun groupe SQL dans ce filtre. Consulter le bilan des blocages ; "
                     "aucune opération admissible ici.")
    elif not summary.page_rename_advice and not summary.page_keeper_advice:
        lines.append("Aucun avis admissible sur cette page. "
                     "Si d’autres candidats restent, poursuivre uniquement leur revue.")
    return lines
