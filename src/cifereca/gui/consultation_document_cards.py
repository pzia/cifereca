"""Documentary cards are presentation only; occurrence selection is explicit."""
from .consultation_document_groups import documentary_cards


def collapse_document_rows(rows, objects, factory):
    from collections import Counter
    if any(not hasattr(row, "key") for row in rows):
        return rows
    counts = Counter(row.key for row in rows)
    eligible = [objects.get(row.key, {}) if counts[row.key] == 1
                and not getattr(row, "_library_ambiguous_key", False)
                else {} for row in rows]
    cards = documentary_cards(eligible)
    if all(len(card) == 1 for card in cards):
        return rows
    by_object = {id(item): row for row, item in zip(rows, eligible)}
    result = []
    for card in cards:
        first = by_object[id(card[0])]
        if len(card) == 1:
            result.append(first)
            continue
        members = tuple((by_object[id(item)], item) for item in card)
        key = "document-card:" + str(id(card[0]["_consultation_document_group_token"]))
        while key in objects:
            key += ":"
        row = factory(key, first.title, first.subtitle,
                      f"{len(card)} occurrences · choisir une provenance", "", None)
        row._document_card_members = members
        row._public_row_content = ("document-card", key, tuple(id(item) for item in card))
        result.append(row)
    return result


def show_document_card(window, row, *, page, objects, Gtk, select):
    members = getattr(row, "_document_card_members", None)
    if members is None:
        return False
    panel = page.detail
    receipt = object()
    page._document_card_selection_receipt = receipt
    generation = tuple(getattr(window, name, None) for name in (
        "_identity_context_generation", "_library_scope_generation", "_search_generation",
        "_search_detail_request_generation"))
    service = getattr(window, "service", None)
    panel.empty(row.title, "Choisissez une occurrence pour accéder à ses actions propres.")
    def current():
        return (not getattr(window, "_closed", False)
                and getattr(page, "_document_card_selection_receipt", None) is receipt
                and getattr(window, "service", None) is service
                and generation == tuple(getattr(window, name, None) for name in (
                    "_identity_context_generation", "_library_scope_generation", "_search_generation",
                    "_search_detail_request_generation"))
                and page.selection.get_selected_item() is row
                and all(objects().get(member.key) is item for member, item in members))
    if not current():
        return True
    actions = []
    for member, item in members:
        label = " · ".join(str(item.get(k) or "—") for k in
                           ("identity_id", "provider_id", "placement_id"))
        button = Gtk.Button(label=label)
        def activate(_button, member=member):
            if current():
                page._document_card_selection_receipt = None
                select(member)
        button.connect("clicked", activate)
        actions.append(button)
    panel.add_actions(actions)
    return True
