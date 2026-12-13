#!/usr/bin/env python3
"""#8721: real Core/Paris ListLoans/GTK TaskRunner with bounded loopback HTTP.

The refresh action is a physical XTEST click. Identity transitions use the
real GTK selector notification (not a synthetic controller callback). The
Paris package code is real; registration/authentication are fixture setup,
not a qualification of provider installation or login.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASE = "6b551fed305d59ea27309d7aa02068b40dbea59c"
CASES = ("current_error", "ab_error", "aba_error", "automatic_error",
         "current_success", "ab_success", "aba_success", "source_error")


def case_run(root, case, baseline):
    assert os.environ.get("GDK_BACKEND") == "x11" and os.environ.get("DISPLAY")
    for path in reversed((root / "src", root, root / "src/plugins/provider-paris",
                          root / "environnements/openai-chat-debian")):
        sys.path.insert(0, str(path))
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk
    import httpx
    from cifereca.config import Config
    from cifereca.core import CiferecaCore
    from cifereca.core.source_context import revoke_source_context
    from cifereca.gui.main_window import MainWindow
    from cifereca.models import Account
    from cifereca_paris import ParisProviderSession
    from x11_input import X11Input

    stage = "setup"
    release, entered = Event(), Event()
    requests, bad_requests = [], []
    lock = Lock()
    success = case.endswith("_success")
    log_rows = []

    class Capture(logging.Handler):
        def emit(self, record):
            log_rows.append(record.getMessage())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            path = urlsplit(self.path)
            params = parse_qs(path.query, keep_blank_values=True)
            owner = params.get("userUniqueIdentifier", [""])[0]
            branch = params.get("serviceCode", [""])[0]
            if (not path.path.endswith("/ListLoans") or owner not in ("reader-a", "reader-b")
                    or branch not in ("DILICOM", "SYRACUSE")):
                bad_requests.append("unexpected")
                self.send_error(400)
                return
            with lock:
                requests.append((owner, branch))
                ordinal = sum(who == owner for who, _ in requests)
            initial = owner == "reader-a" and ordinal <= 2
            if initial and ordinal == 1:
                entered.set()
                if not release.wait(12):
                    bad_requests.append("barrier_timeout")
            status = 200 if not initial or success else 503
            rows = ([{"Id": "synthetic-loan-a", "RecordId": "synthetic-edition-a",
                      "Title": "Synthetic loan A", "State": "active",
                      "WhenBack": "/Date(4102444800000)/"}]
                    if initial and success and branch == "SYRACUSE" else [])
            payload = json.dumps({"success": True, "d": {"Loans": rows}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            bad_requests.append("mutation")
            self.send_error(405)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    def validate(request):
        assert request.url.scheme == "http" and request.url.host == "127.0.0.1"
        assert request.url.port == server.server_port
        assert request.method == "GET" and request.url.path.endswith("/ListLoans")

    def client():
        return httpx.Client(trust_env=False, follow_redirects=False, timeout=16,
                            event_hooks={"request": [validate]})

    def wait(predicate, seconds=10):
        end = monotonic() + seconds
        context = GLib.MainContext.default()
        while monotonic() < end:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            sleep(.015)
        raise AssertionError("bounded GTK wait")

    def windows():
        model = Gtk.Window.get_toplevels()
        return [model.get_item(i) for i in range(model.get_n_items())]

    def dialogs():
        return [w for w in windows() if isinstance(w, Adw.MessageDialog) and w.get_visible()]

    def widgets(widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from widgets(child)
            child = child.get_next_sibling()

    capture = Capture()
    logger = logging.getLogger("cifereca")
    previous = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(capture)
    core = window = pointer = None
    try:
        cfg = Config(Path(os.environ["XDG_CONFIG_HOME"]) / "cifereca/config.json")
        cfg.set("library.directory", str(Path(os.environ["HOME"]) / "EBooks"))
        cfg.set("identities", [
            {"id": "default", "label": "Synthetic A", "directory_name": "a",
             "preferences": {"reading_languages": ["fr"]}},
            {"id": "alex", "label": "Synthetic B", "directory_name": "b",
             "preferences": {"reading_languages": ["fr"]}},
        ])
        cfg.set("providers.accounts", [])
        cfg.save()
        core = CiferecaCore.open(config_path=cfg.path, no_plugins=True,
                                activate_plugins=False, diagnostics_level="trace")
        service = core.library
        accounts = []
        for identity, letter in (("default", "a"), ("alex", "b")):
            account = Account(unique_id="reader-" + letter, identity_id=identity,
                              provider_id="paris", credential_id="card-" + letter,
                              display_name="Synthetic", provider_label="Paris")
            session = ParisProviderSession(credential_id=account.credential_id,
                label="Paris", credentials={}, options={"base_url": base_url},
                config=core.config, diagnostics=core.diagnostics)
            session.client.client.close()
            session.client._client_factory = client
            session.client.client = client()
            session.connected = True
            session._accounts = [account]
            service._sessions[service._session_key("paris", account.credential_id)] = session
            service.storage.provider_connection_put({
                "identity_id": identity, "provider_id": "paris",
                "credential_id": account.credential_id, "enabled": True,
                "label": "Synthetic", "metadata": {},
            })
            accounts.append(account)
        service.accounts = accounts
        service.select_identity("default")
        assert service.current_identity.identity_id == "default"
        Gtk.init()
        Adw.init()
        app = Adw.Application(application_id="org.cifereca.P8721",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        assert app.register(None)
        window = MainWindow(app, core.config, service, core.diagnostics)
        window.set_default_size(1326, 780)
        window.present()
        window.navigate("loans")
        pointer = X11Input()
        stage = "action"

        def refresh_buttons():
            return [w for w in widgets(window) if isinstance(w, Gtk.Button)
                    and w.get_mapped() and (w.get_tooltip_text() or "").startswith(
                        "Actualiser les inventaires des prêts pour l’identité active")]

        wait(lambda: bool(refresh_buttons()) and not window.runner._count)
        assert not requests
        assert not dialogs()
        button = refresh_buttons()[0]
        if case == "automatic_error":
            window.refresh_loans(True)
        else:
            assert button.get_sensitive()
            click = pointer.click_widget(button)
            assert click["source"] == "XTEST pointer/button events"
        wait(lambda: entered.is_set() and any(
            row[2] == "loans" for row in window._active_tasks.values()))
        task_id, = [i for i, row in window._active_tasks.items() if row[2] == "loans"]
        assert requests == [("reader-a", "DILICOM")]
        original_epoch = service._account_context_epoch
        stage = "transition"

        def select(identity):
            index = next(i for i, item in enumerate(service.identities)
                         if item.identity_id == identity)
            window.identity_dropdown.set_selected(index)
            wait(lambda: service.current_identity.identity_id == identity)

        if case.startswith(("ab_", "aba_")):
            select("alex")
            assert service._account_context_epoch != original_epoch
            assert not window.loan_objects and not service.last_loans
            if case.startswith("aba_"):
                select("default")
                assert service._account_context_epoch != original_epoch
                assert not window.loan_objects and not service.last_loans
        if case == "source_error":
            revoke_source_context(service)
        stage = "receipt"
        release.set()
        wait(lambda: task_id in window._finished_task_ids and not window.runner._count, 18)
        receipt = window.activity_feedback.get(task_id)
        assert receipt is not None and receipt.kind == "loans"
        assert receipt.state == ("success" if success else "error")
        trace = [line for line in log_rows if line.startswith(f"TRACE task outcome id={task_id} ")]
        assert len(trace) == 1 and ("status=success" if success else "status=failed") in trace[0]
        branches = [branch for owner, branch in requests if owner == "reader-a"][:2]
        assert branches in (["DILICOM"], ["DILICOM", "SYRACUSE"]) if case == "source_error" else branches == ["DILICOM", "SYRACUSE"]
        assert not bad_requests
        stage = "presentation"
        stale_error = case in ("ab_error", "aba_error")
        expected_dialog = case == "current_error" or (baseline and stale_error)
        observed = [row for row in core.diagnostics.snapshot()
                    if row["operation"] == "action unavailable dialog"
                    and row["detail"].get("task_ref") == task_id]
        assert len(observed) == int(expected_dialog)
        assert len(dialogs()) == int(expected_dialog)
        if expected_dialog:
            assert dialogs()[0].get_body() == "Traitement indisponible"
            dialogs()[0].response("ok")
        if not success:
            assert receipt.message == "Traitement indisponible"
            # Both supplier branch failures are in the canonical DIAG_JSON sink.
            events = [json.loads(line[len("DIAG_JSON "):]) for line in log_rows
                      if line.startswith("DIAG_JSON ")]
            assert {"loans " + branch for branch in branches} <= {
                row["operation"] for row in events if row["status"] == "error"
            }
        if case == "current_success":
            assert len(window.loan_objects) == 1
            assert len(service.last_loans) == 1
            assert window.loan_page.store.get_n_items() == 1
            assert service.last_loans[0].identity_id == "default"
        else:
            assert not window.loan_objects and not service.last_loans
            assert window.loan_page.store.get_n_items() == 0
        assert button.get_sensitive()
        print("P1_8721_CASE_PASS=" + case, flush=True)
        return 0
    except Exception:
        print("P1_8721_FAILURE_STAGE=" + stage, flush=True)
        return 1
    finally:
        release.set()
        if pointer is not None:
            pointer.close()
        if window is not None:
            window.close()
        if core is not None:
            core.close()
        logger.removeHandler(capture)
        logger.setLevel(previous)
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def qualify():
    """Compare exact historical parent and candidate in separate processes."""
    with tempfile.TemporaryDirectory(prefix="p8721-parent-") as directory:
        old_root = Path(directory) / "checkout"
        subprocess.run(["git", "worktree", "add", "--detach", str(old_root), BASE],
                       cwd=ROOT, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=60)
        try:
            actual = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                             cwd=old_root, text=True).strip()
            assert actual == BASE
            checks = {}
            for mode, root, cases in (
                ("base", old_root, ("current_error", "ab_error", "aba_error")),
                ("candidate", ROOT, CASES),
            ):
                for case in cases:
                    with tempfile.TemporaryDirectory(prefix="p8721-native-") as scratch:
                        env = os.environ.copy()
                        for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                                          ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                                          ("XDG_STATE_HOME", "state")):
                            target = Path(scratch) / name
                            target.mkdir()
                            env[key] = str(target)
                        env["PYTHONPATH"] = str(root / "src")
                        cmd = [sys.executable, str(Path(__file__).resolve()),
                               "--root", str(root), "--case", case]
                        if mode == "base":
                            cmd.append("--baseline")
                        result = subprocess.run(cmd, cwd=root, env=env, text=True,
                                                capture_output=True, timeout=70)
                        passed = ("P1_8721_CASE_PASS=" + case) in result.stdout.splitlines()
                        if result.returncode or not passed:
                            stage = next((line.split("=", 1)[1] for line in result.stdout.splitlines()
                                if line in {"P1_8721_FAILURE_STAGE=" + s for s in (
                                    "setup", "action", "transition", "receipt", "presentation")}), "process")
                            print(f"P1_8721_NATIVE_FAIL={mode}:{case}:{stage}", flush=True)
                            raise RuntimeError("native Paris receipt failed")
                        checks[mode + "_" + case] = True
            print("P1_8721_NATIVE_PASS=base3_candidate8", flush=True)
            return checks
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(old_root)],
                           cwd=ROOT, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    raise SystemExit(case_run(args.root.resolve(), args.case, args.baseline))
