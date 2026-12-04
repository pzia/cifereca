"""Capture GTK values and bind validated, revision-safe asynchronous settings commits."""
from __future__ import annotations

from copy import deepcopy
from .settings_model import SettingsCommitController
from .settings_draft import build_settings_draft, SettingsValidationError
from .llm_settings import LLMSettingsError


def _refresh_saved_account_test_buttons(config, editors) -> None:
    """After Save, enable account tests only for unique persisted ON sources.

    This performs no auth/network I/O and does not trust the current GTK
    draft. The click handler performs a fresh scoped read again.
    """
    accounts = config.provider_accounts()
    if type(accounts) is not list:
        return
    for editor in editors:
        button = editor.get("explicit_probe_button")
        if button is None:
            continue
        matches = [
            row for row in accounts if type(row) is dict
            and row.get("provider") == editor.get("provider")
            and row.get("id") == editor.get("id")
        ]
        button.set_sensitive(
            not editor.get("deleted")
            and editor.get("invalid_saved_snapshot") is not True
            and len(matches) == 1
            and matches[0].get("enabled", True) is True
            and type(matches[0].get("identity_id")) is str
            and bool(matches[0]["identity_id"])
        )


def bind_settings_commit(self, *, page_lifetime, settings_state,
                         identity_editors, account_editors, descriptors, public_ids,
                         download_settings, application_ui, sync_settings,
                         settings_bars, ai_ui, ai_cfg, capture_ai_settings,
                         refresh_text, track_all_settings_widgets,
                         update_settings_actions, refresh_sync_navigation,
                         capture_consultation_groups=None):
    global_dir_row = download_settings.global_dir_row
    global_ebook_row = download_settings.global_ebook_row
    global_audio_row = download_settings.global_audio_row
    global_cmd_row = download_settings.global_cmd_row
    global_post_row = download_settings.global_post_row
    provider_download_editors = download_settings.provider_download_editors
    level_drop = application_ui.level_dropdown
    levels = application_ui.levels
    library_dir_row = sync_settings.library_dir_row
    save, reconnect = settings_bars.save, settings_bars.reconnect
    ai_status = ai_ui.status
    settings_committer = SettingsCommitController(
        self.service.save_configuration, self.runner.submit, self.runner.present_error,
    )

    def capture_settings_values():
        identities = []
        for editor in identity_editors:
            if editor.get("deleted"):
                continue
            row = {key: editor[key].get_text() for key in
                   ("id", "label", "directory", "adept_profile", "languages")}
            # Old headless/embedded identity editors predate this optional
            # field. Omission preserves the exact persisted binding in
            # build_settings_draft; live Settings always supplies this row.
            primary = editor.get("primary_paris_connection_id")
            if primary is not None:
                row["primary_paris_connection_id"] = primary.get_text()
            for source_key in (
                "adept_source_provider_id", "adept_source_connection_id",
            ):
                field = editor.get(source_key)
                if field is not None:
                    row[source_key] = field.get_text()
            age_field = editor.get("search_target_age")
            if age_field is not None:
                row["search_target_age"] = age_field.get_text()
            row["prefer_vo"] = editor["prefer_vo"].get_active()
            identities.append(row)
        accounts = []
        for editor in account_editors:
            if editor.get("deleted"):
                continue
            row = {key: editor[key] for key in ("id", "provider")}
            row.update({key: editor[key].get_text() for key in ("label", "identity")})
            row["enabled"] = editor["enabled"].get_active()
            row["invalid_saved_snapshot"] = editor.get("invalid_saved_snapshot") is True
            row["original_account"] = settings_committer.stage(editor.get("original_account", {}))
            row["original_credentials"] = settings_committer.stage(editor.get("original_credentials", {}))
            row["original_options"] = settings_committer.stage(editor.get("original_options") or {})
            row["fields"] = {key: widget.get_text() for key, widget in editor["fields"].items()}
            row["option_fields"] = {
                key: widget.get_text() for key, widget in editor.get("option_fields", {}).items()
            }
            row["scoped_option_fields"] = {
                key: {
                    borrower: {medium: widget.get_text()
                               for medium, widget in branch_fields.items()}
                    for borrower, branch_fields in borrowers.items()
                }
                for key, borrowers in editor.get("scoped_option_fields", {}).items()
            }
            accounts.append(row)
        values = {
            "identities": identities, "accounts": accounts,
            "provider_downloads": {
                pid: {key: widget.get_text() for key, widget in editor.items()}
                for pid, editor in provider_download_editors.items()
            },
            "levels": tuple(levels),
            "ai": capture_ai_settings() if settings_state.dirty("ai") else {},
        }
        if capture_consultation_groups is not None:
            groups = capture_consultation_groups()
            if groups is not None:
                values["consultation_groups"] = groups
        values["diagnostics_enabled"] = True
        values["audiobook_directory"] = global_audio_row.get_text()
        values["download_command"] = global_cmd_row.get_text()
        values["download_directory"] = global_dir_row.get_text()
        values["ebook_directory"] = global_ebook_row.get_text()
        values["post_download_command"] = global_post_row.get_text()
        values["diagnostics_level_index"] = level_drop.get_selected()
        values["library_directory"] = library_dir_row.get_text()
        return values

    def save_settings(_button=None, *, reconnect_after=False) -> bool:
        if not page_lifetime.alive or getattr(self, "_closed", False):
            return False
        if settings_committer.pending:
            return False
        if getattr(download_settings, "invalid_saved_snapshot", False) is True:
            # The editor intentionally rendered malformed historical values
            # blank rather than str()-coercing them into commands or paths.
            # Do not commit the blank widgets over the original configuration.
            self.show_error(
                "Réglages de téléchargement historiques invalides : "
                "corrigez le fichier de configuration, puis rechargez les paramètres."
            )
            return False
        try:
            draft = build_settings_draft(
                self.config, capture_settings_values(), descriptors=descriptors,
                public_ids=public_ids,
                current_dirs={i.identity_id: i.directory_name for i in self.service.identities},
                has_active_tasks=bool(getattr(self, "_active_tasks", {})),
                ai_dirty=settings_state.dirty("ai"),
            )
        except LLMSettingsError as exc:
            self.show_error(str(exc), "Configuration IA invalide")
            return False
        except SettingsValidationError as exc:
            if exc.title is None:
                self.show_error(str(exc))
            else:
                self.show_error(str(exc), exc.title)
            return False
        directory_change = draft.directory_change
        ai_restart_required = draft.ai_restart_required
        new_ai_settings = draft.data.get("llm", {})
        staged = settings_committer.stage(draft.data)
        previous_groups = deepcopy(self.config.get("consultation_groups", []))
        groups_changed = previous_groups != staged.get("consultation_groups", [])
        staged_settings_revisions = settings_state.snapshot()
        def ok(result):
            # A committed group change invalidates even if Settings was closed
            # while the save was in flight. No provider reconnect is requested.
            if groups_changed:
                from .library_page_controller import invalidate_library_consultation
                invalidate_library_consultation(self)
            if not page_lifetime.alive:
                return
            self.diagnostics.enabled = True
            self.diagnostics.level = staged["diagnostics"]["level"]
            from ..logging_utils import set_diagnostics_level
            set_diagnostics_level(self.diagnostics.level)
            message = "Configuration enregistrée"
            if ai_restart_required:
                # Cancel/reset must now restore the newly saved values.
                ai_cfg.clear()
                ai_cfg.update(new_ai_settings)
                message = "Configuration IA enregistrée — redémarrage nécessaire"
                ai_status.set_text(
                    "Enregistré · redémarrer Cifereca pour actualiser "
                    "le service IA partagé par les plugins"
                )

            if result.get("migrated"):
                message = f"Répertoire déplacé · {result['collisions']} collision(s) préservée(s) · bibliothèque actualisée"
                self.refresh_library(False); self.refresh_recent(); self._render_dashboard()
            if hasattr(self, "identity_dropdown"):
                self._populate_accounts()
                self._render_dashboard()
            reporter = getattr(self, "_activity_result", None)
            if callable(reporter):
                reporter(message)
            else:
                self.toast(message, 5)
            # Source refresh timers follow per-source broker policies. Saving
            # unrelated Settings must never touch the retired global Kobo timer
            # or use a historical global bit as a scheduling authority.
            refresh_text()
            # Create/enable an interactive account without remounting the
            # entire Settings page. Test admission revalidates the saved row.
            try:
                _refresh_saved_account_test_buttons(self.config, account_editors)
            except Exception:
                # A diagnostic control must not abort a completed Save.
                pass
            settings_state.commit(staged_settings_revisions)
            track_all_settings_widgets()
            update_settings_actions()
            refresh_sync_navigation()
            if reconnect_after:
                self.reconnect_sources()
        return settings_committer.submit(
            "Enregistrement et migration des répertoires…" if directory_change else "Enregistrement de la configuration…",
            staged, ok, control=_button or save,
        )

    def save_and_reconnect(_button=None) -> None:
        save_settings(_button or reconnect, reconnect_after=True)
    return save_settings, save_and_reconnect
