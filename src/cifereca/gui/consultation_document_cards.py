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
        row._public_row_content = ("document-card", key, tuple((id(member), id(item)) for member, item in members))
        result.append(row)
    return result


def reveal_document_occurrence(page, card, member, *, current):
    """Expose one explicitly chosen real row and select it through GTK.

    Never call a detail controller on a hidden occurrence. The existing
    native selection notifications remain the only entry to its actions.
    The overview card stays available; a subsequent choice or normal
    render replaces the transient occurrence.
    """
    store = getattr(page, "store", None)
    if store is None or not current():
        return False
    if not any(row is member for row, _ in card._document_card_members):
        return False
    previous = getattr(page, "_document_revealed_row", None)
    for index in range(store.get_n_items()):
        if previous is not None and store.get_item(index) is previous:
            store.remove(index)
            break
    page._document_revealed_row = None
    if not current():
        return False
    index = None
    for pos in range(store.get_n_items()):
        visible = store.get_item(pos)
        if visible is card:
            index = pos
        elif visible.key == member.key:
            return False
    if index is None or not current():
        return False
    store.insert(index + 1, member)
    page._document_revealed_row = member
    if not current() or store.get_item(index + 1) is not member:
        # Insertion can synchronously publish a new model or scope. Retire
        # only our own transient row; never select a replacement by key.
        if getattr(page, "_document_revealed_row", None) is member:
            for pos in range(store.get_n_items()):
                if store.get_item(pos) is member:
                    store.remove(pos)
                    break
            page._document_revealed_row = None
        return False
    page._document_card_selection_receipt = None
    page.selection.set_selected(index + 1)
    return page.selection.get_selected_item() is member


def occurrence_summary(item):
    """Describe only this owner's observed facts, never infer rights from a file."""
    from .local_book_detail_sections import possession_usage_label
    owner = item.get("identity_id")
    def text(value):
        return value if type(value) is str and 0 < len(value) <= 160 and value.isprintable() else "—"
    def owned_rows(key):
        rows = item.get(key)
        if type(rows) not in (tuple, list):
            return ()
        return tuple(row for row in rows if type(row) is dict
                     and type(owner) is str and row.get("identity_id") == owner)
    placements = owned_rows("placements")
    present = tuple(p for p in placements if p.get("state", "present") == "present")
    file_state = (f"{len(present)} fichier(s) présent(s)" if present else
                  "Fichier local observé" if item.get("local") is True
                  else "Aucun fichier local attesté")
    rights = tuple(possession_usage_label(p, text(p.get("provider_id")))
                   for p in owned_rows("possessions"))
    return (f"{text(owner)} · {text(item.get('provider_id'))} · {text(item.get('placement_id'))}",
            " · ".join((text(item.get("media_format")), file_state,
                         *rights, *(() if rights else ("Droit non attesté",)))))


def show_document_card(window, row, *, page, objects, Gtk):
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
    route = getattr(window, "_route_display_token", None)
    epochs = (getattr(service, "_account_context_epoch", None),
              getattr(service, "_source_context_epoch", None))
    panel.empty(row.title, "Choisissez une occurrence pour accéder à ses actions propres.")
    def current():
        return (not getattr(window, "_closed", False)
                and getattr(page, "_document_card_selection_receipt", None) is receipt
                and getattr(window, "service", None) is service
                and getattr(window, "_route_display_token", None) is route
                and epochs == (getattr(service, "_account_context_epoch", None),
                               getattr(service, "_source_context_epoch", None))
                and generation == tuple(getattr(window, name, None) for name in (
                    "_identity_context_generation", "_library_scope_generation", "_search_generation",
                    "_search_detail_request_generation"))
                and page.selection.get_selected_item() is row
                and all(objects().get(member.key) is item for member, item in members))
    if not current():
        return True
    add_group = getattr(panel, "add_group", None)
    if callable(add_group):
        add_group("Occurrences · états observés indépendants",
                  [occurrence_summary(item) for _, item in members])
    if not current():
        return True
    actions = []
    for member, item in members:
        label, summary = occurrence_summary(item)
        button = Gtk.Button(label=label)
        tooltip = getattr(button, "set_tooltip_text", None)
        if callable(tooltip):
            tooltip(summary)
        child = getattr(button, "get_child", lambda: None)()
        if callable(getattr(child, "set_wrap", None)):
            child.set_wrap(True)
        def activate(_button, member=member):
            reveal_document_occurrence(page, row, member, current=current)
        button.connect("clicked", activate)
        actions.append(button)
    panel.add_actions(actions)
    return True
