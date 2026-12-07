"""On-demand GTK projection of authorized manual archive metadata."""
from __future__ import annotations

from diagnostics_explorer import local_timestamp_label


class ManualCaptureCatalog:
    # Only this plugin's own producer has a local display label.
    _PRODUCERS = {"ui.page.diagnostics": "Trace HTTP"}
    _STATES = {
        "completed": "Terminée",
        "recording": "En cours",
        "interrupted": "Interrompue",
    }

    def __init__(self, container, *, read, tasks, current, gtk, glib):
        self.read, self.tasks, self.current = read, tasks, current
        self.glib = glib
        self.handle = None
        self.refresh = gtk.Button(label="Actualiser le catalogue des archives",
                                  halign=gtk.Align.START)
        self.results = gtk.Label(xalign=0, wrap=True)
        container.append(self.refresh)
        container.append(self.results)
        self.refresh.connect("clicked", self._request)

    def invalidate(self):
        old, self.handle = self.handle, None
        if old is not None:
            old.cancel()
        self.refresh.set_sensitive(True)
        self.results.set_text("")

    def section_changed(self, stack, _param):
        # Leaving the tab revokes both the visible snapshot and pending read.
        # Returning to the same tab cannot revive a previous handle (ABA).
        if stack.get_visible_child_name() != "capture":
            self.invalidate()

    def _request(self, _button):
        if not self.current() or self.handle is not None:
            return
        self.refresh.set_sensitive(False)
        self.results.set_text("Lecture du catalogue…")
        def read_current(control):
            # The task may start after the tab or activation was revoked.
            # Do not inspect GTK from the worker; Core checks its own scope.
            if control is not None and control.cancelled():
                return ()
            return self.read()

        try:
            handle = self.tasks.submit(read_current,
                                       label="Catalogue des captures", kind="diagnostics")
        except Exception:
            self.refresh.set_sensitive(True)
            self.results.set_text("Catalogue indisponible")
            return
        self.handle = handle
        handle.add_done_callback(lambda done: self.glib.idle_add(self._finish, done))

    def _finish(self, handle):
        if handle is not self.handle:
            return False
        self.handle = None
        self.refresh.set_sensitive(True)
        if not self.current():
            self.results.set_text("")
            return False
        try:
            lines = [
                f"{self._PRODUCERS.get(row.producer_id, row.producer_id)} · {local_timestamp_label(row.saved_at)} · "
                f"{self._STATES[row.state]} · {self.glib.format_size(row.payload_bytes)}"
                for row in handle.result()
            ]
        except Exception:
            self.results.set_text("Catalogue indisponible")
            return False
        self.results.set_text("\n".join(lines) or "Aucune archive manuelle disponible")
        return False
