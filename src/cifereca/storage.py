from __future__ import annotations

import hashlib
import logging
import json
import os
import sqlite3
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core.device_usb_send_choice import PreparedVariant

from .paths import database_file

_TRACE_LOG = logging.getLogger("cifereca")


# Schema history is deliberately explicit from 0.7.10 onward.  Databases created
# before that release had no schema_version metadata; they are treated as v0 and
# migrated forward transactionally.
CURRENT_SCHEMA_VERSION = 17

# Match the bounded catalogue/variant dependency scan during relocation.
# Exhaustion is not evidence that an acquisition checkpoint is absent.
_MAX_RELOCATION_ACQUISITION_ROWS = 100_000

# Frozen 0.8.1 migration cohort, NEVER live provider business policy.
# v15's persistent generic cardinality table governs modern connections.
_LEGACY_V5_SINGLE_CONNECTION_PROVIDERS = ("kobo",)
# Frozen 0.8.3 alias cohort; v8 rewrites only old Paris primary-loan receipts.
# Never derive it from runtime provider settings, capabilities, or plugins.
_LEGACY_V8_PRIMARY_ACCOUNT_PROVIDERS = ("paris",)

BASE_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS cache (
  namespace TEXT NOT NULL,
  cache_key TEXT NOT NULL,
  payload TEXT NOT NULL,
  stored_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  PRIMARY KEY(namespace, cache_key)
);
CREATE TABLE IF NOT EXISTS metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backup_items (
  provider_id TEXT NOT NULL,
  credential_id TEXT NOT NULL,
  item_id TEXT NOT NULL,
  revision_id TEXT,
  title TEXT NOT NULL,
  author TEXT,
  format TEXT,
  local_path TEXT,
  status TEXT NOT NULL,
  size INTEGER,
  sha256 TEXT,
  updated_at INTEGER NOT NULL,
  error TEXT,
  PRIMARY KEY(provider_id, credential_id, item_id)
);
"""


class Storage:
    def __init__(self, path: Path | None = None):
        self.path = path or database_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connections_lock = threading.Lock()
        self._connections: set[sqlite3.Connection] = set()
        self._closed = False
        self._thread_local = threading.local()
        started = time.monotonic()
        _TRACE_LOG.info("TRACE storage init path=%s", self.path)
        with self._connect() as db:
            _TRACE_LOG.info("TRACE storage base-schema begin")
            db.executescript(BASE_SCHEMA)
            _TRACE_LOG.info("TRACE storage base-schema end dt=%.3fs", time.monotonic()-started)
            # Several processes can open the same existing v17 database at
            # once. Even an up-to-date schema runs idempotent sidecar DDL
            # and INSERTs below. Acquire the SQLite writer reservation before
            # reading migration state to avoid competing read-to-write
            # upgrades (which can fail BUSY despite busy_timeout).
            db.execute("BEGIN IMMEDIATE")
            self._migrate(db)
            _TRACE_LOG.info("TRACE storage migrate end schema=%s dt=%.3fs", self._read_schema_version(db), time.monotonic()-started)

    @staticmethod
    def _column_names(db: sqlite3.Connection, table: str) -> set[str]:
        return {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})").fetchall()}

    def metadata_get(self, key: str, default: str | None = None) -> str | None:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key=?", (str(key),)).fetchone()
        return str(row[0]) if row is not None else default

    def metadata_json_put_item(self, key: str, item: str, value: Any, *, only_if_missing: bool = False) -> None:
        """Atomic dictionary update, retaining observations from other workers."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT value FROM metadata WHERE key=?",(key,)).fetchone()
            try:values=json.loads(row[0]) if row else {}
            except (ValueError,TypeError):values={}
            if not isinstance(values,dict):values={}
            if only_if_missing and item in values:return
            values[item]=value
            db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(values)))

    @staticmethod
    def _loan_renewal_checkpoint_key_valid(key: object) -> bool:
        # Key is a digest, never a borrower, title, token or signed URL.
        return (
            type(key) is str and key.startswith("loan.renew.v1:")
            and len(key) == len("loan.renew.v1:") + 64
            and all(character in "0123456789abcdef"
                    for character in key[len("loan.renew.v1:"):])
        )

    def loan_renewal_state(self, key: str) -> dict[str, Any] | None:
        """Read a bounded durable at-most-once renewal receipt (never a right)."""
        if not self._loan_renewal_checkpoint_key_valid(key):
            return None
        raw = self.metadata_get(key)
        if type(raw) is not str or not 0 < len(raw) <= 4096:
            return None
        try:
            row = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if (type(row) is not dict or row.get("schema") != 1
                or row.get("operation") != "loan.renew"
                or type(row.get("status")) is not str
                or row.get("status") not in {
                    "request_sent", "submitted", "verification_unavailable",
                    "blocked",
                }
                or type(row.get("operation_id")) is not str
                or not row["operation_id"]):
            return None
        return row

    def loan_renewal_claim_once(
        self, key: str, operation_id: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Reserve a renewal *before* the POST, atomically across processes.

        An existing key is never automatically reopened, even if the first
        network operation timed out or its metadata became malformed.
        Another renewal needs a separately attested upstream cycle; a
        repeated click on the same loan cannot replay the mutation.
        """
        from datetime import datetime, timezone
        if (not self._loan_renewal_checkpoint_key_valid(key)
                or type(operation_id) is not str or not operation_id
                or len(operation_id) > 128):
            raise ValueError("loan_renewal_claim_invalid")
        row = {
            "schema": 1, "operation": "loan.renew",
            "status": "request_sent", "operation_id": operation_id,
            "request_accepted": False, "verification": "not_checked",
            "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO NOTHING",
                (key, json.dumps(row, sort_keys=True, separators=(",", ":"))),
            )
            if cursor.rowcount == 1:
                return True, row
            # Never retry over corrupt checkpoint bytes or a prior dispatch.
            return False, {"status": "verification_unavailable"}

    def loan_renewal_finish(
        self, key: str, operation_id: str, *,
        status: str, accepted: bool = False,
    ) -> dict[str, Any] | None:
        """CAS after the POST; stale workers cannot alter later operations."""
        if (not self._loan_renewal_checkpoint_key_valid(key)
                or type(operation_id) is not str
                or type(status) is not str
                or status not in {
                    "submitted", "verification_unavailable", "blocked",
                }
                or type(accepted) is not bool):
            raise ValueError("loan_renewal_transition_invalid")
        from datetime import datetime, timezone
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,),
            ).fetchone()
            if row is None or type(row[0]) is not str or len(row[0]) > 4096:
                return None
            try:
                previous = json.loads(row[0])
            except (TypeError, ValueError):
                return None
            if (type(previous) is not dict
                    or previous.get("schema") != 1
                    or previous.get("operation") != "loan.renew"
                    or previous.get("operation_id") != operation_id
                    or previous.get("status") != "request_sent"):
                return None
            previous["status"] = status
            previous["request_accepted"] = accepted
            previous["verification"] = "not_checked" if accepted else "unavailable"
            previous["checked_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds",
            )
            db.execute(
                "UPDATE metadata SET value=? WHERE key=?",
                (json.dumps(previous, sort_keys=True, separators=(",", ":")), key),
            )
            return previous

    @staticmethod
    def _loan_borrow_checkpoint_key_valid(key: object) -> bool:
        return (
            type(key) is str and key.startswith("loan.borrow.v1:")
            and len(key) == len("loan.borrow.v1:") + 64
            and all(char in "0123456789abcdef"
                    for char in key[len("loan.borrow.v1:"):])
        )

    def loan_borrow_state(self, key: str) -> dict[str, Any] | None:
        """Durable manual borrow attempt, NOT a loan entitlement or consent."""
        if not self._loan_borrow_checkpoint_key_valid(key):
            return None
        raw = self.metadata_get(key)
        if type(raw) is not str or not 0 < len(raw) <= 4096:
            return None
        try:
            row = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if (type(row) is not dict or row.get("schema") != 1
                or row.get("operation") != "loan.borrow"
                or row.get("status") not in {
                    "request_sent", "submitted", "confirmed",
                    "verification_unavailable", "blocked",
                }
                or type(row.get("operation_id")) is not str
                or not row["operation_id"]):
            return None
        return row

    def loan_borrow_claim_once(
        self, key: str, operation_id: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Claim before *any* remote POST, atomically across processes.

        This storage primitive does not validate UI consent or lender rights:
        the Core caller MUST enforce both independently. Never reopen a claim
        after an uncertain timeout, an HTML error, or a partial/empty inventory.
        """
        from datetime import datetime, timezone
        if (not self._loan_borrow_checkpoint_key_valid(key)
                or type(operation_id) is not str or not 0 < len(operation_id) <= 128
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in operation_id)):
            raise ValueError("loan_borrow_claim_invalid")
        row = {
            "schema": 1, "operation": "loan.borrow",
            "status": "request_sent", "operation_id": operation_id,
            "request_accepted": False, "verification": "not_checked",
            "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO NOTHING",
                (key, json.dumps(row, sort_keys=True, separators=(",", ":"))),
            )
            if cursor.rowcount == 1:
                return True, row
            # Existing or corrupt checkpoint -> no remote retry, even across
            # profiles, processes or a restart with fresh SSO cookies.
            return False, {"status": "verification_unavailable"}

    def loan_borrow_claim_next_cycle(
        self, key: str, previous_operation_id: str,
        previous_verified_loan_id: str, operation_id: str,
    ) -> tuple[bool, dict[str, Any]]:
        """Atomically reserve a *new* manual cycle after a confirmed prior loan.

        The caller must first independently verify the exact previous loan
        ended, using a current complete borrower/edition-scoped provider read
        and a fresh explicit user click. This primitive only checks the
        immutable previous checkpoint and performs the SQLite CAS. It does
        not inspect provider evidence or grant lending permission.

        Prior checkpoint bytes are retained under a deterministic private
        history key. In-progress / ambiguous / submitted / corrupt claims
        are never renewed. No blind DELETE of the one-shot v1 key occurs.
        """
        from datetime import datetime, timezone
        if (not self._loan_borrow_checkpoint_key_valid(key)
                or type(previous_operation_id) is not str
                or not previous_operation_id
                or type(previous_verified_loan_id) is not str
                or not previous_verified_loan_id
                or type(operation_id) is not str
                or not 0 < len(operation_id) <= 128
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in operation_id)
                or operation_id == previous_operation_id):
            return False, {"status": "verification_unavailable"}
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            found = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,),
            ).fetchone()
            if found is None or type(found[0]) is not str or not 0 < len(found[0]) <= 4096:
                return False, {"status": "verification_unavailable"}
            try:
                previous = json.loads(found[0])
            except (ValueError, TypeError):
                return False, {"status": "verification_unavailable"}
            if (type(previous) is not dict
                    or previous.get("schema") != 1
                    or previous.get("operation") != "loan.borrow"
                    or previous.get("status") != "confirmed"
                    or previous.get("request_accepted") is not True
                    or previous.get("verification") != "positive_active_loan"
                    or previous.get("operation_id") != previous_operation_id
                    or previous.get("verified_loan_id") != previous_verified_loan_id
                    or type(previous.get("verified_loan_id")) is not str
                    or not 0 < len(previous["verified_loan_id"]) <= 128
                    or any(not c.isascii() or not (c.isalnum() or c in "_-")
                           for c in previous["verified_loan_id"])):
                return False, {"status": "verification_unavailable"}
            generation = previous.get("cycle_generation", 1)
            if type(generation) is not int or not 1 <= generation < 10000:
                return False, {"status": "verification_unavailable"}
            history_prefix = (
                "loan.borrow.history.v1:"
                + key[len("loan.borrow.v1:"):] + ":"
            )
            # Generation 3+ must not reuse a spent operation_id from
            # generation 1, even if this process lost its in-memory set.
            # Every intervening archived checkpoint must still be intact;
            # missing/corrupt history is uncertainty, never a fresh right.
            seen_operations = {previous_operation_id}
            for older_generation in range(1, generation):
                archived = db.execute(
                    "SELECT value FROM metadata WHERE key=?",
                    (history_prefix + str(older_generation),),
                ).fetchone()
                if (archived is None or type(archived[0]) is not str
                        or not 0 < len(archived[0]) <= 4096):
                    return False, {"status": "verification_unavailable"}
                try:
                    older = json.loads(archived[0])
                except (TypeError, ValueError):
                    return False, {"status": "verification_unavailable"}
                if (type(older) is not dict
                        or older.get("schema") != 1
                        or older.get("operation") != "loan.borrow"
                        or older.get("status") != "confirmed"
                        or older.get("request_accepted") is not True
                        or older.get("verification") != "positive_active_loan"
                        or older.get("cycle_generation", 1) != older_generation
                        or type(older.get("operation_id")) is not str
                        or older["operation_id"] in seen_operations):
                    return False, {"status": "verification_unavailable"}
                seen_operations.add(older["operation_id"])
            if operation_id in seen_operations:
                return False, {"status": "verification_unavailable"}
            history_key = history_prefix + str(generation)
            history = db.execute(
                "SELECT value FROM metadata WHERE key=?", (history_key,),
            ).fetchone()
            if history is not None and history[0] != found[0]:
                return False, {"status": "verification_unavailable"}
            if history is None:
                saved = db.execute(
                    "INSERT INTO metadata(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO NOTHING",
                    (history_key, found[0]),
                )
                if saved.rowcount != 1:
                    return False, {"status": "verification_unavailable"}
            row = {
                "schema": 1, "operation": "loan.borrow",
                "status": "request_sent", "operation_id": operation_id,
                "request_accepted": False, "verification": "not_checked",
                "cycle_generation": generation + 1,
                "previous_operation_id": previous_operation_id,
                "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            update = db.execute(
                "UPDATE metadata SET value=? WHERE key=? AND value=?",
                (json.dumps(row, sort_keys=True, separators=(",", ":")), key, found[0]),
            )
            if update.rowcount != 1:
                return False, {"status": "verification_unavailable"}
            return True, row

    def loan_borrow_release_unsent(self, key: str, operation_id: str) -> bool:
        """CAS release ONLY when provider attests no borrow POST was attempted.

        A request_sent claim is reserved before the provider's read-only
        activity/detail/form prechecks. If they fail *before* the mutating
        transport call, the Core may free this claim to allow a new, separate
        human-confirmed attempt. Never use after an ambiguous network POST,
        4xx/5xx response, partial activity, or a generic provider exception.
        No corrupt row, completed claim or mismatched operation can be freed.
        """
        if (not self._loan_borrow_checkpoint_key_valid(key)
                or type(operation_id) is not str
                or not 0 < len(operation_id) <= 128):
            return False
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,),
            ).fetchone()
            if previous is None or type(previous[0]) is not str:
                return False
            if not 0 < len(previous[0]) <= 4096:
                return False
            try:
                row = json.loads(previous[0])
            except (TypeError, ValueError):
                return False
            if (type(row) is not dict
                    or row.get("schema") != 1
                    or row.get("operation") != "loan.borrow"
                    or row.get("status") != "request_sent"
                    or row.get("operation_id") != operation_id
                    or row.get("request_accepted") is not False
                    or row.get("verification") != "not_checked"):
                return False
            generation = row.get("cycle_generation", 1)
            if type(generation) is not int or not 1 <= generation <= 10000:
                return False
            if generation > 1:
                # A pre-POST abort of a renewed cycle must restore the
                # historically confirmed checkpoint, NOT remove the
                # replay fence and accidentally authorize a first attempt.
                history_key = (
                    "loan.borrow.history.v1:"
                    + key[len("loan.borrow.v1:"):] + ":" + str(generation - 1)
                )
                history = db.execute(
                    "SELECT value FROM metadata WHERE key=?", (history_key,),
                ).fetchone()
                if history is None or type(history[0]) is not str:
                    return False
                try:
                    old = json.loads(history[0])
                except (ValueError, TypeError):
                    return False
                if (type(old) is not dict or old.get("schema") != 1
                        or old.get("operation") != "loan.borrow"
                        or old.get("status") != "confirmed"
                        or old.get("request_accepted") is not True
                        or old.get("verification") != "positive_active_loan"
                        or old.get("operation_id") != row.get("previous_operation_id")
                        or old.get("cycle_generation", 1) != generation - 1):
                    return False
                restored = db.execute(
                    "UPDATE metadata SET value=? WHERE key=? AND value=?",
                    (history[0], key, previous[0]),
                )
                return restored.rowcount == 1
            removed = db.execute(
                "DELETE FROM metadata WHERE key=? AND value=?",
                (key, previous[0]),
            )
            return removed.rowcount == 1

    def loan_borrow_finish(
        self, key: str, operation_id: str, *, status: str,
        accepted: bool = False, verified_loan_id: str | None = None,
    ) -> dict[str, Any] | None:
        """CAS completion after POST/independent verification.

        A 'confirmed' status requires positive evidence of a distinct loan
        identifier supplied by the Core caller; it is never inferred here.
        """
        from datetime import datetime, timezone
        if (not self._loan_borrow_checkpoint_key_valid(key)
                or type(operation_id) is not str
                or type(status) is not str
                or status not in {
                    "submitted", "confirmed", "verification_unavailable", "blocked",
                }
                or type(accepted) is not bool
                or ((status == "confirmed") != (
                    accepted and type(verified_loan_id) is str
                    and 0 < len(verified_loan_id) <= 128
                    and all(c.isascii() and (c.isalnum() or c in "_-")
                            for c in verified_loan_id)
                ))
                or (status == "submitted" and not accepted)
                or (status == "blocked" and accepted)):
            raise ValueError("loan_borrow_transition_invalid")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT value FROM metadata WHERE key=?", (key,),
            ).fetchone()
            if existing is None or type(existing[0]) is not str or len(existing[0]) > 4096:
                return None
            try:
                row = json.loads(existing[0])
            except (TypeError, ValueError):
                return None
            if (type(row) is not dict or row.get("schema") != 1
                    or row.get("operation") != "loan.borrow"
                    or row.get("operation_id") != operation_id
                    or row.get("status") != "request_sent"):
                return None
            row["status"] = status
            row["request_accepted"] = accepted
            row["verification"] = (
                "positive_active_loan" if status == "confirmed"
                else "not_checked" if status == "submitted" else "unavailable"
            )
            if status == "confirmed":
                row["verified_loan_id"] = verified_loan_id
            row["checked_at"] = datetime.now(timezone.utc).isoformat(
                timespec="seconds",
            )
            db.execute(
                "UPDATE metadata SET value=? WHERE key=?",
                (json.dumps(row, sort_keys=True, separators=(",", ":")), key),
            )
            return row

    def loan_return_state(self, key: str) -> dict[str, Any] | None:
        """Read a bounded operation checkpoint; invalid bytes never authorize POST."""
        raw = self.metadata_get(key)
        if not isinstance(raw, str) or not raw or len(raw) > 4096:
            return None
        try:
            row = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return row if isinstance(row, dict) and row.get("schema") == 1 else None

    def loan_return_claim(self, key: str, operation_id: str, *, reopen: bool = False) -> tuple[bool, dict[str, Any]]:
        """Atomically reserve the POST even across app instances/processes.

        Reopen is allowed only after explicit verification found the same loan
        still active. A timed-out POST is NOT safe to replay automatically.
        """
        import json as _json
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            raw = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            try:
                previous = _json.loads(raw[0]) if raw else None
            except (TypeError, ValueError):
                previous = {"schema": 1, "status": "verification_unavailable"}
            if previous is not None and (
                not reopen or not isinstance(previous, dict)
                or previous.get("status") != "still_active"
            ):
                return False, previous if isinstance(previous, dict) else {}
            row = {
                "schema": 1, "status": "request_sent",
                "operation_id": operation_id, "requested_at": now,
                "request_accepted": False, "verification": "not_checked",
                "checked_at": None,
            }
            db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, _json.dumps(row, sort_keys=True, separators=(",", ":"))),
            )
            return True, row

    def loan_return_transition(self, key: str, operation_id: str, *,
                               status: str, verification: str,
                               accepted: bool | None = None,
                               error_type: str | None = None,
                               adobe_verified: bool | None = None) -> dict[str, Any] | None:
        """CAS update: an obsolete worker may not overwrite a newer attempt."""
        import json as _json
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            raw = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            if not raw:
                return None
            try:
                row = _json.loads(raw[0])
            except (TypeError, ValueError):
                return None
            if not isinstance(row, dict) or row.get("operation_id") != operation_id:
                return None
            row.update(status=status, verification=verification, checked_at=now)
            if accepted is not None:
                row["request_accepted"] = bool(accepted)
            if error_type is not None:
                row["error_type"] = error_type[:90]
            if adobe_verified is not None:
                row["adobe_verified"] = bool(adobe_verified)
            db.execute(
                "UPDATE metadata SET value=? WHERE key=?",
                (_json.dumps(row, sort_keys=True, separators=(",", ":")), key),
            )
            return row

    def metadata_set(self, key: str, value: Any) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(key), str(value)),
            )

    def metadata_compare_publish(self, key: str, expected: str | None, value: str) -> bool:
        """Publish only against the exact observed metadata snapshot."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
            if (str(row[0]) if row is not None else None) != expected:
                return False
            db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, value))
            return True

    def metadata_compare_restore(self, key: str, expected: str, previous: str | None) -> None:
        """Restore only the exact provisional value, atomically across processes."""
        with self._lock, self._connect() as db:
            if previous is None:
                db.execute("DELETE FROM metadata WHERE key=? AND value=?", (key, expected))
            else:
                db.execute("UPDATE metadata SET value=? WHERE key=? AND value=?",
                           (previous, key, expected))

    def metadata_set_with_revision(self, key: str, value: str, revision_key: str) -> None:
        """Atomically replace a source acquisition toggle and its CAS epoch.

        Every ON/OFF transition advances the epoch, including ON->OFF->ON.
        Publishing the two fields in one SQLite transaction avoids exposing
        a new generation with an old value to concurrent Core readers.
        """
        from secrets import token_hex

        if (type(key) is not str or type(revision_key) is not str
                or type(value) is not str or not key or not revision_key
                or key == revision_key or value not in ("0", "1")):
            raise ValueError("invalid_acquisition_policy_revision")
        generation = token_hex(16)
        with self._lock, self._connect() as db:
            for field, state in ((revision_key, generation), (key, value)):
                db.execute(
                    "INSERT INTO metadata(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (field, state),
                )

    @staticmethod
    def _read_schema_version(db: sqlite3.Connection) -> int:
        row = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        if row is None:
            return 0
        try:
            return max(0, int(row[0]))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _write_schema_version(db: sqlite3.Connection, version: int) -> None:
        db.execute(
            "INSERT INTO metadata(key,value) VALUES('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(int(version)),),
        )

    @classmethod
    def _migrate(cls, db: sqlite3.Connection) -> None:
        """Forward-only, transaction-safe local schema migrations.

        v1: historical Kobo ``job_id`` compatibility column.
        v2: provenance/lifecycle columns for the historical Kobo compatibility table.
        v3: generic entitlements, acquisition ledger, immutable artifacts,
            placements and local catalog. ``backup_items`` remains a compatibility
            projection for the 0.7 Kobo sync API.
        v4: first-class identities, provider connections/accounts, ADE profile
            bindings and device bindings; generic provenance gains identity_id.
        v5: strict Kobo/ADE cardinalities and cover_url projection.
        v6: stable human filesystem directory per identity, decoupled from identity_id.
        v7: opening synchronization runs and durable per-identity status summaries.
        v8: normalize the Paris primary account key and merge duplicate loan/ledger rows.
        v9: device target directories and desired/observed artifact placements.
        v10: persisted artifact variants and preferred variants.
        v11: structured action events for dashboard statistics.
        v12: performance indexes for catalogue/library projections.
        v13: explicit, pinned Paris borrower-to-ADEPT identity/profile grants.
        v14: empty, additive canonical SourceReference and OriginLink storage.
            Legacy entitlements/backup_items remain untouched; their migration
            needs exact source/branch proofs and independent guarded writers.
        v15: persistent, provider-neutral account cardinality policies and
            SQL triggers, atomically replacing historical supplier indexes.
        """
        version = cls._read_schema_version(db)
        _TRACE_LOG.info("TRACE storage migrate begin from=%s target=%s", version, CURRENT_SCHEMA_VERSION)
        if version > CURRENT_SCHEMA_VERSION:
            raise RuntimeError(
                f"Base cifereca trop récente (schéma {version}, support {CURRENT_SCHEMA_VERSION})"
            )

        if version < 1:
            cols = cls._column_names(db, "backup_items")
            if "job_id" not in cols:
                db.execute("ALTER TABLE backup_items ADD COLUMN job_id TEXT")
            cls._write_schema_version(db, 1)
            version = 1

        if version < 2:
            cols = cls._column_names(db, "backup_items")
            additions = {
                "account_id": "TEXT",
                "entitlement_type": "TEXT NOT NULL DEFAULT 'owned'",
                "loan_id": "TEXT",
                "expires_at": "TEXT",
                "acquisition_strategy": "TEXT",
                "executor": "TEXT",
                "adept_profile": "TEXT",
                "attempt_count": "INTEGER NOT NULL DEFAULT 0",
                "last_attempt_at": "INTEGER",
                "attention_code": "TEXT",
            }
            for name, ddl in additions.items():
                if name not in cols:
                    db.execute(f"ALTER TABLE backup_items ADD COLUMN {name} {ddl}")
            cls._write_schema_version(db, 2)
            version = 2

        if version < 3:
            # One transaction/savepoint creates the complete generic 0.8 model.
            # No filesystem access occurs during migration: historical 0.7
            # archive paths remain unverified and are never projected into B.
            db.execute("SAVEPOINT migration_v3")
            try:
                schema_sql = """
                    CREATE TABLE IF NOT EXISTS entitlements (
                      entitlement_id TEXT PRIMARY KEY,
                      provider_id TEXT NOT NULL,
                      credential_id TEXT NOT NULL,
                      account_id TEXT,
                      item_id TEXT NOT NULL,
                      revision_id TEXT,
                      entitlement_type TEXT NOT NULL,
                      state TEXT NOT NULL,
                      loan_id TEXT,
                      expires_at TEXT,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      discovered_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      identity_id TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_entitlements_source
                      ON entitlements(provider_id, credential_id, item_id);

                    CREATE TABLE IF NOT EXISTS artifacts (
                      artifact_id TEXT PRIMARY KEY,
                      sha256 TEXT NOT NULL UNIQUE,
                      size INTEGER NOT NULL,
                      media_format TEXT NOT NULL,
                      mime_type TEXT,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS placements (
                      placement_id TEXT PRIMARY KEY,
                      artifact_id TEXT,
                      path TEXT NOT NULL UNIQUE,
                      identity_id TEXT,
                      provider_id TEXT,
                      source_item_id TEXT,
                      state TEXT NOT NULL,
                      last_seen_at INTEGER,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_placements_artifact ON placements(artifact_id);
                    CREATE INDEX IF NOT EXISTS idx_placements_state ON placements(state);

                    CREATE TABLE IF NOT EXISTS acquisition_ledger (
                      acquisition_id TEXT PRIMARY KEY,
                      entitlement_id TEXT,
                      provider_id TEXT NOT NULL,
                      credential_id TEXT NOT NULL,
                      account_id TEXT,
                      item_id TEXT NOT NULL,
                      title TEXT,
                      status TEXT NOT NULL,
                      strategy TEXT,
                      executor TEXT,
                      candidate_id TEXT,
                      artifact_id TEXT,
                      attempt_count INTEGER NOT NULL DEFAULT 0,
                      last_attempt_at INTEGER,
                      error_code TEXT,
                      error_message TEXT,
                      attention_code TEXT,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      identity_id TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_acquisition_status ON acquisition_ledger(status);
                    CREATE INDEX IF NOT EXISTS idx_acquisition_source
                      ON acquisition_ledger(provider_id, credential_id, item_id);

                    CREATE TABLE IF NOT EXISTS catalog_entries (
                      catalog_entry_id TEXT PRIMARY KEY,
                      artifact_id TEXT,
                      placement_id TEXT,
                      title TEXT NOT NULL,
                      author TEXT,
                      media_format TEXT,
                      identity_id TEXT,
                      provider_id TEXT,
                      item_id TEXT,
                      local_state TEXT NOT NULL,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_catalog_local_state ON catalog_entries(local_state);
                    CREATE INDEX IF NOT EXISTS idx_catalog_artifact ON catalog_entries(artifact_id);
                    """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                # W5 / #5975: v2->v3 is a STRUCTURAL schema migration for
                # every historical provider. A v0.7 backup_items snapshot
                # is not an independently attested right or verified B,
                # regardless of supplier, status, SHA, path or attempt count.
                # Keep the original backup_items rows byte-for-byte for
                # offline recovery/rollback, but do not import them into
                # entitlements, acquisition_ledger, artifacts, placements
                # or catalogue on the basis of those declarations alone.
                cls._write_schema_version(db, 3)
                db.execute("RELEASE SAVEPOINT migration_v3")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v3")
                db.execute("RELEASE SAVEPOINT migration_v3")
                raise
            version = 3

        if version < 4:
            db.execute("SAVEPOINT migration_v4")
            try:
                # Provenance becomes identity-aware without moving any user file.
                for table in ("backup_items", "entitlements", "acquisition_ledger"):
                    cols = cls._column_names(db, table)
                    if "identity_id" not in cols:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN identity_id TEXT")

                schema_sql = """
                    CREATE TABLE IF NOT EXISTS identities (
                      identity_id TEXT PRIMARY KEY,
                      label TEXT NOT NULL,
                      prefer_original_language INTEGER NOT NULL DEFAULT 0,
                      reading_languages_json TEXT NOT NULL DEFAULT '[]',
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS provider_connections (
                      connection_id TEXT PRIMARY KEY,
                      identity_id TEXT NOT NULL,
                      provider_id TEXT NOT NULL,
                      credential_id TEXT NOT NULL,
                      label TEXT NOT NULL,
                      enabled INTEGER NOT NULL DEFAULT 1,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      UNIQUE(provider_id, credential_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_provider_connections_identity
                      ON provider_connections(identity_id, provider_id);
                    CREATE TABLE IF NOT EXISTS provider_accounts (
                      provider_account_id TEXT PRIMARY KEY,
                      connection_id TEXT NOT NULL,
                      identity_id TEXT NOT NULL,
                      provider_id TEXT NOT NULL,
                      credential_id TEXT NOT NULL,
                      account_id TEXT NOT NULL,
                      label TEXT NOT NULL,
                      is_primary INTEGER NOT NULL DEFAULT 0,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      UNIQUE(connection_id, account_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_provider_accounts_identity
                      ON provider_accounts(identity_id, provider_id);
                    CREATE TABLE IF NOT EXISTS adept_profile_bindings (
                      scope_type TEXT NOT NULL,
                      scope_id TEXT NOT NULL,
                      profile_id TEXT NOT NULL,
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      PRIMARY KEY(scope_type, scope_id)
                    );
                    CREATE TABLE IF NOT EXISTS device_bindings (
                      device_id TEXT PRIMARY KEY,
                      identity_id TEXT NOT NULL,
                      label TEXT,
                      enabled INTEGER NOT NULL DEFAULT 1,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_device_bindings_identity
                      ON device_bindings(identity_id);
                    CREATE INDEX IF NOT EXISTS idx_entitlements_identity
                      ON entitlements(identity_id, provider_id);
                    CREATE INDEX IF NOT EXISTS idx_acquisition_identity
                      ON acquisition_ledger(identity_id, provider_id);
                """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 4)
                db.execute("RELEASE SAVEPOINT migration_v4")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v4")
                db.execute("RELEASE SAVEPOINT migration_v4")
                raise

        if version < 5:
            db.execute("SAVEPOINT migration_v5")
            try:
                # 0.8.1 cardinality fix: one Kobo Vault connection/account and
                # one ADE identity/profile per Paris identity. Account-scoped ADE
                # bindings from the first 0.8.1 build are obsolete.
                if "cover_url" not in cls._column_names(db, "backup_items"):
                    db.execute("ALTER TABLE backup_items ADD COLUMN cover_url TEXT")
                db.execute("DELETE FROM adept_profile_bindings WHERE scope_type='account'")

                # Fixed historical source cohort controls ONLY the v4->v5
                # old-data split; no runtime plugin/descriptors influence it.
                for legacy_provider_id in _LEGACY_V5_SINGLE_CONNECTION_PROVIDERS:
                    # Early 0.8.1 builds attached every legacy Kobo connection to the
                    # first Paris identity.  Preserve every Vault connection by splitting
                    # extras into deterministic derived identities instead of aborting the
                    # application startup.  Provenance rows that carry credential_id move
                    # with the connection; local catalog/placements remain untouched.
                    duplicated_identities = db.execute(
                        "SELECT identity_id FROM provider_connections "
                        "WHERE provider_id=? GROUP BY identity_id HAVING COUNT(*)>1",
                        (legacy_provider_id,),
                    ).fetchall()
                    for (identity_id,) in duplicated_identities:
                        connections = db.execute(
                            "SELECT connection_id,credential_id,label,created_at FROM provider_connections "
                            "WHERE provider_id=? AND identity_id=? "
                            "ORDER BY created_at,connection_id",
                            (legacy_provider_id, identity_id),
                        ).fetchall()
                        for connection_id, credential_id, connection_label, _created_at in connections[1:]:
                            suffix = hashlib.sha256(str(credential_id).encode("utf-8", "surrogatepass")).hexdigest()[:8]
                            derived_id = f"{identity_id}-{legacy_provider_id}-{suffix}"
                            # Avoid collision with an unrelated pre-existing identity.
                            candidate = derived_id
                            serial = 2
                            while db.execute(
                                "SELECT 1 FROM identities WHERE identity_id=?", (candidate,)
                            ).fetchone():
                                candidate = f"{derived_id}-{serial}"
                                serial += 1
                            derived_id = candidate

                            source = db.execute(
                                "SELECT label,prefer_original_language,reading_languages_json,metadata_json,created_at,updated_at "
                                "FROM identities WHERE identity_id=?",
                                (identity_id,),
                            ).fetchone()
                            now = int(time.time())
                            if source:
                                base_label, prefer_vo, langs_json, metadata_json, created_at, updated_at = source
                            else:
                                base_label, prefer_vo, langs_json, metadata_json, created_at, updated_at = (
                                    str(identity_id), 0, '["fr"]', '{}', now, now
                                )
                            label = str(connection_label or f"{base_label} {legacy_provider_id.title()}").strip() or f"{base_label} {legacy_provider_id.title()}"
                            db.execute(
                                "INSERT INTO identities(identity_id,label,prefer_original_language,reading_languages_json,metadata_json,created_at,updated_at) "
                                "VALUES(?,?,?,?,?,?,?)",
                                (derived_id, label, prefer_vo, langs_json, metadata_json, created_at, updated_at),
                            )
                            db.execute(
                                "UPDATE provider_connections SET identity_id=? WHERE connection_id=?",
                                (derived_id, connection_id),
                            )
                            db.execute(
                                "UPDATE provider_accounts SET identity_id=? WHERE connection_id=?",
                                (derived_id, connection_id),
                            )
                            for table in ("backup_items", "entitlements", "acquisition_ledger"):
                                if "identity_id" in cls._column_names(db, table):
                                    db.execute(
                                        f"UPDATE {table} SET identity_id=? WHERE provider_id=? AND credential_id=? "
                                        "AND (identity_id=? OR identity_id IS NULL OR identity_id='')",
                                        (derived_id, legacy_provider_id, credential_id, identity_id),
                                    )

                    # A Vault connection may have projected more than one Kobo account in
                    # an earlier build.  Provider-account rows are a cache/projection, so
                    # retain the primary row (then oldest as a deterministic fallback).
                    duplicated_accounts = db.execute(
                        "SELECT identity_id FROM provider_accounts "
                        "WHERE provider_id=? GROUP BY identity_id HAVING COUNT(*)>1",
                        (legacy_provider_id,),
                    ).fetchall()
                    for (identity_id,) in duplicated_accounts:
                        rows = db.execute(
                            "SELECT provider_account_id FROM provider_accounts "
                            "WHERE provider_id=? AND identity_id=? "
                            "ORDER BY is_primary DESC,created_at,provider_account_id",
                            (legacy_provider_id, identity_id),
                        ).fetchall()
                        for (provider_account_id,) in rows[1:]:
                            db.execute(
                                "DELETE FROM provider_accounts WHERE provider_account_id=?",
                                (provider_account_id,),
                            )

                # A legacy global ADE profile could have been projected onto several
                # identities by an early 0.8.1 build.  Keep the oldest deterministic
                # binding and leave the other identities unbound; no ADE secret is
                # stored or guessed by Paris.
                duplicated_profiles = db.execute(
                    "SELECT profile_id FROM adept_profile_bindings "
                    "WHERE scope_type='identity' GROUP BY profile_id HAVING COUNT(*)>1"
                ).fetchall()
                for (profile_id,) in duplicated_profiles:
                    rows = db.execute(
                        "SELECT scope_id FROM adept_profile_bindings "
                        "WHERE scope_type='identity' AND profile_id=? "
                        "ORDER BY created_at,scope_id",
                        (profile_id,),
                    ).fetchall()
                    for (scope_id,) in rows[1:]:
                        db.execute(
                            "DELETE FROM adept_profile_bindings WHERE scope_type='identity' AND scope_id=?",
                            (scope_id,),
                        )

                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_kobo_connection_identity "
                    "ON provider_connections(identity_id) WHERE provider_id='kobo'"
                )
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_kobo_account_identity "
                    "ON provider_accounts(identity_id) WHERE provider_id='kobo'"
                )
                db.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_ade_profile_identity "
                    "ON adept_profile_bindings(profile_id) WHERE scope_type='identity'"
                )
                cls._write_schema_version(db, 5)
                db.execute("RELEASE SAVEPOINT migration_v5")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v5")
                db.execute("RELEASE SAVEPOINT migration_v5")
                raise

        if version < 6:
            db.execute("SAVEPOINT migration_v6")
            try:
                if "directory_name" not in cls._column_names(db, "identities"):
                    db.execute("ALTER TABLE identities ADD COLUMN directory_name TEXT")
                # Bootstrap only. LibraryService will project the configured
                # human directory name (derived from label for legacy config).
                db.execute("UPDATE identities SET directory_name=identity_id WHERE directory_name IS NULL OR TRIM(directory_name)='' ")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_identity_directory_name ON identities(directory_name)")
                cls._write_schema_version(db, 6)
                db.execute("RELEASE SAVEPOINT migration_v6")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v6")
                db.execute("RELEASE SAVEPOINT migration_v6")
                raise
            version = 6

        if version < 7:
            db.execute("SAVEPOINT migration_v7")
            try:
                schema_sql = """
                    CREATE TABLE IF NOT EXISTS sync_runs (
                      sync_run_id TEXT PRIMARY KEY,
                      identity_id TEXT,
                      scope TEXT NOT NULL,
                      status TEXT NOT NULL,
                      started_at INTEGER NOT NULL,
                      finished_at INTEGER,
                      new_acquisitions INTEGER NOT NULL DEFAULT 0,
                      attention_required INTEGER NOT NULL DEFAULT 0,
                      errors INTEGER NOT NULL DEFAULT 0,
                      detail_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_sync_runs_identity
                      ON sync_runs(identity_id, started_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_sync_runs_scope
                      ON sync_runs(scope, started_at DESC);
                    """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 7)
                db.execute("RELEASE SAVEPOINT migration_v7")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v7")
                db.execute("RELEASE SAVEPOINT migration_v7")
                raise
            version = 7

        if version < 8:
            db.execute("SAVEPOINT migration_v8")
            try:
                # Paris 0.8.3 made the logical primary-account key explicit as
                # ``primary``. Older rows used NULL/empty, which changed stable
                # entitlement/acquisition ids and could create duplicate ledger
                # rows for the very same loan. Normalize and merge them here.
                db.row_factory = sqlite3.Row
                for legacy_provider_id in _LEGACY_V8_PRIMARY_ACCOUNT_PROVIDERS:
                    entitlement_rows = db.execute(
                        "SELECT * FROM entitlements WHERE provider_id=? "
                        "AND (account_id IS NULL OR TRIM(account_id)='' OR account_id='primary') "
                        "ORDER BY updated_at DESC, discovered_at DESC",
                        (legacy_provider_id,),
                    ).fetchall()
                    groups = {}
                    for raw in entitlement_rows:
                        row = dict(raw)
                        row['account_id'] = 'primary'
                        key = (row.get('credential_id') or '', row.get('item_id') or '',
                               row.get('entitlement_type') or '', row.get('loan_id') or '',
                               row.get('identity_id') or '')
                        groups.setdefault(key, []).append(row)
                    for rows in groups.values():
                        base = rows[0]
                        canonical_id = cls._entitlement_id_for(base)
                        survivor = next((r for r in rows if r.get('entitlement_id') == canonical_id), rows[0])
                        survivor_id = survivor['entitlement_id']
                        if survivor_id != canonical_id:
                            existing = db.execute("SELECT 1 FROM entitlements WHERE entitlement_id=?", (canonical_id,)).fetchone()
                            if not existing:
                                db.execute("UPDATE entitlements SET entitlement_id=? WHERE entitlement_id=?", (canonical_id, survivor_id))
                                db.execute("UPDATE acquisition_ledger SET entitlement_id=? WHERE entitlement_id=?", (canonical_id, survivor_id))
                                survivor_id = canonical_id
                        db.execute("UPDATE entitlements SET account_id='primary' WHERE entitlement_id=?", (survivor_id,))
                        for dup in rows:
                            dup_id = dup['entitlement_id']
                            if dup_id == survivor_id or dup_id == canonical_id:
                                continue
                            db.execute("UPDATE acquisition_ledger SET entitlement_id=? WHERE entitlement_id=?", (survivor_id, dup_id))
                            db.execute("DELETE FROM entitlements WHERE entitlement_id=?", (dup_id,))

                    ledger_rows = db.execute(
                        "SELECT * FROM acquisition_ledger WHERE provider_id=? AND strategy='loan_auto' "
                        "AND (account_id IS NULL OR TRIM(account_id)='' OR account_id='primary') "
                        "ORDER BY updated_at DESC, created_at DESC",
                        (legacy_provider_id,),
                    ).fetchall()
                    groups = {}
                    for raw in ledger_rows:
                        row = dict(raw)
                        row['account_id'] = 'primary'
                        key = (row.get('credential_id') or '', row.get('item_id') or '',
                               row.get('entitlement_id') or '', row.get('identity_id') or '')
                        groups.setdefault(key, []).append(row)
                    status_rank = {'complete': 5, 'acquiring': 4, 'retryable_error': 3, 'attention_required': 2, 'pending': 1, 'discovered': 0}
                    for rows in groups.values():
                        # Prefer a completed row; otherwise the most recently updated one.
                        rows.sort(key=lambda r: (status_rank.get(str(r.get('status') or ''), -1), int(r.get('updated_at') or 0)), reverse=True)
                        survivor = rows[0]
                        canonical_id = cls._acquisition_id_for(survivor)
                        survivor_id = survivor['acquisition_id']
                        max_attempts = max(int(r.get('attempt_count') or 0) for r in rows)
                        if survivor_id != canonical_id:
                            existing = db.execute("SELECT 1 FROM acquisition_ledger WHERE acquisition_id=?", (canonical_id,)).fetchone()
                            if not existing:
                                db.execute("UPDATE acquisition_ledger SET acquisition_id=? WHERE acquisition_id=?", (canonical_id, survivor_id))
                                survivor_id = canonical_id
                        db.execute(
                            "UPDATE acquisition_ledger SET account_id='primary',attempt_count=? WHERE acquisition_id=?",
                            (max_attempts, survivor_id),
                        )
                        for dup in rows[1:]:
                            dup_id = dup['acquisition_id']
                            if dup_id == survivor_id or dup_id == canonical_id:
                                continue
                            db.execute("DELETE FROM acquisition_ledger WHERE acquisition_id=?", (dup_id,))

                cls._write_schema_version(db, 8)
                db.execute("RELEASE SAVEPOINT migration_v8")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v8")
                db.execute("RELEASE SAVEPOINT migration_v8")
                raise
            finally:
                db.row_factory = None
            version = 8

        if version < 9:
            db.execute("SAVEPOINT migration_v9")
            try:
                if "target_directory" not in cls._column_names(db, "device_bindings"):
                    db.execute("ALTER TABLE device_bindings ADD COLUMN target_directory TEXT NOT NULL DEFAULT 'Books/Paris'")
                schema_sql = """
                    CREATE TABLE IF NOT EXISTS device_placements (
                      device_placement_id TEXT PRIMARY KEY,
                      device_id TEXT NOT NULL,
                      artifact_id TEXT NOT NULL,
                      desired_state TEXT NOT NULL DEFAULT 'keep',
                      observed_state TEXT NOT NULL DEFAULT 'unknown',
                      target_relative_path TEXT,
                      last_observed_at INTEGER,
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      UNIQUE(device_id, artifact_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_device_placements_device
                      ON device_placements(device_id, desired_state, observed_state);
                    CREATE INDEX IF NOT EXISTS idx_device_placements_artifact
                      ON device_placements(artifact_id);
                """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 9)
                db.execute("RELEASE SAVEPOINT migration_v9")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v9")
                db.execute("RELEASE SAVEPOINT migration_v9")
                raise
            version = 9

        if version < 10:
            db.execute("SAVEPOINT migration_v10")
            try:
                schema_sql = """
                    CREATE TABLE IF NOT EXISTS artifact_variants (
                      variant_id TEXT PRIMARY KEY,
                      artifact_id TEXT NOT NULL,
                      source_artifact_id TEXT NOT NULL,
                      source_sha256 TEXT NOT NULL,
                      variant_kind TEXT NOT NULL,
                      transformer_plugin_id TEXT NOT NULL,
                      transformer_version TEXT NOT NULL DEFAULT '',
                      profile_plugin_id TEXT,
                      profile_version TEXT,
                      options_fingerprint TEXT NOT NULL DEFAULT '',
                      metadata_json TEXT NOT NULL DEFAULT '{}',
                      created_at INTEGER NOT NULL,
                      updated_at INTEGER NOT NULL,
                      UNIQUE(source_sha256, transformer_plugin_id, profile_plugin_id, options_fingerprint),
                      FOREIGN KEY(artifact_id) REFERENCES artifacts(artifact_id),
                      FOREIGN KEY(source_artifact_id) REFERENCES artifacts(artifact_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_artifact_variants_source ON artifact_variants(source_artifact_id);
                    CREATE INDEX IF NOT EXISTS idx_artifact_variants_artifact ON artifact_variants(artifact_id);
                """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 10)
                db.execute("RELEASE SAVEPOINT migration_v10")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v10")
                db.execute("RELEASE SAVEPOINT migration_v10")
                raise
            version = 10

        if version < 11:
            db.execute("SAVEPOINT migration_v11")
            try:
                schema_sql = """
                    CREATE TABLE IF NOT EXISTS action_events (
                      event_id TEXT PRIMARY KEY,
                      identity_id TEXT,
                      action_type TEXT NOT NULL,
                      outcome TEXT NOT NULL,
                      provider_id TEXT,
                      plugin_id TEXT,
                      facts_json TEXT NOT NULL DEFAULT '{}',
                      occurred_at INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_action_events_identity_time
                      ON action_events(identity_id, occurred_at);
                    CREATE INDEX IF NOT EXISTS idx_action_events_type_outcome
                      ON action_events(action_type, outcome, occurred_at);
                """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 11)
                db.execute("RELEASE SAVEPOINT migration_v11")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v11")
                db.execute("RELEASE SAVEPOINT migration_v11")
                raise
            version = 11

        if version < 12:
            db.execute("SAVEPOINT migration_v12")
            try:
                schema_sql = """
                    CREATE INDEX IF NOT EXISTS idx_catalog_identity_state
                      ON catalog_entries(identity_id, local_state);
                    CREATE INDEX IF NOT EXISTS idx_catalog_source
                      ON catalog_entries(identity_id, provider_id, item_id);
                    CREATE INDEX IF NOT EXISTS idx_catalog_placement
                      ON catalog_entries(placement_id);
                    CREATE INDEX IF NOT EXISTS idx_placements_identity_state
                      ON placements(identity_id, state);
                    CREATE INDEX IF NOT EXISTS idx_placements_source
                      ON placements(provider_id, source_item_id, state);
                """
                for statement in schema_sql.split(";"):
                    statement = statement.strip()
                    if statement:
                        db.execute(statement)
                cls._write_schema_version(db, 12)
                db.execute("RELEASE SAVEPOINT migration_v12")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v12")
                db.execute("RELEASE SAVEPOINT migration_v12")
                raise
            version = 12

        if version < 13:
            db.execute("SAVEPOINT migration_v13")
            try:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS paris_borrower_adept_bindings (
                        credential_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        connection_identity_id TEXT NOT NULL,
                        borrower_identity_id TEXT NOT NULL,
                        profile_id TEXT NOT NULL,
                        confirmed_by TEXT NOT NULL,
                        confirmed_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (credential_id, account_id)
                    )
                """)
                cls._write_schema_version(db, 13)
                db.execute("RELEASE SAVEPOINT migration_v13")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v13")
                db.execute("RELEASE SAVEPOINT migration_v13")
                raise
            version = 13

        if version < 14:
            # Foundations only: NO copying or mirroring from backup_items,
            # entitlements, path labels or ledger history. Old rows lack the
            # exact verified account/branch/origin needed to assert authority.
            # In particular, this migration performs zero file/network I/O.
            db.execute("SAVEPOINT migration_v14")
            try:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS source_references (
                        source_reference_id TEXT PRIMARY KEY,
                        identity_id TEXT NOT NULL,
                        provider_id TEXT NOT NULL,
                        credential_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        branch_id TEXT NOT NULL,
                        edition_id TEXT NOT NULL,
                        right_id TEXT NOT NULL,
                        reference_kind TEXT NOT NULL CHECK (
                            reference_kind IN ('purchase','loan','notice','internal')
                        ),
                        state TEXT NOT NULL DEFAULT 'unknown' CHECK (
                            state IN ('active','inactive','unknown')
                        ),
                        synchronizable INTEGER NOT NULL DEFAULT 0 CHECK (
                            synchronizable IN (0,1)
                        ),
                        evidence_kind TEXT NOT NULL DEFAULT 'unverified',
                        evidence_ref TEXT NOT NULL DEFAULT '',
                        metadata_json TEXT NOT NULL DEFAULT '{}',
                        observed_at TEXT,
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        UNIQUE(identity_id,provider_id,credential_id,account_id,
                               branch_id,edition_id,right_id,reference_kind)
                    )
                """)
                db.execute("""
                    CREATE INDEX IF NOT EXISTS idx_source_references_scope
                    ON source_references(identity_id,provider_id,credential_id,
                                         account_id,branch_id,reference_kind)
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS origin_links (
                        origin_link_id TEXT PRIMARY KEY,
                        origin_kind TEXT NOT NULL CHECK (
                            origin_kind IN ('provider','manual','transfer',
                                            'cifereca','adept','derived')
                        ),
                        identity_id TEXT NOT NULL,
                        artifact_id TEXT NOT NULL,
                        source_reference_id TEXT,
                        evidence_ref TEXT NOT NULL DEFAULT '',
                        parent_artifact_id TEXT,
                        from_identity_id TEXT,
                        metadata_json TEXT NOT NULL DEFAULT '{}',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        CHECK (
                            origin_kind != 'provider'
                            OR (source_reference_id IS NOT NULL
                                AND evidence_ref <> '')
                        ),
                        CHECK (
                            origin_kind != 'cifereca'
                            OR source_reference_id IS NOT NULL
                        ),
                        CHECK (
                            origin_kind != 'transfer'
                            OR (from_identity_id IS NOT NULL
                                AND from_identity_id <> identity_id)
                        ),
                        CHECK (
                            origin_kind != 'derived'
                            OR (parent_artifact_id IS NOT NULL
                                AND parent_artifact_id <> artifact_id)
                        ),
                        CHECK (
                            origin_kind = 'derived'
                            OR parent_artifact_id IS NULL
                        ),
                        FOREIGN KEY(artifact_id) REFERENCES artifacts(artifact_id),
                        FOREIGN KEY(source_reference_id)
                            REFERENCES source_references(source_reference_id),
                        FOREIGN KEY(parent_artifact_id)
                            REFERENCES artifacts(artifact_id)
                    )
                """)
                db.execute("""
                    CREATE INDEX IF NOT EXISTS idx_origin_links_artifact
                    ON origin_links(artifact_id,identity_id,origin_kind)
                """)
                db.execute("""
                    CREATE INDEX IF NOT EXISTS idx_origin_links_source
                    ON origin_links(source_reference_id,origin_kind)
                """)
                # The same SHA can belong to another identity's independent
                # purchase, but a 'provider' origin may not borrow that right.
                # Enforce even for direct SQL writers; a future broker MUST
                # still revalidate file bytes and exact account/session.
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_provider_origin_scope_insert
                    BEFORE INSERT ON origin_links
                    WHEN NEW.origin_kind='provider' AND NOT EXISTS (
                        SELECT 1 FROM source_references AS s
                        WHERE s.source_reference_id=NEW.source_reference_id
                        AND s.identity_id=NEW.identity_id
                        AND s.reference_kind IN ('purchase','loan')
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'provider_origin_scope_mismatch');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_internal_origin_scope_insert
                    BEFORE INSERT ON origin_links
                    WHEN NEW.origin_kind='cifereca' AND NOT EXISTS (
                        SELECT 1 FROM source_references AS s
                        WHERE s.source_reference_id=NEW.source_reference_id
                        AND s.identity_id=NEW.identity_id
                        AND s.reference_kind='internal'
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'internal_origin_scope_mismatch');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_artifact_linked_sha_update
                    BEFORE UPDATE OF sha256 ON artifacts
                    WHEN NEW.sha256<>OLD.sha256 AND EXISTS (
                        SELECT 1 FROM origin_links AS o
                        WHERE o.artifact_id=OLD.artifact_id
                           OR o.parent_artifact_id=OLD.artifact_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'origin_artifact_sha_immutable');
                    END
                """)
                # SQLite connections do not all enable PRAGMA foreign_keys;
                # protect the physical Artifact and both source references
                # directly so an old maintenance writer cannot erase an
                # OriginLink's historical coordinates by deleting a parent.
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_origin_artifact_insert
                    BEFORE INSERT ON origin_links
                    WHEN NOT EXISTS (
                        SELECT 1 FROM artifacts
                        WHERE artifact_id=NEW.artifact_id
                    ) OR (NEW.parent_artifact_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM artifacts
                        WHERE artifact_id=NEW.parent_artifact_id
                    ))
                    BEGIN
                        SELECT RAISE(ABORT,'origin_artifact_missing');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_origin_artifact_parent_delete
                    BEFORE DELETE ON artifacts
                    WHEN EXISTS (
                        SELECT 1 FROM origin_links
                        WHERE artifact_id=OLD.artifact_id
                           OR parent_artifact_id=OLD.artifact_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'origin_artifact_still_referenced');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_origin_source_delete
                    BEFORE DELETE ON source_references
                    WHEN EXISTS (
                        SELECT 1 FROM origin_links
                        WHERE source_reference_id=OLD.source_reference_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'origin_source_still_referenced');
                    END
                """)
                # Origin records are persistent provenance, not mutable
                # snapshots. Changing a linked SourceReference's account,
                # provider, branch, edition or right would silently grant a
                # different owner the same historical SHA. Only mutable
                # observation state/timestamps may evolve; exact coordinates
                # and the OriginLink's evidence are append-only.
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_linked_source_coords_immutable
                    BEFORE UPDATE OF source_reference_id,identity_id,provider_id,
                        credential_id,account_id,branch_id,edition_id,
                        right_id,reference_kind ON source_references
                    WHEN EXISTS (
                        SELECT 1 FROM origin_links AS o
                        WHERE o.source_reference_id=OLD.source_reference_id
                    ) AND (
                        NEW.source_reference_id IS NOT OLD.source_reference_id
                        OR NEW.identity_id IS NOT OLD.identity_id
                        OR NEW.provider_id IS NOT OLD.provider_id
                        OR NEW.credential_id IS NOT OLD.credential_id
                        OR NEW.account_id IS NOT OLD.account_id
                        OR NEW.branch_id IS NOT OLD.branch_id
                        OR NEW.edition_id IS NOT OLD.edition_id
                        OR NEW.right_id IS NOT OLD.right_id
                        OR NEW.reference_kind IS NOT OLD.reference_kind
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'origin_source_coords_immutable');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_origin_coords_immutable
                    BEFORE UPDATE OF origin_link_id,origin_kind,identity_id,
                        artifact_id,source_reference_id,evidence_ref,
                        parent_artifact_id,from_identity_id ON origin_links
                    WHEN (
                        NEW.origin_link_id IS NOT OLD.origin_link_id
                        OR NEW.origin_kind IS NOT OLD.origin_kind
                        OR NEW.identity_id IS NOT OLD.identity_id
                        OR NEW.artifact_id IS NOT OLD.artifact_id
                        OR NEW.source_reference_id IS NOT OLD.source_reference_id
                        OR NEW.evidence_ref IS NOT OLD.evidence_ref
                        OR NEW.parent_artifact_id IS NOT OLD.parent_artifact_id
                        OR NEW.from_identity_id IS NOT OLD.from_identity_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT,'origin_link_coords_immutable');
                    END
                """)
                cls._write_schema_version(db, 14)
                db.execute("RELEASE SAVEPOINT migration_v14")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v14")
                db.execute("RELEASE SAVEPOINT migration_v14")
                raise
            version = 14

        if version < 15:
            db.execute("SAVEPOINT migration_v15")
            try:
                # Historic provider-specific indexes are replaced only after
                # the equivalent generic, persistent SQL guards are installed.
                # Their old per-provider scope is seeded as migration data;
                # neither the writer nor Core dispatches by this provider ID.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS provider_cardinality_policies (
                        provider_id TEXT PRIMARY KEY,
                        connection_limit INTEGER
                            CHECK(connection_limit IS NULL OR connection_limit >= 1),
                        account_limit INTEGER
                            CHECK(account_limit IS NULL OR account_limit >= 1)
                    )
                """)
                db.execute(
                    "INSERT OR IGNORE INTO provider_cardinality_policies "
                    "(provider_id,connection_limit,account_limit) VALUES('kobo',1,1)"
                )
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_provider_connection_limit_insert
                    BEFORE INSERT ON provider_connections
                    WHEN EXISTS (
                        SELECT 1 FROM provider_cardinality_policies AS policy
                        WHERE policy.provider_id=NEW.provider_id
                        AND policy.connection_limit IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1 FROM provider_connections
                            WHERE provider_id=NEW.provider_id
                              AND credential_id=NEW.credential_id
                        )
                        AND (
                            SELECT COUNT(*) FROM provider_connections
                            WHERE provider_id=NEW.provider_id
                              AND identity_id=NEW.identity_id
                        ) >= policy.connection_limit
                    )
                    BEGIN SELECT RAISE(ABORT,'provider_connection_limit_exceeded'); END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_provider_connection_limit_update
                    BEFORE UPDATE OF identity_id,provider_id,credential_id
                    ON provider_connections
                    WHEN EXISTS (
                        SELECT 1 FROM provider_cardinality_policies AS policy
                        WHERE policy.provider_id=NEW.provider_id
                        AND policy.connection_limit IS NOT NULL
                        AND (
                            SELECT COUNT(*) FROM provider_connections
                            WHERE provider_id=NEW.provider_id
                              AND identity_id=NEW.identity_id
                              AND connection_id<>OLD.connection_id
                        ) >= policy.connection_limit
                    )
                    BEGIN SELECT RAISE(ABORT,'provider_connection_limit_exceeded'); END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_provider_account_limit_insert
                    BEFORE INSERT ON provider_accounts
                    WHEN EXISTS (
                        SELECT 1 FROM provider_cardinality_policies AS policy
                        WHERE policy.provider_id=NEW.provider_id
                        AND policy.account_limit IS NOT NULL
                        AND NOT EXISTS (
                            SELECT 1 FROM provider_accounts
                            WHERE connection_id=NEW.connection_id
                              AND account_id=NEW.account_id
                        )
                        AND (
                            SELECT COUNT(*) FROM provider_accounts
                            WHERE provider_id=NEW.provider_id
                              AND identity_id=NEW.identity_id
                        ) >= policy.account_limit
                    )
                    BEGIN SELECT RAISE(ABORT,'provider_upstream_account_limit_exceeded'); END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_provider_account_limit_update
                    BEFORE UPDATE OF identity_id,provider_id,credential_id,account_id,
                                     connection_id
                    ON provider_accounts
                    WHEN EXISTS (
                        SELECT 1 FROM provider_cardinality_policies AS policy
                        WHERE policy.provider_id=NEW.provider_id
                        AND policy.account_limit IS NOT NULL
                        AND (
                            SELECT COUNT(*) FROM provider_accounts
                            WHERE provider_id=NEW.provider_id
                              AND identity_id=NEW.identity_id
                              AND provider_account_id<>OLD.provider_account_id
                        ) >= policy.account_limit
                    )
                    BEGIN SELECT RAISE(ABORT,'provider_upstream_account_limit_exceeded'); END
                """)
                # All writes are serialized on this migration transaction:
                # there is no instant when neither the index nor trigger acts.
                db.execute("DROP INDEX IF EXISTS uq_kobo_connection_identity")
                db.execute("DROP INDEX IF EXISTS uq_kobo_account_identity")
                cls._write_schema_version(db, 15)
                db.execute("RELEASE SAVEPOINT migration_v15")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v15")
                db.execute("RELEASE SAVEPOINT migration_v15")
                raise
            version = 15

        if version < 16:
            db.execute("SAVEPOINT migration_v16")
            try:
                # Explicit ADEPT borrower grants are scoped to the complete
                # provider connection. Never infer grants from the legacy
                # Paris-only table, loan ledger, entitlement or UI selection.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS adept_borrower_grants (
                        provider_id TEXT NOT NULL,
                        credential_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        connection_identity_id TEXT NOT NULL,
                        borrower_identity_id TEXT NOT NULL,
                        profile_id TEXT NOT NULL,
                        confirmed_by TEXT NOT NULL CHECK (confirmed_by='explicit'),
                        confirmed_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY(provider_id,credential_id,account_id)
                    )
                """)
                # Revocation is monotonic: a profile rotated away and back
                # must not resurrect a previously explicit grant.
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_profile_update
                    AFTER UPDATE OF profile_id ON adept_profile_bindings
                    WHEN OLD.scope_type='identity'
                      AND OLD.profile_id IS NOT NEW.profile_id
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE borrower_identity_id=OLD.scope_id;
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_profile_delete
                    AFTER DELETE ON adept_profile_bindings
                    WHEN OLD.scope_type='identity'
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE borrower_identity_id=OLD.scope_id;
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_connection_update
                    AFTER UPDATE OF identity_id,provider_id,credential_id,enabled
                    ON provider_connections
                    WHEN OLD.identity_id IS NOT NEW.identity_id
                      OR OLD.provider_id IS NOT NEW.provider_id
                      OR OLD.credential_id IS NOT NEW.credential_id
                      OR (OLD.enabled=1 AND NEW.enabled<>1)
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE provider_id=OLD.provider_id
                          AND credential_id=OLD.credential_id;
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_connection_delete
                    AFTER DELETE ON provider_connections
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE provider_id=OLD.provider_id
                          AND credential_id=OLD.credential_id;
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_account_update
                    AFTER UPDATE OF connection_id,identity_id,provider_id,
                                    credential_id,account_id ON provider_accounts
                    WHEN OLD.connection_id IS NOT NEW.connection_id
                      OR OLD.identity_id IS NOT NEW.identity_id
                      OR OLD.provider_id IS NOT NEW.provider_id
                      OR OLD.credential_id IS NOT NEW.credential_id
                      OR OLD.account_id IS NOT NEW.account_id
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE provider_id=OLD.provider_id
                          AND credential_id=OLD.credential_id
                          AND account_id=OLD.account_id;
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_adept_grant_account_delete
                    AFTER DELETE ON provider_accounts
                    BEGIN
                        DELETE FROM adept_borrower_grants
                        WHERE provider_id=OLD.provider_id
                          AND credential_id=OLD.credential_id
                          AND account_id=OLD.account_id;
                    END
                """)
                cls._write_schema_version(db, 16)
                db.execute("RELEASE SAVEPOINT migration_v16")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v16")
                db.execute("RELEASE SAVEPOINT migration_v16")
                raise
            version = 16

        if version < 17:
            db.execute("SAVEPOINT migration_v17")
            try:
                # A retired Paris grant must never reappear after its
                # explicit v16 reconfirmation, including after v16 deletion,
                # profile rotation, a restart, or a direct legacy writer.
                # Existing unconfirmed/unmigrated Paris rows are untouched.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS paris_adept_grant_retirements (
                        credential_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        retired_at INTEGER NOT NULL,
                        PRIMARY KEY(credential_id, account_id)
                    )
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_paris_adept_retired_insert
                    BEFORE INSERT ON paris_borrower_adept_bindings
                    WHEN EXISTS (
                        SELECT 1 FROM paris_adept_grant_retirements
                        WHERE credential_id=NEW.credential_id
                          AND account_id=NEW.account_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'adept_legacy_grant_retired');
                    END
                """)
                db.execute("""
                    CREATE TRIGGER IF NOT EXISTS trg_paris_adept_retired_update
                    BEFORE UPDATE ON paris_borrower_adept_bindings
                    WHEN EXISTS (
                        SELECT 1 FROM paris_adept_grant_retirements
                        WHERE credential_id=OLD.credential_id
                          AND account_id=OLD.account_id
                    ) OR EXISTS (
                        SELECT 1 FROM paris_adept_grant_retirements
                        WHERE credential_id=NEW.credential_id
                          AND account_id=NEW.account_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'adept_legacy_grant_retired');
                    END
                """)
                cls._write_schema_version(db, 17)
                db.execute("RELEASE SAVEPOINT migration_v17")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT migration_v17")
                db.execute("RELEASE SAVEPOINT migration_v17")
                raise
            version = 17

        # Forward-compatible strengthening of v17: add this idempotent
        # trigger even to already upgraded databases. The tombstone is an
        # invariant of the v16 grant row's physical deletion, not a policy
        # branch in a caller. Historical v15 rows remain readable.
        db.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_adept_grant_paris_retire_on_delete
            AFTER DELETE ON adept_borrower_grants
            WHEN OLD.provider_id='paris'
            BEGIN
                INSERT OR IGNORE INTO paris_adept_grant_retirements
                    (credential_id, account_id, retired_at)
                VALUES (OLD.credential_id, OLD.account_id,
                        CAST(strftime('%s','now') AS INTEGER));
            END
        """)

        # Provider-neutral, v17-compatible *auxiliary* generation witness.
        # Keep schema_version=17 so existing full-release rollback/reader
        # binaries can open the database. The sidecar is idempotent and all
        # mutations (including raw SQLite and older Core writers) are fenced
        # by DB triggers. The tombstones never delete when a connection goes
        # away, so A -> B -> A or delete -> insert cannot recover an epoch.
        #
        # Seed pre-existing rows as generation=1. No historical generation
        # can be reconstructed from a v17 database; new captures start only
        # after triggers have been installed in this transaction.
        db.execute("SAVEPOINT provider_source_epoch_v17")
        try:
            db.execute("""
                CREATE TABLE IF NOT EXISTS provider_connection_epochs (
                    provider_id TEXT NOT NULL,
                    credential_id TEXT NOT NULL,
                    epoch INTEGER NOT NULL
                        CHECK (typeof(epoch)='integer' AND epoch > 0
                               AND epoch < 9223372036854775807),
                    PRIMARY KEY(provider_id, credential_id)
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO provider_connection_epochs
                    (provider_id, credential_id, epoch)
                SELECT provider_id, credential_id, 1
                FROM provider_connections
            """)
            # No routine may roll back or erase a historical generation,
            # including direct SQL cleanup and legacy connection writers.
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_provider_epoch_no_delete
                BEFORE DELETE ON provider_connection_epochs
                BEGIN
                    SELECT RAISE(ABORT, 'source_epoch_retirement_forbidden');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_provider_epoch_no_rewind
                BEFORE UPDATE ON provider_connection_epochs
                WHEN NEW.provider_id != OLD.provider_id
                     OR NEW.credential_id != OLD.credential_id
                     OR typeof(NEW.epoch) != 'integer'
                     OR NEW.epoch <= OLD.epoch
                BEGIN
                    SELECT RAISE(ABORT, 'source_epoch_rewind_forbidden');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_provider_epoch_insert
                AFTER INSERT ON provider_connections
                BEGIN
                    INSERT INTO provider_connection_epochs
                        (provider_id, credential_id, epoch)
                    VALUES (NEW.provider_id, NEW.credential_id, 1)
                    ON CONFLICT(provider_id, credential_id)
                    DO UPDATE SET epoch=epoch+1;
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_provider_epoch_update
                AFTER UPDATE ON provider_connections
                BEGIN
                    -- Retire the previous scope even if a row was re-keyed.
                    INSERT INTO provider_connection_epochs
                        (provider_id, credential_id, epoch)
                    VALUES (OLD.provider_id, OLD.credential_id, 1)
                    ON CONFLICT(provider_id, credential_id)
                    DO UPDATE SET epoch=epoch+1;
                    -- A move to another previously retired scope must also
                    -- invalidate every old generation of that new scope.
                    INSERT INTO provider_connection_epochs
                        (provider_id, credential_id, epoch)
                    SELECT NEW.provider_id, NEW.credential_id, 1
                    WHERE NEW.provider_id != OLD.provider_id
                       OR NEW.credential_id != OLD.credential_id
                    ON CONFLICT(provider_id, credential_id)
                    DO UPDATE SET epoch=epoch+1;
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_provider_epoch_delete
                AFTER DELETE ON provider_connections
                BEGIN
                    INSERT INTO provider_connection_epochs
                        (provider_id, credential_id, epoch)
                    VALUES (OLD.provider_id, OLD.credential_id, 1)
                    ON CONFLICT(provider_id, credential_id)
                    DO UPDATE SET epoch=epoch+1;
                END
            """)
            db.execute("RELEASE SAVEPOINT provider_source_epoch_v17")
        except Exception:
            db.execute("ROLLBACK TO SAVEPOINT provider_source_epoch_v17")
            db.execute("RELEASE SAVEPOINT provider_source_epoch_v17")
            raise

        # A confirmed ADEPT v16 grant is mutable and can be revoked and
        # re-confirmed with the same (identity, borrower, profile) inside one
        # timestamp tick. Capture a separate, monotone generation by SOURCE
        # account. Keep tombstones for deleted grants and old v17 databases.
        #
        # This is an additive post-v17 invariant; do not change the schema
        # version or promote archived v15 Paris bindings to live authority.
        db.execute("SAVEPOINT adept_v16_grant_generation")
        try:
            db.execute("""
                CREATE TABLE IF NOT EXISTS adept_borrower_grant_generations (
                    provider_id TEXT NOT NULL,
                    credential_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    generation INTEGER NOT NULL
                        CHECK (typeof(generation)='integer' AND generation > 0
                               AND generation < 9223372036854775807),
                    PRIMARY KEY(provider_id, credential_id, account_id)
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO adept_borrower_grant_generations
                    (provider_id,credential_id,account_id,generation)
                SELECT provider_id,credential_id,account_id,1
                FROM adept_borrower_grants
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_adept_grant_generation_no_delete
                BEFORE DELETE ON adept_borrower_grant_generations
                BEGIN
                    SELECT RAISE(ABORT,'adept_grant_generation_tombstone');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_adept_grant_generation_no_rewind
                BEFORE UPDATE ON adept_borrower_grant_generations
                WHEN NEW.provider_id IS NOT OLD.provider_id
                  OR NEW.credential_id IS NOT OLD.credential_id
                  OR NEW.account_id IS NOT OLD.account_id
                  OR typeof(NEW.generation) != 'integer'
                  OR NEW.generation <= OLD.generation
                BEGIN
                    SELECT RAISE(ABORT,'adept_grant_generation_rewind');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_adept_grant_generation_insert
                AFTER INSERT ON adept_borrower_grants
                BEGIN
                    INSERT INTO adept_borrower_grant_generations
                        (provider_id,credential_id,account_id,generation)
                    VALUES (NEW.provider_id,NEW.credential_id,NEW.account_id,1)
                    ON CONFLICT(provider_id,credential_id,account_id)
                    DO UPDATE SET generation=generation+1;
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_adept_grant_generation_update
                AFTER UPDATE ON adept_borrower_grants
                BEGIN
                    INSERT INTO adept_borrower_grant_generations
                        (provider_id,credential_id,account_id,generation)
                    VALUES (OLD.provider_id,OLD.credential_id,OLD.account_id,1)
                    ON CONFLICT(provider_id,credential_id,account_id)
                    DO UPDATE SET generation=generation+1;
                    INSERT INTO adept_borrower_grant_generations
                        (provider_id,credential_id,account_id,generation)
                    SELECT NEW.provider_id,NEW.credential_id,NEW.account_id,1
                    WHERE NEW.provider_id IS NOT OLD.provider_id
                       OR NEW.credential_id IS NOT OLD.credential_id
                       OR NEW.account_id IS NOT OLD.account_id
                    ON CONFLICT(provider_id,credential_id,account_id)
                    DO UPDATE SET generation=generation+1;
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_adept_grant_generation_delete
                AFTER DELETE ON adept_borrower_grants
                BEGIN
                    INSERT INTO adept_borrower_grant_generations
                        (provider_id,credential_id,account_id,generation)
                    VALUES (OLD.provider_id,OLD.credential_id,OLD.account_id,1)
                    ON CONFLICT(provider_id,credential_id,account_id)
                    DO UPDATE SET generation=generation+1;
                END
            """)
            db.execute("RELEASE SAVEPOINT adept_v16_grant_generation")
        except Exception:
            db.execute("ROLLBACK TO SAVEPOINT adept_v16_grant_generation")
            db.execute("RELEASE SAVEPOINT adept_v16_grant_generation")
            raise

    @staticmethod
    def _stable_id(prefix: str, *parts: Any) -> str:
        raw = "\x1f".join(str(part or "") for part in parts).encode("utf-8", "surrogatepass")
        return f"{prefix}:{hashlib.sha256(raw).hexdigest()[:32]}"

    @staticmethod
    def _json_dump(value: Any) -> str:
        return json.dumps(value if value is not None else {}, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _json_load(value: Any) -> dict[str, Any]:
        if not value:
            return {}
        try:
            parsed = json.loads(str(value))
            return dict(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _entitlement_id_for(cls, row: dict[str, Any]) -> str:
        return cls._stable_id(
            "entitlement", row.get("provider_id"), row.get("credential_id"), row.get("account_id"),
            row.get("item_id"), row.get("entitlement_type") or "owned", row.get("loan_id"),
        )

    @classmethod
    def _acquisition_id_for(cls, row: dict[str, Any]) -> str:
        return cls._stable_id("acquisition", cls._entitlement_id_for(row))

    @classmethod
    def _generic_status(cls, value: Any) -> str:
        status = str(value or "").strip().lower()
        if status == "complete":
            return "complete"
        if status == "acquiring":
            return "acquiring"
        if status == "attention_required":
            return "attention_required"
        if status in {"error", "failed", "retryable_error"}:
            return "retryable_error"
        if status in {"pending", "pending_acquisition", "queued"}:
            return "pending"
        return "discovered"

    @classmethod
    def _mirror_backup_row(
        cls, db: sqlite3.Connection, row: dict[str, Any], *, now: int | None = None,
        migration: bool = False, archive_only: bool = False,
    ) -> None:
        entitlement_id = cls._entitlement_id_for(row)
        entitlement_type = str(row.get("entitlement_type") or "owned")
        # A v0.7 archive must not overwrite a newer, provider-attested
        # canonical right. Validate the exact owner in the same SQLite
        # transaction as backup_put's raw archive UPSERT, before returning.
        existing_right = db.execute(
            "SELECT provider_id,credential_id,account_id,item_id,"
            "entitlement_type,loan_id,identity_id,metadata_json,state "
            "FROM entitlements WHERE entitlement_id=?",
            (entitlement_id,),
        ).fetchone()
        if existing_right is not None:
            expected = (
                str(row.get("provider_id") or ""),
                str(row.get("credential_id") or ""),
                row.get("account_id"), str(row.get("item_id") or ""),
                entitlement_type, row.get("loan_id"),
            )
            old_owner, offered_owner = existing_right[6], row.get("identity_id")
            if (existing_right[:6] != expected
                    or (old_owner is not None and offered_owner is not None
                        and old_owner != offered_owner)):
                raise ValueError("backup_entitlement_owner_conflict")
        # #3196: a v0.7 replay may share an acquisition ID with an imported
        # completed Core journal, or publish a SECOND synthetic ledger row
        # while a normal canonical-intake stage already owns this source.
        # Neither path may turn historical backup status/SHA into authority
        # over the already durable canonical checkpoint.
        old_id = cls._acquisition_id_for(row)
        expected = (
            str(row.get("provider_id") or ""),
            str(row.get("credential_id") or ""),
            row.get("account_id"),
            str(row.get("item_id") or ""),
            row.get("identity_id"),
        )
        checkpoints = db.execute(
            "SELECT acquisition_id,provider_id,credential_id,account_id,"
            "item_id,identity_id,status,metadata_json FROM acquisition_ledger "
            "WHERE acquisition_id=? OR (provider_id=? AND credential_id=? "
            "AND item_id=?) ORDER BY acquisition_id LIMIT 1001",
            (old_id, expected[0], expected[1], expected[3]),
        ).fetchall()
        if len(checkpoints) > 1000:
            raise ValueError("backup_canonical_receipt_scope_budget")
        for existing_id, p, credential, account, item, owner, stage_status, raw in checkpoints:
            if type(raw) is not str:
                continue
            # Do not identify a completed Core receipt from raw JSON text
            # alone: valid JSON may escape the schema key or any characters
            # in its value (including the canonical marker). Most legacy
            # metadata is a small {"legacy_status": ...} record, so only
            # parse objects with a plausible schema key/escape or marker.
            marker = "canonical.completed-delivery.v1"
            possible_receipt = (
                marker in raw or '"schema"' in raw or "\\u" in raw
            )
            if not possible_receipt:
                continue
            # The canonical marker is NOT a right or local-presence proof.
            # It only blocks an older writer from mutating canonical facts.
            if len(raw) > 65536:
                raise ValueError("backup_canonical_receipt_unreadable")

            def unique_keys(pairs):
                document = {}
                for key, value in pairs:
                    if key in document:
                        raise ValueError("duplicate_canonical_receipt_key")
                    document[key] = value
                return document

            try:
                receipt = json.loads(raw, object_pairs_hook=unique_keys)
            except (ValueError, TypeError, RecursionError) as error:
                raise ValueError("backup_canonical_receipt_unreadable") from error
            if type(receipt) is not dict:
                raise ValueError("backup_canonical_receipt_unreadable")
            if receipt.get("schema") != marker:
                # An unrelated structured legacy record is not a finished
                # Core delivery. A stray literal marker elsewhere in JSON,
                # however, is ambiguous and still fails closed.
                if marker in raw:
                    raise ValueError("backup_canonical_receipt_unreadable")
                continue
            # A completed-delivery checkpoint with a non-complete ledger
            # status is contradictory; never let the old writer guess which
            # state it may overwrite or treat it as confirmed evidence.
            if stage_status != "complete":
                raise ValueError("backup_canonical_receipt_status_conflict")
            stored = (p, credential, account, item, owner)
            if (stored == expected and type(owner) is str and owner
                    and type(account) is str):
                continue
            if existing_id == old_id:
                # A reused deterministic ID must never be reassigned to
                # another account, borrower or book, even via legacy replay.
                raise ValueError("backup_acquisition_owner_conflict")
        # #5975: after the public W1 and SQLite v2->v3 cutovers,
        # no caller may project a 0.7 archive into canonical rights, bytes
        # or catalogues. Keep the strict legacy owner/receipt validation
        # above, but fail closed on any attempt to revive positive mirroring.
        if not archive_only:
            raise ValueError("backup_legacy_canonical_projection_retired")

    def schema_version(self) -> int:
        with self._lock, self._connect() as db:
            return self._read_schema_version(db)

    def _connect(self):
        """Return one reusable SQLite connection per worker thread.

        Most Storage methods use the sqlite connection as a context manager.
        ``sqlite3.Connection.__exit__`` commits/rolls back but deliberately does
        not close the connection, which makes a thread-local connection a safe
        drop-in optimisation for the historical call sites.  This removes the
        open/close + PRAGMA setup cost from the hot paths while preserving the
        existing transaction boundaries.
        """
        with self._connections_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("storage_closed")
            connection = getattr(self._thread_local, "connection", None)
            # A reusable close clears every worker's registered handle,
            # not just the calling thread's thread-local slot.
            if connection is not None and connection in self._connections:
                return connection
            connection = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            try:
                connection.execute("PRAGMA busy_timeout=10000")
                connection.execute("PRAGMA synchronous=NORMAL")
            except BaseException:
                connection.close()
                raise
            self._thread_local.connection = connection
            self._connections.add(connection)
            return connection

    def close_thread_connection(self) -> None:
        """Release only this ephemeral worker's SQLite handle.

        Persistent TaskRunner workers keep their existing reusable connections.
        No other thread's transaction or final Storage lifecycle is affected.
        Use only outside a transaction and outside the storage lock.
        """
        with self._lock, self._connections_lock:
            connection = getattr(self._thread_local, "connection", None)
            if connection is None:
                return
            del self._thread_local.connection
            if connection in self._connections:
                self._connections.remove(connection)
                try:
                    connection.close()
                except sqlite3.Error:
                    pass

    def close(self, *, final: bool = False) -> None:
        """Drain the active locked transaction before closing its connection.

        Ordinary close keeps historical reusable-storage behavior. Final
        lifecycle close also refuses late workers/new connections. Do not
        call close while holding the transaction lock or from a transaction.
        """
        with self._lock, self._connections_lock:
            if final:
                self._closed = True
            connections = list(self._connections)
            self._connections.clear()
            for connection in connections:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
            try:
                del self._thread_local.connection
            except AttributeError:
                pass

    def cache_get(self, namespace: str, key: str, default: Any = None) -> Any:
        now = int(time.time())
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT payload, expires_at FROM cache WHERE namespace=? AND cache_key=?",
                (namespace, key),
            ).fetchone()
            if not row:
                return default
            payload, expires_at = row
            if expires_at < now:
                db.execute("DELETE FROM cache WHERE namespace=? AND cache_key=?", (namespace, key))
                return default
            try:
                return json.loads(payload)
            except Exception:
                return default

    def cache_peek(self, namespace: str, key: str) -> tuple[Any, int] | None:
        """Non-mutating cache read with the exact payload's local write timestamp.

        Expiry is a veto, never an opportunity to delete. stored_at is not
        a provider observation timestamp or an inventory-completeness proof.
        """
        now = int(time.time())
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT payload, stored_at, expires_at FROM cache WHERE namespace=? AND cache_key=?",
                (namespace, key),
            ).fetchone()
            if row is None:
                return None
            payload, stored_at, expires_at = row
            if (type(stored_at) is not int or type(expires_at) is not int
                    or not 0 < stored_at <= now <= expires_at):
                return None
            try:
                return json.loads(payload), stored_at
            except (TypeError, ValueError):
                return None

    def cache_put(self, namespace: str, key: str, value: Any, ttl_seconds: int) -> None:
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO cache(namespace,cache_key,payload,stored_at,expires_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(namespace,cache_key) DO UPDATE SET payload=excluded.payload, stored_at=excluded.stored_at, expires_at=excluded.expires_at",
                (namespace, key, json.dumps(value, ensure_ascii=False), now, now + max(1, ttl_seconds)),
            )

    def cache_delete(self, namespace: str, key: str) -> bool:
        with self._lock, self._connect() as db:
            cur = db.execute(
                "DELETE FROM cache WHERE namespace=? AND cache_key=?",
                (str(namespace), str(key)),
            )
            return bool(cur.rowcount)

    def cache_delete_namespace(self, namespace: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM cache WHERE namespace=?", (namespace,))

    def purge_expired(self) -> int:
        now = int(time.time())
        with self._lock, self._connect() as db:
            cur = db.execute("DELETE FROM cache WHERE expires_at < ?", (now,))
            return cur.rowcount


    def cache_namespace_stats(self) -> list[dict[str, Any]]:
        now = int(time.time())
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT namespace,COUNT(*),COALESCE(SUM(LENGTH(payload)),0),"
                "SUM(CASE WHEN expires_at < ? THEN 1 ELSE 0 END) FROM cache GROUP BY namespace ORDER BY namespace",
                (now,),
            ).fetchall()
        return [
            {"namespace": str(row[0]), "entries": int(row[1] or 0), "size_bytes": int(row[2] or 0), "expired_entries": int(row[3] or 0)}
            for row in rows
        ]

    def cache_delete_namespace_counted(self, namespace: str, *, expired_only: bool = False) -> tuple[int, int]:
        now = int(time.time())
        with self._lock, self._connect() as db:
            where = "namespace=? AND expires_at < ?" if expired_only else "namespace=?"
            params = (str(namespace), now) if expired_only else (str(namespace),)
            row = db.execute(f"SELECT COUNT(*),COALESCE(SUM(LENGTH(payload)),0) FROM cache WHERE {where}", params).fetchone()
            db.execute(f"DELETE FROM cache WHERE {where}", params)
        return int((row or (0,0))[0] or 0), int((row or (0,0))[1] or 0)

    def action_event_put(self, *, identity_id: str | None, action_type: str, outcome: str, provider_id: str = "", plugin_id: str = "", facts: Mapping[str, Any] | None = None, occurred_at: int | None = None) -> str:
        timestamp = int(occurred_at or time.time())
        raw = "\0".join((str(identity_id or ""), str(action_type), str(outcome), str(provider_id), str(plugin_id), str(timestamp), str(time.time_ns()), json.dumps(dict(facts or {}), sort_keys=True, default=str)))
        import hashlib
        event_id = "event:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO action_events(event_id,identity_id,action_type,outcome,provider_id,plugin_id,facts_json,occurred_at) VALUES(?,?,?,?,?,?,?,?)",
                (event_id, identity_id, str(action_type), str(outcome), str(provider_id or ""), str(plugin_id or ""), self._json_dump(dict(facts or {})), timestamp),
            )
        return event_id

    def action_event_counts(self, *, identity_id: str | None, since: int, until: int | None = None) -> list[dict[str, Any]]:
        until = int(until or time.time())
        clauses = ["occurred_at>=?", "occurred_at<=?"]; params: list[Any] = [int(since), until]
        if identity_id is not None:
            clauses.append("identity_id=?"); params.append(str(identity_id))
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT action_type,outcome,COUNT(*) FROM action_events WHERE " + " AND ".join(clauses) + " GROUP BY action_type,outcome ORDER BY action_type,outcome",
                tuple(params),
            ).fetchall()
        return [{"action_type": str(r[0]), "outcome": str(r[1]), "count": int(r[2])} for r in rows]

    @staticmethod
    def _backup_keys() -> list[str]:
        return [
            "revision_id", "title", "author", "format", "local_path", "status", "size", "sha256",
            "updated_at", "error", "job_id", "account_id", "entitlement_type", "loan_id", "expires_at",
            "acquisition_strategy", "executor", "adept_profile", "attempt_count", "last_attempt_at", "attention_code", "identity_id", "cover_url",
        ]

    def backup_get(self, provider_id: str, credential_id: str, item_id: str) -> dict[str, Any] | None:
        keys = self._backup_keys()
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT " + ",".join(keys) + " FROM backup_items "
                "WHERE provider_id=? AND credential_id=? AND item_id=?",
                (provider_id, credential_id, item_id),
            ).fetchone()
        if not row:
            return None
        out = dict(zip(keys, row))
        out.update({"provider_id": provider_id, "credential_id": credential_id, "item_id": item_id})
        return out

    @classmethod
    def _check_legacy_canonical_owner(
        cls, db: sqlite3.Connection, row: dict[str, Any],
    ) -> None:
        """Preserve W1 owner-collision veto without a canonical SQL writer.

        An exact legacy backup PK omits its borrower. An existing canonical
        right or receipt with the same deterministic ID cannot be assigned
        to another profile by a replay, even though this transaction no
        longer updates the canonical row. No rights or receipt are inferred.
        """
        right = db.execute(
            "SELECT provider_id,credential_id,account_id,item_id,"
            "entitlement_type,loan_id,identity_id "
            "FROM entitlements WHERE entitlement_id=?",
            (cls._entitlement_id_for(row),),
        ).fetchone()
        owner = row.get("identity_id")
        if right is not None:
            expected = (
                row["provider_id"], row["credential_id"], row["account_id"],
                row["item_id"], row["entitlement_type"], row["loan_id"],
            )
            if (right[:6] != expected
                    or (right[6] is not None and owner is not None
                        and right[6] != owner)):
                raise ValueError("backup_entitlement_owner_conflict")
        receipt = db.execute(
            "SELECT provider_id,credential_id,account_id,item_id,identity_id "
            "FROM acquisition_ledger WHERE acquisition_id=?",
            (cls._acquisition_id_for(row),),
        ).fetchone()
        if receipt is not None:
            expected = (
                row["provider_id"], row["credential_id"], row["account_id"],
                row["item_id"],
            )
            if (receipt[:4] != expected
                    or (receipt[4] is not None and owner is not None
                        and receipt[4] != owner)):
                raise ValueError("backup_acquisition_owner_conflict")

    def backup_put(self, item: dict[str, Any]) -> None:
        # W1: EVERY provider's new v0.7 compatibility checkpoint must have a
        # SourceKey-qualifiable edition identifier. The historical SQLite
        # table may already contain invalid old keys; preserve those rows for
        # archive inspection and rollback, but never create new ambiguous
        # source coordinates or let a legacy writer mint parallel Core facts.
        key = item.get("item_id")
        if (type(key) is not str or not key.strip()
                or key != key.strip() or len(key) > 1024
                or any(char in key for char in "\x00\r\n")):
            raise ValueError("backup_legacy_item_id_invalid")
        # A poisoned pathname must not be archived for a later compatibility
        # reader, even if this provider's W1 row is currently archive-only.
        if "\x00" in str(item.get("local_path") or ""):
            raise ValueError("backup_legacy_path_invalid")
        now = int(item.get("updated_at") or time.time())
        attempt_count = item.get("attempt_count")
        try:
            attempt_count_value = max(0, int(attempt_count)) if attempt_count is not None else 0
        except (TypeError, ValueError):
            attempt_count_value = 0
        with self._lock, self._connect() as db:
            # W1: a v0.7 key (provider/credential/edition) has no
            # account, branch, right or owner. Once ANY provider has a typed
            # SourceReference for that exact key, its legacy projection must
            # not change the archive or manufacture a parallel canonical A/B.
            #
            # Hold the SQLite writer lease from the source check through the
            # archive UPSERT/mirror. If a caller already holds a transaction,
            # keep its scope: SQLite cannot upgrade a stale read snapshot to a
            # conflicting write, and the transaction must fail closed.
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM source_references WHERE provider_id=? "
                "AND credential_id=? AND edition_id=? LIMIT 1",
                (str(item.get("provider_id") or ""),
                 str(item.get("credential_id") or ""),
                 str(item.get("item_id") or "")),
            ).fetchone() is not None:
                return
            # Without a typed source, ALL providers may update their 0.7
            # archive, but none may mint A/B or local-presence facts here.
            # Historical v2->v3 migration remains independent.
            # The v0.7 checkpoint remains writable for legacy recovery,
            # but neither passive inventory nor active delivery may mirror
            # canonical A/B state. The legacy PK omits owner/account: reject
            # conflicting rebinds before allowing the compatibility update.
            backup_cursor = db.execute(
                "INSERT INTO backup_items("
                "provider_id,credential_id,item_id,revision_id,title,author,format,local_path,status,size,sha256,updated_at,error,job_id,"
                "account_id,entitlement_type,loan_id,expires_at,acquisition_strategy,executor,adept_profile,attempt_count,last_attempt_at,attention_code,identity_id,cover_url"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(provider_id,credential_id,item_id) DO UPDATE SET "
                "revision_id=excluded.revision_id,title=excluded.title,author=excluded.author,format=excluded.format,"
                "local_path=excluded.local_path,status=excluded.status,size=excluded.size,sha256=excluded.sha256,"
                "updated_at=excluded.updated_at,error=excluded.error,job_id=excluded.job_id,"
                "account_id=COALESCE(excluded.account_id,backup_items.account_id),"
                "entitlement_type=COALESCE(NULLIF(excluded.entitlement_type,''),backup_items.entitlement_type),"
                "loan_id=COALESCE(excluded.loan_id,backup_items.loan_id),expires_at=COALESCE(excluded.expires_at,backup_items.expires_at),"
                "acquisition_strategy=COALESCE(excluded.acquisition_strategy,backup_items.acquisition_strategy),"
                "executor=COALESCE(excluded.executor,backup_items.executor),"
                "adept_profile=COALESCE(excluded.adept_profile,backup_items.adept_profile),"
                "attempt_count=MAX(backup_items.attempt_count,excluded.attempt_count),"
                "last_attempt_at=COALESCE(excluded.last_attempt_at,backup_items.last_attempt_at),"
                "attention_code=excluded.attention_code,identity_id=COALESCE(excluded.identity_id,backup_items.identity_id),"
                "cover_url=COALESCE(excluded.cover_url,backup_items.cover_url) "
                "WHERE (backup_items.identity_id IS NULL OR excluded.identity_id IS NULL "
                "OR backup_items.identity_id=excluded.identity_id) "
                "AND (backup_items.account_id IS NULL OR excluded.account_id IS NULL "
                "OR backup_items.account_id=excluded.account_id) "
                "AND backup_items.entitlement_type=excluded.entitlement_type "
                "AND (backup_items.loan_id IS NULL OR excluded.loan_id IS NULL "
                "OR backup_items.loan_id=excluded.loan_id)",
                (
                    str(item.get("provider_id") or ""), str(item.get("credential_id") or ""), str(item.get("item_id") or ""),
                    item.get("revision_id"), str(item.get("title") or item.get("item_id") or "Sans titre"), item.get("author"),
                    item.get("format"), item.get("local_path"), str(item.get("status") or "pending"), item.get("size"),
                    item.get("sha256"), now, item.get("error"), item.get("job_id"), item.get("account_id"),
                    str(item.get("entitlement_type") or "owned"), item.get("loan_id"), item.get("expires_at"),
                    item.get("acquisition_strategy"), item.get("executor"), item.get("adept_profile"), attempt_count_value,
                    item.get("last_attempt_at"), item.get("attention_code"), item.get("identity_id"), item.get("cover_url"),
                ),
            )
            if backup_cursor.rowcount != 1:
                raise ValueError("backup_projection_owner_conflict")
            # Hand off the persisted merged row, never the partial input:
            # omitted account/identity/loan fields must not evade exact owner
            # checks. Every W1 provider ends at archive-only validation.
            keys = ["provider_id", "credential_id", "item_id", *self._backup_keys()]
            persisted = db.execute(
                "SELECT " + ",".join(keys) + " FROM backup_items "
                "WHERE provider_id=? AND credential_id=? AND item_id=?",
                (str(item.get("provider_id") or ""),
                 str(item.get("credential_id") or ""),
                 str(item.get("item_id") or "")),
            ).fetchone()
            if persisted is None:
                raise ValueError("backup_projection_handoff_missing")
            # The old backup PK omits borrower/account. A partial patch
            # must not demote the stored owner before archive collision checks.
            merged = dict(zip(keys, persisted))
            # #3196 / #5975 W1 cutover: ALL 0.7 backup_items are archives.
            # Neither a complete status nor a SHA/path claim is provider A,
            # verified local B, or permission to synthesize a canonical right.
            # Preserve exact cross-owner checks and bounded canonical receipt
            # validation, including for preexisting old Core projections.
            self._check_legacy_canonical_owner(db, merged)
            self._mirror_backup_row(
                db, merged, now=now, migration=False, archive_only=True,
            )

    def backup_list(self, provider_id: str | None = None, credential_id: str | None = None) -> list[dict[str, Any]]:
        item_keys = self._backup_keys()
        keys = ["provider_id", "credential_id", "item_id", *item_keys]
        sql = "SELECT " + ",".join(keys) + " FROM backup_items"
        args: list[Any] = []
        where: list[str] = []
        if provider_id is not None:
            where.append("provider_id=?"); args.append(provider_id)
        if credential_id is not None:
            where.append("credential_id=?"); args.append(credential_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, title COLLATE NOCASE"
        with self._lock, self._connect() as db:
            rows = db.execute(sql, tuple(args)).fetchall()
        return [dict(zip(keys, row)) for row in rows]

    # ---- Identity / provenance model (schema v4 / 0.8.1) -----------------------

    def identity_put(self, identity: Any) -> str:
        if isinstance(identity, dict):
            row = dict(identity)
        else:
            prefs = getattr(identity, "preferences", None)
            row = {
                "identity_id": getattr(identity, "identity_id"),
                "label": getattr(identity, "label", getattr(identity, "identity_id", "Identité")),
                "directory_name": getattr(identity, "directory_name", None),
                "prefer_original_language": getattr(prefs, "prefer_original_language", False),
                "reading_languages": list(getattr(prefs, "reading_languages", ()) or ()),
                "metadata": getattr(identity, "metadata", {}),
            }
        identity_id = str(row.get("identity_id") or "").strip()
        if not identity_id:
            raise ValueError("identity_id required")
        label = str(row.get("label") or identity_id).strip() or identity_id
        directory_name = str(row.get("directory_name") or identity_id).strip() or identity_id
        languages = row.get("reading_languages")
        if not isinstance(languages, (list, tuple)):
            languages = []
        languages = [str(x).strip().lower() for x in languages if str(x).strip()]
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO identities(identity_id,label,directory_name,prefer_original_language,reading_languages_json,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(identity_id) DO UPDATE SET label=excluded.label,directory_name=excluded.directory_name,"
                "prefer_original_language=excluded.prefer_original_language,reading_languages_json=excluded.reading_languages_json,"
                "metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (identity_id, label, directory_name, int(bool(row.get("prefer_original_language", False))),
                 json.dumps(languages, ensure_ascii=False), self._json_dump(row.get("metadata")), now, now),
            )
        return identity_id

    def identities(self) -> list[dict[str, Any]]:
        columns = ["identity_id", "label", "directory_name", "prefer_original_language", "reading_languages_json", "metadata_json", "created_at", "updated_at"]
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT " + ",".join(columns) + " FROM identities ORDER BY label COLLATE NOCASE, identity_id").fetchall()
        out: list[dict[str, Any]] = []
        for values in rows:
            row = dict(zip(columns, values))
            try:
                langs = json.loads(str(row.pop("reading_languages_json") or "[]"))
            except Exception:
                langs = []
            row["reading_languages"] = [str(x) for x in langs] if isinstance(langs, list) else []
            row["prefer_original_language"] = bool(row["prefer_original_language"])
            row["metadata"] = self._json_load(row.pop("metadata_json"))
            out.append(row)
        return out

    def exact_profile_directory_binding(self, identity_id: str) -> tuple[str | None, bool]:
        """Read exact profile folder and its ownership in one SQL snapshot.

        Never enumerate or deserialize unrelated profiles. Corrupt stores
        with duplicate physical folders fail closed despite missing indexes.
        """
        if (type(identity_id) is not str or not identity_id
                or len(identity_id) > 1024
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in identity_id)):
            return None, False
        with self._lock, self._connect() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT directory_name FROM identities "
                "WHERE identity_id=? LIMIT 2", (identity_id,),
            ).fetchall()
            if len(rows) != 1:
                return None, False
            directory = rows[0][0]
            if type(directory) is not str:
                return None, False
            owners = db.execute(
                "SELECT identity_id FROM identities "
                "WHERE directory_name=? LIMIT 2", (directory,),
            ).fetchall()
            return directory, len(owners) == 1 and owners[0][0] == identity_id

    def identity_get(self, identity_id: str) -> dict[str, Any] | None:
        return next((row for row in self.identities() if row["identity_id"] == identity_id), None)

    def relocate_local_path(self, old_path: Path, new_path: Path, *, identity_id: str,
                            provider_id: str | None, classification_root: Path | None = None,
                            classification_filename: str | None = None,
                            _reviewed_source_stamp: tuple | None = None,
                            _reviewed_admission=None) -> None:
        from .core.canonical_publication import _canonical_write_transaction

        old_text = str(old_path.expanduser().resolve())
        new_text = str(new_path.expanduser().resolve())
        now = int(time.time())
        # The broker may unlink the old name after this returns. WAL NORMAL
        # is insufficient if a power loss can roll back the new path.
        with _canonical_write_transaction(self) as db:
            # The caller checked freshness before acquiring SQLite's writer
            # reservation. Other metadata writers do not necessarily share
            # the acquisition lease. Check the same source inside the actual
            # BEGIN IMMEDIATE, before touching any persistent row.
            if _reviewed_source_stamp is not None:
                from .core.library_sqlite_freshness import sqlite_source_stamp
                if (type(_reviewed_source_stamp) is not tuple
                        or sqlite_source_stamp(Path(self.path)) != _reviewed_source_stamp):
                    raise ValueError("relocate_review_source_changed")
            if _reviewed_admission is not None:
                from .core.library_organizer_execution import _NativeRelocationAdmission
                if (type(_reviewed_admission) is not _NativeRelocationAdmission
                        or not _reviewed_admission.in_transaction(
                            db, initial=True, storage=self, identity_id=identity_id,
                            old_path=Path(old_path), new_path=Path(new_path))):
                    raise ValueError("relocate_review_authority_revoked")
            db.execute("SAVEPOINT relocate_local_path")
            try:
                # A user declaration still names the OLD file and contains
                # a stat fingerprint. Merely rewriting placements/backups
                # would strand that association after unlink. Until a
                # transaction can also refresh its fingerprint and consent,
                # refuse this rename BEFORE touching any persistent row.
                # The caller's staged hardlink is recoverable on exception.
                if old_text != new_text:
                    from .core.library_declared_links import (
                        DeclarationRejected, _records,
                    )
                    try:
                        declarations = _records(db)
                    except DeclarationRejected:
                        raise ValueError("relocate_declared_context_unavailable") from None
                    if any(
                        declaration["state"] == "active"
                        and declaration["file"]["path"] == old_text
                        for declaration in declarations
                    ):
                        raise ValueError("relocate_active_declaration_requires_relink")
                canonical_classification = classification_root is not None and provider_id is None
                # Only the private reviewed writer supplies a changed name.
                # A filename witness is not a permission or checkpoint migration.
                if classification_filename is not None and (
                        classification_root is None or canonical_classification
                        or type(classification_filename) is not str
                        or classification_filename != Path(new_text).name
                        or classification_filename == Path(old_text).name):
                    raise ValueError("relocate_classification_scope_conflict")
                checkpoint_rows = []
                # Reconciliation may *not* rename away an acquisition's
                # checkpoint path and then claim that the download is absent.
                # Historical and active metadata cannot safely be distinguished
                # here: refuse rather than corrupt an index_pending recovery,
                # an ADEPT receipt or an independent account's provenance.
                # This is intentionally read-only and fail-closed until #3185
                # provides an explicit transactional checkpoint migration.
                if old_text != new_text:
                    import json as _json
                    from .core.duplicate_maintenance_guard import _mentions_exact_path
                    for index, checkpoint in enumerate(db.execute(
                        "SELECT acquisition_id,provider_id,credential_id,account_id,item_id,"
                        "identity_id,status,artifact_id,metadata_json FROM acquisition_ledger LIMIT ?",
                        (_MAX_RELOCATION_ACQUISITION_ROWS + 1,),
                    )):
                        raw = checkpoint[-1]
                        if (index >= _MAX_RELOCATION_ACQUISITION_ROWS
                                or type(raw) is not str or len(raw) > 1024 * 1024):
                            raise ValueError("relocate_acquisition_context_unavailable")
                        try:
                            value = _json.loads(raw)
                        except (ValueError, TypeError, RecursionError):
                            raise ValueError("relocate_acquisition_context_unavailable") from None
                        if type(value) is not dict:
                            raise ValueError("relocate_acquisition_context_unavailable")
                        if _mentions_exact_path(value, old_text):
                            if not canonical_classification or len(checkpoint_rows) >= 32:
                                raise ValueError("relocate_acquisition_reference_requires_relink")
                            checkpoint_rows.append(checkpoint)
                    # Variant metadata may still identify this exact
                    # physical file as a source or output. Until a separate,
                    # scoped variant-path migration exists, refuse the rename
                    # inside the same transaction rather than strand it.
                    for index, (raw,) in enumerate(db.execute(
                        "SELECT metadata_json FROM artifact_variants"
                    )):
                        if index >= 100_000 or type(raw) is not str or len(raw) > 1024 * 1024:
                            raise ValueError("relocate_variant_context_unavailable")
                        try:
                            value = _json.loads(raw)
                        except (ValueError, TypeError, RecursionError):
                            raise ValueError("relocate_variant_context_unavailable") from None
                        if type(value) is not dict:
                            raise ValueError("relocate_variant_context_unavailable")
                        if _mentions_exact_path(value, old_text):
                            raise ValueError("relocate_variant_reference_requires_relink")
                    # Other canonical rights/bytes/placement records may
                    # carry this pathname independently of the row being moved.
                    # Historical vs active JSON paths are not yet typed: block
                    # rather than silently orphan a surviving reference.
                    from .core.duplicate_maintenance_guard import (
                        canonical_metadata_mentions_path,
                    )
                    extra_reference = canonical_metadata_mentions_path(
                        db, old_text,
                    )
                    if extra_reference is None:
                        raise ValueError("relocate_canonical_metadata_unavailable")
                    if extra_reference:
                        raise ValueError("relocate_canonical_metadata_requires_relink")
                    # Share the existing conservative metadata dependency
                    # check. The typed declaration namespace was validated
                    # above; withdrawn statements are immutable history.
                    from .core.duplicate_maintenance_guard import generic_metadata_mentions_path
                    if generic_metadata_mentions_path(db, old_text, validated_declarations=True):
                        raise ValueError("relocate_generic_metadata_requires_relink")
                    # A shared local_path belonging to another provider or
                    # identity must not remain dangling after this move.
                    if db.execute(
                        "SELECT 1 FROM backup_items WHERE local_path=? AND "
                        "(provider_id IS NOT ? OR identity_id IS NULL "
                        "OR identity_id<>?) LIMIT 1",
                        (old_text, provider_id, identity_id),
                    ).fetchone():
                        raise ValueError("relocate_scope_conflict")
                # A matching path or SHA is not evidence that a placement
                # belongs to the same identity, provider and logical source.
                # Validate *before* changing any backup or catalog references.
                placement_columns = (
                    "SELECT placement_id,metadata_json,identity_id,provider_id,"
                    "artifact_id,source_item_id FROM placements WHERE path=?"
                )
                old_row = db.execute(placement_columns, (old_text,)).fetchone()
                target_row = db.execute(placement_columns, (new_text,)).fetchone()
                if provider_id is None and not canonical_classification:
                    raise ValueError("relocate_scope_conflict")
                if old_row and (
                    not identity_id or (not provider_id and not canonical_classification)
                    or old_row[2] != identity_id or old_row[3] != provider_id
                ):
                    raise ValueError("relocate_scope_conflict")
                if target_row and (
                    not identity_id or not provider_id
                    or target_row[2] != identity_id
                    or target_row[3] != provider_id
                ):
                    raise ValueError("relocate_scope_conflict")
                if old_row and target_row and old_row[0] != target_row[0]:
                    if (
                        not old_row[4] or old_row[4] != target_row[4]
                        or not old_row[5] or old_row[5] != target_row[5]
                    ):
                        raise ValueError("relocate_scope_conflict")
                # The reviewed classification writer supplies the exact library
                # root, not a caller-selected relative string. Qualify that
                # same-profile, same-inode staged move inside this transaction.
                # Ordinary rename callers retain their previous contract.
                classification_relative = None
                if classification_root is not None:
                    import stat

                    root = Path(classification_root)
                    old_name, new_name = Path(old_text), Path(new_text)
                    profiles = db.execute(
                        "SELECT directory_name FROM identities WHERE identity_id=? LIMIT 2",
                        (identity_id,),
                    ).fetchall()
                    if (not root.is_absolute() or root.resolve() != root
                            or Path(old_path) != old_name or Path(new_path) != new_name
                            or len(profiles) != 1 or old_row is None or target_row is not None
                            or not old_row[4]
                            or (old_row[5] is not None if canonical_classification else not old_row[5])
                            or old_name.parent == new_name.parent
                            or (old_name.name != new_name.name and classification_filename is None)):
                        raise ValueError("relocate_classification_scope_conflict")
                    directory = profiles[0][0]
                    if (type(directory) is not str or not directory
                            or directory in (".", "..") or Path(directory).name != directory
                            or chr(92) in directory):
                        raise ValueError("relocate_classification_scope_conflict")
                    owners = db.execute(
                        "SELECT identity_id FROM identities WHERE directory_name=? LIMIT 2",
                        (directory,),
                    ).fetchall()
                    owner = root / directory
                    if (len(owners) != 1 or owners[0][0] != identity_id
                            or not old_name.is_relative_to(owner)
                            or not new_name.is_relative_to(owner)
                            or db.execute("SELECT state FROM placements WHERE placement_id=?",
                                          (old_row[0],)).fetchone()[0] != "present"):
                        raise ValueError("relocate_classification_scope_conflict")
                    if classification_filename is not None:
                        from .filename_suffixes import split_filename_suffix
                        _, old_suffix = split_filename_suffix(old_name)
                        _, new_suffix = split_filename_suffix(new_name)
                        if (old_suffix != new_suffix or old_suffix.casefold() not in
                                (".epub", ".kepub.epub", ".fxl.kepub.epub")):
                            raise ValueError("relocate_classification_scope_conflict")
                        source_parts = old_name.relative_to(owner).parts
                        target_parts = new_name.relative_to(owner).parts
                        if (len(source_parts) != 2 or source_parts[0] != "Acquisitions"
                                or len(target_parts) != 3 or target_parts[0] not in
                                ("Livres", "BD-Manga", "Documents")
                                or any(part.startswith(".") or chr(92) in part for part in target_parts)):
                            raise ValueError("relocate_classification_scope_conflict")
                    old_stat = old_name.stat(follow_symlinks=False)
                    new_stat = new_name.stat(follow_symlinks=False)
                    if (not stat.S_ISREG(old_stat.st_mode) or not stat.S_ISREG(new_stat.st_mode)
                            or (old_stat.st_dev, old_stat.st_ino) !=
                               (new_stat.st_dev, new_stat.st_ino)):
                        raise ValueError("relocate_classification_scope_conflict")
                    classification_relative = (str(old_name.relative_to(root)),
                                               str(new_name.relative_to(root)))
                checkpoint_updates = []
                if canonical_classification:
                    from .core.canonical_recovery import _relocated_completed_checkpoint
                    if not checkpoint_rows:
                        raise ValueError("relocate_acquisition_reference_requires_relink")
                    for checkpoint in checkpoint_rows:
                        checkpoint_updates.append((
                            _relocated_completed_checkpoint(
                                db, checkpoint[0], checkpoint[1:], identity_id=identity_id,
                                artifact_id=old_row[4], old_path=old_text, new_path=new_text),
                            checkpoint[0], checkpoint[-1],
                        ))
                placement_metadata = None
                # A different catalogue projection may still point at the
                # source path even when it uses another placement ID. Do not
                # strand or silently retarget that independent reference.
                # Only the direct metadata.path of the affected placement(s)
                # can be rewritten by the transaction below.
                if old_text != new_text:
                    from .core.duplicate_maintenance_guard import _mentions_exact_path
                    owned_catalog_ids = {
                        row[0] for row in (old_row, target_row) if row is not None
                    }
                    for index, (catalog_placement, raw) in enumerate(db.execute(
                        "SELECT placement_id,metadata_json FROM catalog_entries"
                    )):
                        if index >= 100_000 or type(raw) is not str or len(raw) > 1024 * 1024:
                            raise ValueError("relocate_catalog_context_unavailable")
                        try:
                            catalogue = json.loads(raw)
                        except (ValueError, TypeError, RecursionError):
                            raise ValueError("relocate_catalog_context_unavailable") from None
                        if type(catalogue) is not dict:
                            raise ValueError("relocate_catalog_context_unavailable")
                        if not _mentions_exact_path(catalogue, old_text):
                            continue
                        if catalog_placement not in owned_catalog_ids or any(
                            _mentions_exact_path(value, old_text)
                            for key, value in catalogue.items() if key != "path"
                        ):
                            raise ValueError("relocate_catalog_reference_requires_relink")
                    # Keep a scan-generated relative_path in sync with the
                    # renamed file. Its directory is unchanged for the
                    # normalize_filename operation; directory migration has
                    # a separate transaction and must not use this shortcut.
                    if old_row and (
                        target_row is None or target_row[0] == old_row[0]
                    ):
                        raw = old_row[1]
                        if type(raw) is not str or len(raw) > 1024 * 1024:
                            raise ValueError("relocate_placement_context_unavailable")
                        try:
                            placement_metadata = json.loads(raw)
                        except (ValueError, TypeError, RecursionError):
                            raise ValueError("relocate_placement_context_unavailable") from None
                        if type(placement_metadata) is not dict:
                            raise ValueError("relocate_placement_context_unavailable")
                        if _mentions_exact_path(placement_metadata, old_text):
                            raise ValueError("relocate_placement_reference_requires_relink")
                        relative = placement_metadata.get("relative_path")
                        if relative not in (None, ""):
                            old_name, new_name = Path(old_text), Path(new_text)
                            if (type(relative) is not str or len(relative) > 4096
                                    or Path(relative).is_absolute()
                                    or ".." in Path(relative).parts
                                    or Path(relative).name != old_name.name):
                                raise ValueError("relocate_relative_path_requires_relink")
                            if old_name.parent != new_name.parent:
                                # Catalog writes paths relative to the library
                                # root, including the profile directory. Only
                                # the exact observed value can be migrated.
                                if (classification_relative is None
                                        or relative != classification_relative[0]):
                                    raise ValueError("relocate_relative_path_requires_relink")
                                placement_metadata["relative_path"] = classification_relative[1]
                            else:
                                placement_metadata["relative_path"] = str(
                                    Path(relative).with_name(new_name.name)
                                )
                    else:
                        placement_metadata = None
                # A catalog entry bound to a placement can carry an
                # independent, explicit identity/source/edition/artifact.
                # The relocation below rewrites its identity/provider (and
                # possibly merges its placement ID). That is only safe when
                # none of its recorded coordinates contradicts the owning
                # placement: a row pointing to an old path must not become
                # evidence of another account's or edition's ownership.
                # Check both source and destination before any SQL mutation.
                if old_row:
                    owners = {old_row[0]: old_row}
                    if target_row is not None:
                        owners[target_row[0]] = target_row
                    for placement_key, catalog_identity, catalog_provider, catalog_item, catalog_artifact in db.execute(
                        "SELECT placement_id,identity_id,provider_id,item_id,artifact_id "
                        "FROM catalog_entries WHERE placement_id IN (?,?)",
                        (old_row[0], target_row[0] if target_row else old_row[0]),
                    ):
                        owner = owners.get(placement_key)
                        if owner is None:
                            raise ValueError("relocate_catalog_scope_conflict")
                        for recorded, expected in (
                            (catalog_identity, owner[2]),
                            (catalog_provider, owner[3]),
                            (catalog_item, owner[5]),
                            (catalog_artifact, owner[4]),
                        ):
                            if (recorded not in (None, "") and (
                                type(recorded) is not str
                                or type(expected) is not str
                                or not expected or recorded != expected
                            )):
                                raise ValueError("relocate_catalog_scope_conflict")
                if any(
                    row[0] not in (None, "", identity_id)
                    for row in db.execute(
                        "SELECT identity_id FROM backup_items "
                        "WHERE local_path=? AND provider_id=?",
                        (old_text, provider_id),
                    )
                ):
                    raise ValueError("relocate_scope_conflict")
                # #3196 W5: an unverified historical locator is not authority
                # over any typed SourceReference (including unknown providers).
                # A backup lacks borrower/branch; a matching source on even
                # another account is ambiguous. Preserve the negative veto
                # without granting a positive right or moving the archive.
                if old_text != new_text:
                    if db.execute(
                        "SELECT 1 FROM backup_items AS b WHERE "
                        "b.provider_id=? AND b.identity_id=? "
                        "AND b.local_path=? AND EXISTS ("
                        "SELECT 1 FROM source_references AS s "
                        "WHERE s.provider_id=b.provider_id "
                        "AND s.credential_id=b.credential_id "
                        "AND s.edition_id=b.item_id) LIMIT 1",
                        (provider_id, identity_id, old_text),
                    ).fetchone() is not None:
                        raise ValueError("relocate_canonical_source_requires_core_relink")
                # #3196 W5: backup_items is a passive historical archive
                # for every provider. A filename normalization changes only
                # canonical references, never a legacy receipt's unverified
                # locator. Preserve all scope, collision and typed-source
                # vetoes above; a separately attested relink owns canonical B.
                if old_row:
                    old_placement_id = str(old_row[0])
                    placement_id = old_placement_id
                    if target_row and str(target_row[0]) != old_placement_id:
                        placement_id = str(target_row[0])
                        db.execute(
                            "UPDATE placements SET identity_id=?,provider_id=?,state='present',updated_at=? WHERE placement_id=?",
                            (identity_id, provider_id, now, placement_id),
                        )
                        # The destination may have been discovered by a scan after a
                        # crash between copy and DB rewrite. Merge references safely.
                        db.execute(
                            "UPDATE catalog_entries SET placement_id=?,identity_id=?,provider_id=?,updated_at=? WHERE placement_id=?",
                            (placement_id, identity_id, provider_id, now, old_placement_id),
                        )
                        db.execute("DELETE FROM placements WHERE placement_id=?", (old_placement_id,))
                    else:
                        db.execute(
                            "UPDATE placements SET path=?,identity_id=?,provider_id=?,"
                            "metadata_json=?,updated_at=? WHERE placement_id=?",
                            (new_text, identity_id, provider_id,
                             self._json_dump(placement_metadata)
                             if placement_metadata is not None else old_row[1],
                             now, old_placement_id),
                        )
                    rows = db.execute(
                        "SELECT catalog_entry_id,metadata_json FROM catalog_entries WHERE placement_id=?", (placement_id,)
                    ).fetchall()
                    for catalog_entry_id, catalog_metadata_json in rows:
                        metadata = self._json_load(catalog_metadata_json)
                        if metadata.get("path") in {old_text, None, ""}:
                            metadata["path"] = new_text
                        db.execute(
                            "UPDATE catalog_entries SET identity_id=?,provider_id=?,metadata_json=?,updated_at=? WHERE catalog_entry_id=?",
                            (identity_id, provider_id, self._json_dump(metadata), now, catalog_entry_id),
                        )
                for metadata, record_id, previous in checkpoint_updates:
                    changed = db.execute(
                        "UPDATE acquisition_ledger SET metadata_json=?,updated_at=? "
                        "WHERE acquisition_id=? AND status='complete' AND metadata_json=?",
                        (metadata, now, record_id, previous),
                    )
                    if changed.rowcount != 1:
                        raise ValueError("relocate_acquisition_reference_requires_relink")
                if (_reviewed_admission is not None
                        and not _reviewed_admission.in_transaction(
                            db, initial=False, storage=self, identity_id=identity_id,
                            old_path=Path(old_path), new_path=Path(new_path))):
                    raise ValueError("relocate_review_authority_revoked")
                db.execute("RELEASE SAVEPOINT relocate_local_path")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT relocate_local_path")
                db.execute("RELEASE SAVEPOINT relocate_local_path")
                raise

    def placement_for_path(self, path: Path) -> dict[str, Any] | None:
        text = str(path.expanduser().resolve())
        with self._lock, self._connect() as db:
            row = db.execute("SELECT placement_id FROM placements WHERE path=?", (text,)).fetchone()
        return self.placement_get(str(row[0])) if row else None

    def commit_directory_migration(self, plan: dict[str, Any]) -> None:
        """Commit all local references and journal state in one SQLite transaction."""
        from .identities.directory_migration import JOURNAL_KEY, rewrite_path
        mappings = [(e["old"], e["new"]) for e in plan["entries"]]
        mappings += [(c["old"], c["new"]) for c in plan["changes"]]
        root = Path(plan["root"])
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # A pending canonical duplicate cleanup owns the ORIGINAL inode
            # and both Placement paths until durable unlink + tombstone
            # finalization. An explicit identity-directory migration must not
            # silently move or delete this evidence, including by collapsing
            # two equal-content paths into a single Placement.
            pending = db.execute(
                "SELECT path,identity_id,metadata_json FROM placements "
                "WHERE state='dedup_cleanup_pending' LIMIT 1001"
            ).fetchall()
            if len(pending) > 1000:
                raise ValueError("directory_migration_pending_dedup_budget")
            changed_owners = {str(row["identity_id"]) for row in plan["changes"]}
            def unique_keys(items):
                value = {}
                for key, item in items:
                    if key in value:
                        raise ValueError("directory_migration_pending_dedup_evidence")
                    value[key] = item
                return value
            for path, identity_id, raw in pending:
                if (type(path) is not str or type(identity_id) is not str
                        or identity_id in changed_owners
                        or rewrite_path(path, mappings, root) != path):
                    raise ValueError("directory_migration_pending_dedup_scope")
                try:
                    evidence = json.loads(raw, object_pairs_hook=unique_keys)
                    marker = evidence["core.canonical-dedup-retirement.v1"]
                    keeper_id = marker["keeper_placement_id"]
                except (ValueError, TypeError, KeyError, RecursionError):
                    raise ValueError("directory_migration_pending_dedup_evidence") from None
                if type(keeper_id) is not str or not keeper_id:
                    raise ValueError("directory_migration_pending_dedup_evidence")
                keeper = db.execute(
                    "SELECT path,identity_id FROM placements WHERE placement_id=?",
                    (keeper_id,),
                ).fetchone()
                if (keeper is None or keeper[1] != identity_id
                        or type(keeper[0]) is not str
                        or rewrite_path(keeper[0], mappings, root) != keeper[0]):
                    raise ValueError("directory_migration_pending_dedup_keeper")
            # #3196 W5: a directory mapping of ONE profile's files is
            # not authority to move an archive belonging to another owner,
            # regardless of provider. The legacy PK does not prove identity;
            # use the stored owner, not the folder name or matching bytes.
            # NULL/foreign owners require explicit scoped recovery.
            changed_folders = [
                (str(change["identity_id"]), str(change["old"]))
                for change in plan["changes"]
            ]
            if changed_folders:
                old_paths = db.execute(
                    "SELECT identity_id,local_path FROM backup_items "
                    "WHERE local_path IS NOT NULL LIMIT 100001"
                ).fetchall()
                if len(old_paths) > 100000:
                    raise ValueError("directory_migration_legacy_scope_budget")
                for historical_owner, historical_path in old_paths:
                    if type(historical_path) is not str:
                        raise ValueError("directory_migration_legacy_path_unverifiable")
                    for expected_owner, folder in changed_folders:
                        if (historical_path == folder
                                or historical_path.startswith(folder + os.sep)):
                            if (".." in Path(historical_path).parts
                                    or historical_owner != expected_owner):
                                raise ValueError(
                                    "directory_migration_legacy_owner_requires_relink"
                                )
            # #3196 W5: a canonical SourceReference of ANY provider
            # cannot inherit the changed pathname of a legacy checkpoint.
            # The old receipt has no borrower/branch proof. Refuse before
            # touching Placements or catalogue; use exact-source relink.
            for provider, credential, edition, historical_path in db.execute(
                "SELECT provider_id,credential_id,item_id,local_path "
                "FROM backup_items WHERE local_path IS NOT NULL"
            ).fetchall():
                if (type(historical_path) is str
                        and rewrite_path(historical_path, mappings, root) != historical_path
                        and db.execute(
                            "SELECT 1 FROM source_references WHERE "
                            "provider_id=? AND credential_id=? "
                            "AND edition_id=? LIMIT 1",
                            (provider, credential, edition),
                        ).fetchone() is not None):
                    raise ValueError(
                        "directory_migration_canonical_source_requires_relink"
                    )
            # Repoint old references to an already indexed identical destination.
            for pid, path in db.execute("SELECT placement_id,path FROM placements").fetchall():
                new = rewrite_path(path, mappings, root)
                if new == path:
                    continue
                target = db.execute("SELECT placement_id FROM placements WHERE path=?", (new,)).fetchone()
                if target and target[0] != pid:
                    # #3196 W5: an identical destination FILE does not prove
                    # that two Placement rows represent the same provider
                    # source or borrower. The former merge silently erased
                    # the source's identity, artifact and provider columns,
                    # then rebound its catalogue to the target's Placement.
                    # Only *local-only* present rows sharing one exact
                    # SHA Artifact, with no independently published rights
                    # or historical backup path, may be folded together.
                    # A genuine canonical/legacy relink has a separate
                    # provenance-attested operator; don't infer it from SHA.
                    source_scope = db.execute(
                        "SELECT artifact_id,identity_id,provider_id,"
                        "source_item_id,state FROM placements "
                        "WHERE placement_id=?", (pid,),
                    ).fetchone()
                    target_scope = db.execute(
                        "SELECT artifact_id,identity_id,provider_id,"
                        "source_item_id,state FROM placements "
                        "WHERE placement_id=?", (target[0],),
                    ).fetchone()
                    artifact = source_scope[0] if source_scope else None
                    if (source_scope is None or target_scope is None
                            or type(artifact) is not str
                            or not artifact.startswith("sha256:")
                            or len(artifact) != 71
                            or any(ch not in "0123456789abcdef"
                                   for ch in artifact[7:])
                            or target_scope[0] != artifact
                            or type(source_scope[1]) is not str
                            or not source_scope[1]
                            or target_scope[1] not in (None, "", source_scope[1])
                            or source_scope[2:] != (None, None, "present")
                            or target_scope[2:] != (None, None, "present")
                            or db.execute(
                                "SELECT 1 FROM catalog_entries WHERE "
                                "placement_id IN (?,?) AND "
                                "(provider_id IS NOT NULL OR item_id IS NOT NULL "
                                "OR artifact_id IS NOT ? "
                                "OR local_state NOT IN ('local','present')) "
                                "LIMIT 1", (pid, target[0], artifact),
                            ).fetchone() is not None
                            or db.execute(
                                "SELECT 1 FROM backup_items WHERE "
                                "local_path IN (?,?) LIMIT 1", (path, new),
                            ).fetchone() is not None
                            or db.execute(
                                "SELECT 1 FROM origin_links WHERE "
                                "artifact_id=? LIMIT 1", (artifact,),
                            ).fetchone() is not None):
                        raise ValueError("directory_migration_placement_collision_requires_relink")
                    db.execute("UPDATE catalog_entries SET placement_id=? WHERE placement_id=?", (target[0], pid))
                    db.execute("DELETE FROM placements WHERE placement_id=?", (pid,))
                else:
                    db.execute("UPDATE placements SET path=?,updated_at=? WHERE placement_id=?", (new, now, pid))
            # Folder names once served as synthetic owner IDs for legacy
            # unconfigured trees. Only an EXPLICIT, journaled directory
            # migration may adopt those inferred owners; an ordinary scan
            # must never do so. Requalify them in this same SQLite commit,
            # after relocating paths and before the post-migration scan.
            for change in plan["changes"]:
                identity = str(change["identity_id"])
                destination = str(change["new"])
                for legacy in {
                    Path(str(change["old"])).name,
                    Path(destination).name,
                }:
                    if legacy == identity or not legacy:
                        continue
                    if any(
                        db.execute(
                            f"SELECT 1 FROM {table} WHERE identity_id=? LIMIT 1",
                            (legacy,),
                        ).fetchone()
                        for table in (
                            "identities", "entitlements", "acquisition_ledger",
                            "provider_connections",
                        )
                    ):
                        # A registered/attested owner is not a folder alias.
                        continue
                    prefix = destination + "/"
                    inferred = db.execute(
                        "SELECT placement_id FROM placements "
                        "WHERE identity_id=? AND (path=? OR "
                        "substr(path,1,length(?))=?)",
                        (legacy, destination, prefix, prefix),
                    ).fetchall()
                    for (placement_id,) in inferred:
                        db.execute(
                            "UPDATE placements SET identity_id=?,updated_at=? "
                            "WHERE placement_id=? AND identity_id=?",
                            (identity, now, placement_id, legacy),
                        )
                        db.execute(
                            "UPDATE catalog_entries SET identity_id=?,updated_at=? "
                            "WHERE placement_id=? AND "
                            "(identity_id IS NULL OR identity_id=?)",
                            (identity, now, placement_id, legacy),
                        )
            # #3196 W5: a directory rename never attests a new physical
            # location for a historical backup_items receipt, regardless of
            # provider. Keep its raw locator and timestamp as a read-only
            # archive. Canonical Placements and scoped metadata are migrated
            # separately above/below, with their existing collision vetoes.
            # These JSON containers hold local paths, including nested ledger
            # materialization paths. Provider URLs and text remain untouched.
            for table, key in [("placements","placement_id"),("catalog_entries","catalog_entry_id"),
                               ("acquisition_ledger","acquisition_id"),("artifacts","artifact_id"),("entitlements","entitlement_id")]:
                for iid, value in db.execute(f"SELECT {key},metadata_json FROM {table}").fetchall():
                    before = self._json_load(value)
                    after = rewrite_path(before, mappings, root)
                    if after != before:
                        db.execute(f"UPDATE {table} SET metadata_json=?,updated_at=? WHERE {key}=?", (self._json_dump(after), now, iid))
            for change in plan["changes"]:
                db.execute("UPDATE identities SET directory_name=?,updated_at=? WHERE identity_id=?", (Path(change["new"]).name, now, change["identity_id"]))
            committed = {**plan, "state": "committed"}
            db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (JOURNAL_KEY, json.dumps(committed)))
            db.execute("DELETE FROM cache WHERE namespace='search'")

    def provider_cardinality_policies_set(self, descriptors) -> None:
        """Admit current descriptors as durable SQLite connection policy.

        The borrower/account column is a separate legacy source constraint,
        not inferred from the configured credential cardinality. Tightening
        limits checks already persisted rows in the *same* write transaction.
        """
        pending: dict[str, int | None] = {}
        for descriptor in descriptors:
            if getattr(descriptor, "state", None) != "ready":
                continue
            provider = getattr(descriptor, "id", None)
            limit = getattr(descriptor, "max_accounts_per_identity", None)
            if (type(provider) is not str or not provider.strip()
                    or (limit is not None and (
                        type(limit) is not int or limit < 1
                    ))):
                raise ValueError("invalid_provider_cardinality_descriptor")
            provider = provider.strip().lower()
            if provider in pending:
                raise ValueError("duplicate_provider_cardinality_descriptor")
            pending[provider] = limit
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for provider, limit in pending.items():
                if limit is not None:
                    violations = db.execute(
                        "SELECT 1 FROM provider_connections WHERE provider_id=? "
                        "GROUP BY identity_id HAVING COUNT(*)>? LIMIT 1",
                        (provider, limit),
                    ).fetchone()
                    if violations:
                        raise ValueError("provider_cardinality_policy_conflict")
                db.execute(
                    "INSERT INTO provider_cardinality_policies "
                    "(provider_id,connection_limit,account_limit) VALUES(?,?,NULL) "
                    "ON CONFLICT(provider_id) DO UPDATE "
                    "SET connection_limit=excluded.connection_limit",
                    (provider, limit),
                )

    def provider_connection_put(
        self, item: dict[str, Any], *, max_accounts_per_identity: int | None = None,
    ) -> str:
        """Persist a connection with an atomic provider-neutral cardinality check.

        The optional cap is a Core-admitted descriptor limit, never inferred
        from a supplier ID. Older databases retain their physical uniqueness
        indexes until a separate, transactionally guarded schema migration.
        """
        row = dict(item)
        provider_id = str(row.get("provider_id") or "").strip().lower()
        credential_id = str(row.get("credential_id") or "").strip()
        identity_id = str(row.get("identity_id") or "").strip()
        if not provider_id or not credential_id or not identity_id:
            raise ValueError("provider connection requires identity_id/provider_id/credential_id")
        if max_accounts_per_identity is not None and (
            type(max_accounts_per_identity) is not int or max_accounts_per_identity < 1
        ):
            raise ValueError("invalid_provider_account_limit")
        connection_id = str(row.get("connection_id") or self._stable_id("connection", provider_id, credential_id))
        now = int(time.time())
        with self._lock, self._connect() as db:
            # BEGIN IMMEDIATE serializes the check and the write across
            # independent Storage objects/processes sharing this database.
            db.execute("BEGIN IMMEDIATE")
            if max_accounts_per_identity is not None:
                other = db.execute(
                    "SELECT COUNT(*) FROM provider_connections "
                    "WHERE provider_id=? AND identity_id=? AND credential_id<>?",
                    (provider_id, identity_id, credential_id),
                ).fetchone()
                if other is None or other[0] >= max_accounts_per_identity:
                    raise ValueError("provider_account_limit_exceeded")
            try:
                db.execute(
                    "INSERT INTO provider_connections(connection_id,identity_id,provider_id,credential_id,label,enabled,metadata_json,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(provider_id,credential_id) DO UPDATE SET identity_id=excluded.identity_id,"
                    "label=excluded.label,enabled=excluded.enabled,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                    (connection_id, identity_id, provider_id, credential_id, str(row.get("label") or provider_id),
                     int(bool(row.get("enabled", True))), self._json_dump(row.get("metadata")), now, now),
                )
            except sqlite3.IntegrityError:
                # Existing historic unique indexes must remain effective
                # without allowing a raw sqlite error to disclose scope IDs.
                raise ValueError("provider_connection_constraint_failed") from None
            actual = db.execute(
                "SELECT connection_id FROM provider_connections WHERE provider_id=? AND credential_id=?",
                (provider_id, credential_id),
            ).fetchone()
        return str(actual[0] if actual else connection_id)

    def provider_connection_enabled(
        self, provider_id: str, credential_id: str,
    ) -> bool | None:
        """Return the exact persisted connection switch; None means unregistered.

        Read-only and credential-scoped. An absent connection is not proof
        of permission; callers must still enforce their existing source
        and user-identity boundaries.
        """
        if (type(provider_id) is not str or type(credential_id) is not str
                or not provider_id or not credential_id):
            return False
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT enabled FROM provider_connections "
                "WHERE provider_id=? AND credential_id=? LIMIT 1",
                (provider_id, credential_id),
            ).fetchone()
        return None if row is None else row[0] == 1

    def provider_connections(self, *, identity_id: str | None = None) -> list[dict[str, Any]]:
        columns = ["connection_id", "identity_id", "provider_id", "credential_id", "label", "enabled", "metadata_json", "created_at", "updated_at"]
        sql = "SELECT " + ",".join(columns) + " FROM provider_connections"
        args: tuple[Any, ...] = ()
        if identity_id is not None:
            sql += " WHERE identity_id=?"; args = (identity_id,)
        sql += " ORDER BY identity_id, provider_id, label COLLATE NOCASE"
        with self._lock, self._connect() as db:
            values = db.execute(sql, args).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["enabled"]=bool(row["enabled"]); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def provider_connection_epoch(
        self, provider_id: str, credential_id: str, identity_id: str,
    ) -> int | None:
        """Return a live, owner-scoped *negative fence* with a durable epoch.

        A successful read attests only the current enabled connection owner;
        it is NOT proof of an account, loan, entitlement, ADEPT grant or user
        consent. Callers must pin the returned epoch before external callbacks
        and recheck it before acting. The JOIN uses one SQLite read snapshot.
        """
        values = (provider_id, credential_id, identity_id)
        if any(
            type(value) is not str or not value or len(value) > 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            for value in values
        ):
            return None
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT c.identity_id,c.enabled,e.epoch "
                "FROM provider_connections AS c "
                "JOIN provider_connection_epochs AS e "
                "ON e.provider_id=c.provider_id "
                "AND e.credential_id=c.credential_id "
                "WHERE c.provider_id=? AND c.credential_id=? LIMIT 2",
                (provider_id.casefold(), credential_id),
            ).fetchall()
        if len(rows) != 1:
            return None
        owner, enabled, epoch = rows[0]
        if (type(owner) is not str or owner != identity_id
                or type(enabled) is not int or enabled != 1
                or type(epoch) is not int or epoch < 1):
            return None
        return epoch

    def provider_connection_epoch_current(
        self, provider_id: str, credential_id: str, identity_id: str,
        expected_epoch: int,
    ) -> bool:
        """Detect A->B->A, disable/re-enable and delete/recreate across calls.

        An epoch captured before staging cannot become valid again when the
        connection regains the same owner or account descriptor. No provider
        operation, profile lookup, or write is performed by this predicate.
        """
        if type(expected_epoch) is not int or expected_epoch < 1:
            return False
        return self.provider_connection_epoch(
            provider_id, credential_id, identity_id,
        ) == expected_epoch

    def provider_scope_account_bound(
        self, *, identity_id: str, provider_id: str,
        credential_id: str, account_id: str,
    ) -> bool:
        """One exact connected owner and borrower, read in one SQLite snapshot.

        Called by Core before private selected-offer and content GETs (often
        per network chunk). Never enumerate unrelated account metadata and
        never turn a missing/disabled/rebound connection into permission.
        The upstream primary borrower may have an empty ID.
        """
        values = (identity_id, provider_id, credential_id, account_id)
        if (any(type(v) is not str or len(v) > 1024
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in v)
                for v in values)
                or not identity_id or not provider_id or not credential_id):
            return False
        with self._lock, self._connect() as db:
            # Both cardinality checks must use the same read snapshot:
            # a concurrent owner rebind cannot mix an old connection with
            # a newly registered borrower.
            db.execute("BEGIN")
            connections = db.execute(
                "SELECT connection_id,identity_id,enabled "
                "FROM provider_connections WHERE provider_id=? "
                "AND credential_id=? LIMIT 2",
                (provider_id.lower(), credential_id),
            ).fetchall()
            if (len(connections) != 1
                    or connections[0][1:] != (identity_id, 1)):
                return False
            borrowers = db.execute(
                "SELECT 1 FROM provider_accounts WHERE connection_id=? "
                "AND identity_id=? AND provider_id=? AND credential_id=? "
                "AND account_id=? LIMIT 2",
                (connections[0][0], identity_id, provider_id.lower(),
                 credential_id, account_id),
            ).fetchall()
            return len(borrowers) == 1

    def provider_connection_owner_current(
        self, provider_id: str, credential_id: str, identity_id: str,
    ) -> bool:
        """Attest a live source owner in one SQLite snapshot, without provider I/O.

        An identity remembered at initial loan admission cannot outlive a
        disabled, deleted or rebound connection while an ACSM is staged.
        This is a necessary veto, never an ADEPT profile or borrower grant.
        """
        values = (provider_id, credential_id, identity_id)
        if any(
            type(value) is not str or not value or len(value) > 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            for value in values
        ):
            return False
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT identity_id,enabled FROM provider_connections "
                "WHERE provider_id=? AND credential_id=? LIMIT 2",
                (provider_id.casefold(), credential_id),
            ).fetchall()
        return len(rows) == 1 and rows[0] == (identity_id, 1)

    def identity_for_connection(self, provider_id: str, credential_id: str) -> str | None:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT identity_id FROM provider_connections WHERE provider_id=? AND credential_id=?",
                (str(provider_id).lower(), str(credential_id)),
            ).fetchone()
        return str(row[0]) if row else None

    def provider_account_put(self, item: dict[str, Any]) -> str:
        row = dict(item)
        connection_id = str(row.get("connection_id") or "").strip()
        identity_id = str(row.get("identity_id") or "").strip()
        provider_id = str(row.get("provider_id") or "").strip().lower()
        credential_id = str(row.get("credential_id") or "").strip()
        account_id = str(row.get("account_id") if row.get("account_id") is not None else "")
        if not connection_id or not identity_id or not provider_id or not credential_id:
            raise ValueError("provider account requires connection and provenance")
        provider_account_id = str(row.get("provider_account_id") or self._stable_id("provider-account", connection_id, account_id))
        now = int(time.time())
        with self._lock, self._connect() as db:
            # Historic provider-account constraints remain SQLite-enforced.
            # This generic writer must not implement an extra supplier rule.
            try:
                db.execute(
                    "INSERT INTO provider_accounts(provider_account_id,connection_id,identity_id,provider_id,credential_id,account_id,label,is_primary,metadata_json,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(connection_id,account_id) DO UPDATE SET identity_id=excluded.identity_id,"
                    "label=excluded.label,is_primary=excluded.is_primary,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                    (provider_account_id, connection_id, identity_id, provider_id, credential_id, account_id,
                     str(row.get("label") or account_id or "Compte principal"), int(bool(row.get("is_primary", False))),
                     self._json_dump(row.get("metadata")), now, now),
                )
            except sqlite3.IntegrityError:
                raise ValueError("provider_account_constraint_failed") from None
            actual = db.execute(
                "SELECT provider_account_id FROM provider_accounts WHERE connection_id=? AND account_id=?",
                (connection_id, account_id),
            ).fetchone()
        return str(actual[0] if actual else provider_account_id)

    def provider_accounts(self, *, identity_id: str | None = None) -> list[dict[str, Any]]:
        columns = ["provider_account_id", "connection_id", "identity_id", "provider_id", "credential_id", "account_id", "label", "is_primary", "metadata_json", "created_at", "updated_at"]
        sql = "SELECT " + ",".join(columns) + " FROM provider_accounts"
        args: tuple[Any, ...] = ()
        if identity_id is not None:
            sql += " WHERE identity_id=?"; args = (identity_id,)
        sql += " ORDER BY identity_id, provider_id, is_primary DESC, label COLLATE NOCASE"
        with self._lock, self._connect() as db:
            values = db.execute(sql, args).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["is_primary"]=bool(row["is_primary"]); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def adept_profile_binding_set(self, scope_type: str, scope_id: str, profile_id: str | None) -> None:
        scope_type = str(scope_type).strip().lower()
        scope_id = str(scope_id).strip()
        if scope_type != "identity" or not scope_id:
            raise ValueError("ADE profiles are bound to Paris identities only")
        now = int(time.time())
        with self._lock, self._connect() as db:
            if not str(profile_id or "").strip():
                db.execute("DELETE FROM adept_profile_bindings WHERE scope_type=? AND scope_id=?", (scope_type, scope_id))
            else:
                profile = str(profile_id).strip()
                existing = db.execute(
                    "SELECT scope_id FROM adept_profile_bindings WHERE scope_type='identity' AND profile_id=? AND scope_id<>?",
                    (profile, scope_id),
                ).fetchone()
                if existing:
                    raise ValueError("un profil Kobo-Adept ne peut être lié qu'à une seule identité Paris")
                db.execute(
                    "INSERT INTO adept_profile_bindings(scope_type,scope_id,profile_id,created_at,updated_at) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(scope_type,scope_id) DO UPDATE SET profile_id=excluded.profile_id,updated_at=excluded.updated_at",
                    (scope_type, scope_id, str(profile_id).strip(), now, now),
                )

    def adept_profile_binding_get(self, scope_type: str, scope_id: str) -> str | None:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT profile_id FROM adept_profile_bindings WHERE scope_type=? AND scope_id=?",
                (str(scope_type).strip().lower(), str(scope_id).strip()),
            ).fetchone()
        return str(row[0]) if row else None

    @staticmethod
    def _adept_grant_scope(
        *, provider_id: str, credential_id: str, account_id: str,
    ) -> tuple[str, str, str]:
        """Validate exact native source coordinates; no plugin coercion."""
        if (type(provider_id) is not str or not provider_id
                or type(credential_id) is not str or not credential_id
                or type(account_id) is not str or not account_id):
            raise ValueError("adept_borrower_grant_scope_invalid")
        provider = provider_id.casefold()
        if (not provider or provider_id != provider_id.strip()
                or credential_id != credential_id.strip()
                or account_id != account_id.strip()):
            raise ValueError("adept_borrower_grant_scope_invalid")
        return provider, credential_id, account_id

    @staticmethod
    def _write_attested_adept_grant(
        db: Any, scope: tuple[str, str, str], *,
        connection_identity_id: str, borrower_identity_id: str, profile_id: str,
    ) -> None:
        """Validate and write in the caller's transaction, never commit here."""
        now = int(time.time())
        connection = db.execute(
            "SELECT identity_id FROM provider_connections "
            "WHERE provider_id=? AND credential_id=? AND enabled=1",
            scope[:2],
        ).fetchone()
        identity = db.execute(
            "SELECT 1 FROM identities WHERE identity_id=?",
            (borrower_identity_id,),
        ).fetchone()
        profile = db.execute(
            "SELECT profile_id FROM adept_profile_bindings "
            "WHERE scope_type='identity' AND scope_id=?",
            (borrower_identity_id,),
        ).fetchone()
        accounts = db.execute(
            "SELECT a.provider_account_id FROM provider_accounts AS a "
            "JOIN provider_connections AS c "
            "ON a.connection_id=c.connection_id "
            "AND a.provider_id=c.provider_id "
            "AND a.credential_id=c.credential_id "
            "AND a.identity_id=c.identity_id "
            "WHERE a.provider_id=? AND a.credential_id=? "
            "AND a.account_id=? AND a.identity_id=?",
            (*scope, connection_identity_id),
        ).fetchall()
        if (connection is None or connection[0] != connection_identity_id
                or len(accounts) != 1
                or identity is None or profile is None
                or profile[0] != profile_id):
            raise ValueError("adept_borrower_grant_evidence_invalid")
        db.execute(
            "INSERT INTO adept_borrower_grants "
            "(provider_id,credential_id,account_id,connection_identity_id,"
            "borrower_identity_id,profile_id,confirmed_by,confirmed_at,updated_at) "
            "VALUES(?,?,?,?,?,?,'explicit',?,?) "
            "ON CONFLICT(provider_id,credential_id,account_id) DO UPDATE SET "
            "connection_identity_id=excluded.connection_identity_id,"
            "borrower_identity_id=excluded.borrower_identity_id,"
            "profile_id=excluded.profile_id,confirmed_by=excluded.confirmed_by,"
            "confirmed_at=excluded.confirmed_at,updated_at=excluded.updated_at",
            (*scope, connection_identity_id, borrower_identity_id,
             profile_id, now, now),
        )

    def adept_borrower_grant_put(
        self, *, provider_id: str, credential_id: str, account_id: str,
        connection_identity_id: str, borrower_identity_id: str,
        profile_id: str, confirmed: bool = False,
    ) -> None:
        """Commit a user-confirmed, source-scoped ADEPT grant atomically."""
        scope = self._adept_grant_scope(
            provider_id=provider_id, credential_id=credential_id,
            account_id=account_id,
        )
        if (confirmed is not True or type(confirmed) is not bool
                or type(connection_identity_id) is not str
                or not connection_identity_id
                or type(borrower_identity_id) is not str
                or not borrower_identity_id
                or type(profile_id) is not str or not profile_id):
            raise ValueError("adept_borrower_grant_evidence_invalid")
        with self._lock, self._connect() as db:
            self._write_attested_adept_grant(
                db, scope, connection_identity_id=connection_identity_id,
                borrower_identity_id=borrower_identity_id, profile_id=profile_id,
            )

    def adept_borrower_grant_reconfirm_legacy(
        self, *, provider_id: str, credential_id: str, account_id: str,
        connection_identity_id: str, borrower_identity_id: str,
        profile_id: str, confirmed: bool = False,
    ) -> None:
        """Explicitly reconfirm and retire one Paris legacy row in one commit.

        Transitional boundary. The historical key lacks a provider ID, so
        only an exact native Paris scope may retire it. Never infer consent
        from the old row or migrate rows on database upgrade.
        """
        scope = self._adept_grant_scope(
            provider_id=provider_id, credential_id=credential_id,
            account_id=account_id,
        )
        if (type(confirmed) is not bool or confirmed is not True
                or any(type(v) is not str or not v for v in (
                    connection_identity_id, borrower_identity_id, profile_id
                ))):
            raise ValueError("adept_borrower_grant_evidence_invalid")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            legacy = db.execute(
                "SELECT 1 FROM paris_borrower_adept_bindings AS legacy "
                "JOIN provider_connections AS connection "
                "ON connection.provider_id='paris' "
                "AND connection.credential_id=legacy.credential_id "
                "WHERE legacy.credential_id=? AND legacy.account_id=? "
                "AND connection.provider_id=?",
                (scope[1], scope[2], scope[0]),
            ).fetchone()
            if legacy is None:
                raise ValueError("adept_legacy_grant_not_found")
            self._write_attested_adept_grant(
                db, scope, connection_identity_id=connection_identity_id,
                borrower_identity_id=borrower_identity_id, profile_id=profile_id,
            )
            retired = db.execute(
                "DELETE FROM paris_borrower_adept_bindings "
                "WHERE credential_id=? AND account_id=?",
                scope[1:],
            )
            if retired.rowcount != 1:
                raise ValueError("adept_legacy_grant_retirement_failed")
            # Persist a tombstone in the SAME SQLite transaction. The DB
            # triggers veto even direct historical writers after v16 is
            # deleted; rollback leaves both grant tables unchanged.
            db.execute(
                "INSERT OR IGNORE INTO paris_adept_grant_retirements "
                "(credential_id, account_id, retired_at) VALUES (?, ?, ?)",
                (scope[1], scope[2], int(time.time())),
            )


    def adept_borrower_grant_get(
        self, *, provider_id: str, credential_id: str, account_id: str,
    ) -> dict[str, Any] | None:
        """Return only a still-attested grant from the exact source scope.

        Revocation, profile rotation or connection ownership changes return
        no authority. No legacy grants are silently imported or projected.
        """
        scope = self._adept_grant_scope(
            provider_id=provider_id, credential_id=credential_id,
            account_id=account_id,
        )
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT g.connection_identity_id,g.borrower_identity_id,"
                "g.profile_id,g.confirmed_by,g.confirmed_at,g.updated_at "
                "FROM adept_borrower_grants AS g "
                "JOIN provider_connections AS c "
                "ON c.provider_id=g.provider_id "
                "AND c.credential_id=g.credential_id "
                "AND c.identity_id=g.connection_identity_id "
                "AND c.enabled=1 "
                "JOIN provider_accounts AS a "
                "ON a.provider_id=g.provider_id "
                "AND a.credential_id=g.credential_id "
                "AND a.account_id=g.account_id "
                "AND a.connection_id=c.connection_id "
                "AND a.identity_id=g.connection_identity_id "
                "JOIN identities AS i ON i.identity_id=g.borrower_identity_id "
                "JOIN adept_profile_bindings AS p "
                "ON p.scope_type='identity' "
                "AND p.scope_id=g.borrower_identity_id "
                "AND p.profile_id=g.profile_id "
                "WHERE g.provider_id=? AND g.credential_id=? "
                "AND g.account_id=? AND g.confirmed_by='explicit'",
                scope,
            ).fetchone()
        return (dict(zip(
            ("connection_identity_id", "borrower_identity_id", "profile_id",
             "confirmed_by", "confirmed_at", "updated_at"), row,
        )) if row is not None else None)

    def adept_borrower_grant_generation(
        self, *, provider_id: str, credential_id: str, account_id: str,
        connection_identity_id: str, borrower_identity_id: str,
        profile_id: str,
    ) -> int | None:
        """One exact, live and explicit ADEPT grant snapshot plus generation.

        A generation is necessary *revocation evidence*, never an independent
        grant. It can only be obtained for the same positively confirmed,
        connected, account-attested, borrower/profile-bound v16 row. A v15
        Paris row, entitlement, UI profile or cache cannot supply authority.
        """
        values = (provider_id, credential_id, account_id,
                  connection_identity_id, borrower_identity_id, profile_id)
        if any(
            type(v) is not str or not v or len(v) > 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in v)
            for v in values
        ):
            return None
        try:
            scope = self._adept_grant_scope(
                provider_id=provider_id, credential_id=credential_id,
                account_id=account_id,
            )
        except ValueError:
            return None
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT version.generation "
                "FROM adept_borrower_grants AS g "
                "JOIN adept_borrower_grant_generations AS version "
                "ON version.provider_id=g.provider_id "
                "AND version.credential_id=g.credential_id "
                "AND version.account_id=g.account_id "
                "JOIN provider_connections AS c "
                "ON c.provider_id=g.provider_id "
                "AND c.credential_id=g.credential_id "
                "AND c.identity_id=g.connection_identity_id "
                "AND c.enabled=1 "
                "JOIN provider_accounts AS a "
                "ON a.provider_id=g.provider_id "
                "AND a.credential_id=g.credential_id "
                "AND a.account_id=g.account_id "
                "AND a.connection_id=c.connection_id "
                "AND a.identity_id=g.connection_identity_id "
                "JOIN identities AS i ON i.identity_id=g.borrower_identity_id "
                "JOIN adept_profile_bindings AS p "
                "ON p.scope_type='identity' "
                "AND p.scope_id=g.borrower_identity_id "
                "AND p.profile_id=g.profile_id "
                "WHERE g.provider_id=? AND g.credential_id=? "
                "AND g.account_id=? AND g.confirmed_by='explicit' "
                "AND g.connection_identity_id=? AND g.borrower_identity_id=? "
                "AND g.profile_id=? LIMIT 2",
                (*scope, connection_identity_id, borrower_identity_id,
                 profile_id),
            ).fetchall()
        if len(rows) != 1:
            return None
        generation = rows[0][0]
        return generation if type(generation) is int and generation > 0 else None

    def adept_borrower_grant_generation_current(
        self, *, provider_id: str, credential_id: str, account_id: str,
        connection_identity_id: str, borrower_identity_id: str,
        profile_id: str, expected_generation: int,
    ) -> bool:
        """Veto revoked/reconfirmed/swap-back grants, including same-second ABA."""
        if type(expected_generation) is not int or expected_generation < 1:
            return False
        return self.adept_borrower_grant_generation(
            provider_id=provider_id, credential_id=credential_id,
            account_id=account_id,
            connection_identity_id=connection_identity_id,
            borrower_identity_id=borrower_identity_id,
            profile_id=profile_id,
        ) == expected_generation

    def adept_borrower_grant_delete(
        self, *, provider_id: str, credential_id: str, account_id: str,
    ) -> None:
        scope = self._adept_grant_scope(
            provider_id=provider_id, credential_id=credential_id,
            account_id=account_id,
        )
        # The v17 SQL trigger handles the Paris tombstone atomically for
        # *all* deletion paths, including indirect connection/profile cleanup
        # and external SQLite callers, not only this public API.
        with self._lock, self._connect() as db:
            db.execute(
                "DELETE FROM adept_borrower_grants WHERE provider_id=? "
                "AND credential_id=? AND account_id=?",
                scope,
            )

    def paris_borrower_adept_binding_put(
        self, *, credential_id: str, account_id: str, borrower_identity_id: str,
        profile_id: str, confirmed: bool = False,
    ) -> None:
        """Retired v15 write API, preserved as a fail-closed ABI stub.

        Historical rows remain readable for provenance, safe return handling,
        explicit v16 reconfirmation and SQLite upgrade. A new legacy binding
        is never written through the live Core, even after v16 revocation.
        """
        raise ValueError("Paris ADEPT legacy binding writer retired")

    def paris_borrower_adept_binding_get(
        self, *, credential_id: str, account_id: str,
    ) -> dict[str, Any] | None:
        credential = str(credential_id or "").strip()
        borrower = str(account_id or "").strip()
        if not credential or not borrower:
            return None
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT b.connection_identity_id,b.borrower_identity_id,"
                "b.profile_id,b.confirmed_by,b.confirmed_at,b.updated_at,"
                "EXISTS(SELECT 1 FROM paris_adept_grant_retirements AS r "
                "WHERE r.credential_id=b.credential_id AND r.account_id=b.account_id) "
                "FROM paris_borrower_adept_bindings AS b "
                "WHERE b.credential_id=? AND b.account_id=?",
                (credential, borrower),
            ).fetchone()
        if row is None:
            return None
        return {
            **dict(zip(
                ("connection_identity_id", "borrower_identity_id", "profile_id",
                 "confirmed_by", "confirmed_at", "updated_at"), row[:6],
            )),
            "retired_for_authority": bool(row[6]),
            # Historical table has no provider column: its schema was
            # exclusively Paris. Expose immutable origin evidence so a
            # source-neutral Core reader can compare native coordinates
            # without inventing a provider-specific decision or replaying
            # an unscoped v15 grant for another library.
            "source_provider": "paris",
        }

    def paris_borrower_adept_bindings(
        self, *, credential_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List locally confirmed bindings only, without contacting Paris/Adobe."""
        query = (
            "SELECT credential_id,account_id,connection_identity_id,"
            "borrower_identity_id,profile_id,confirmed_by,confirmed_at,updated_at "
            "FROM paris_borrower_adept_bindings"
        )
        params: tuple[str, ...] = ()
        if credential_id is not None:
            query += " WHERE credential_id=?"
            params = (str(credential_id).strip(),)
        query += " ORDER BY credential_id,account_id"
        with self._lock, self._connect() as db:
            rows = db.execute(query, params).fetchall()
        fields = (
            "credential_id", "account_id", "connection_identity_id",
            "borrower_identity_id", "profile_id", "confirmed_by",
            "confirmed_at", "updated_at",
        )
        return [dict(zip(fields, row)) for row in rows]

    def paris_borrower_adept_binding_delete(
        self, *, credential_id: str, account_id: str,
    ) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "DELETE FROM paris_borrower_adept_bindings WHERE credential_id=? AND account_id=?",
                (str(credential_id).strip(), str(account_id).strip()),
            )

    def device_binding_put(self, item: dict[str, Any]) -> str:
        row = dict(item); device_id = str(row.get("device_id") or "").strip(); identity_id = str(row.get("identity_id") or "").strip()
        if not device_id or not identity_id:
            raise ValueError("device binding requires device_id and identity_id")
        target_directory = str(row.get("target_directory") or "Books/Paris").strip() or "Books/Paris"
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO device_bindings(device_id,identity_id,label,enabled,metadata_json,created_at,updated_at,target_directory) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET identity_id=excluded.identity_id,label=excluded.label,enabled=excluded.enabled,"
                "metadata_json=excluded.metadata_json,target_directory=excluded.target_directory,updated_at=excluded.updated_at",
                (device_id, identity_id, row.get("label"), int(bool(row.get("enabled", True))), self._json_dump(row.get("metadata")), now, now, target_directory),
            )
        return device_id

    def device_local_reader_declare(
        self, *, identity_id: str, device_id: str, label: str,
        root: Path, enabled: bool = False,
    ) -> str:
        """Bind an existing dedicated directory, without copying or deleting."""
        from hashlib import sha256
        from .core.device_usb_mount import _observe_local_reader

        if (any(type(v) is not str or not 1 <= len(v) <= 128
                or v != v.strip() or not v.isprintable()
                for v in (identity_id, device_id, label))
                or type(enabled) is not bool or not isinstance(root, Path)
                or not root.is_absolute() or len(root.parts) < 3
                or root.resolve(strict=True) != root or not root.is_dir()):
            raise ValueError("invalid local reader declaration")
        info = root.stat()
        fingerprint = "local-" + sha256(
            f"{info.st_dev}:{info.st_ino}".encode("ascii")
        ).hexdigest()
        metadata = {
            "reader_transport": "local", "usb_fingerprint": fingerprint,
            "local_root": str(root), "local_device": info.st_dev,
            "local_inode": info.st_ino,
        }
        def overlap(a, b):
            return a.is_relative_to(b) or b.is_relative_to(a)

        if overlap(root, self.path.resolve()):
            raise ValueError("local reader overlaps Cifereca database")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM identities WHERE identity_id=?",
                          (identity_id,)).fetchone() is None:
                raise ValueError("local reader identity not configured")
            for stored_id, owner, raw in db.execute(
                "SELECT device_id,identity_id,metadata_json FROM device_bindings"
            ):
                old = self._json_load(raw)
                if stored_id == device_id:
                    if owner != identity_id or type(old) is not dict or any(
                        old.get(k) != v for k, v in metadata.items()
                    ):
                        raise ValueError("local reader rebind requires explicit unlink")
                    metadata = old
                    continue
                if type(old) is dict and (
                    old.get("usb_fingerprint") == fingerprint or
                    (old.get("reader_transport") == "local"
                     and type(old.get("local_root")) is str
                     and overlap(root, Path(old["local_root"])))
                ):
                    raise ValueError("local reader directory already bound")
            for (path,) in db.execute("SELECT path FROM placements"):
                if type(path) is str and overlap(root, Path(path).resolve()):
                    raise ValueError("local reader overlaps a library placement")
            if _observe_local_reader(identity_id, {
                "device_id": device_id, "metadata": metadata,
            }, root) is None:
                raise ValueError("local reader directory changed")
            now = int(time.time())
            db.execute(
                "INSERT INTO device_bindings(device_id,identity_id,label,enabled,"
                "metadata_json,created_at,updated_at,target_directory) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET label=excluded.label,"
                "enabled=excluded.enabled,updated_at=excluded.updated_at",
                (device_id, identity_id, label, int(enabled), self._json_dump(metadata),
                 now, now, "Books/Cifereca"),
            )
        return device_id

    def device_usb_binding_declare(
        self, *, identity_id: str, device_id: str, label: str,
        usb_fingerprint: str, enabled: bool = False,
    ) -> str:
        """Declare one local USB reader; never mount or write to the device.

        Device fingerprints are *claimed* local configuration identifiers.
        They become evidence of physical presence only after a separate,
        exact-volume USB scan. A prior device owner/fingerprint cannot be
        silently replaced by a Settings save, and intents are never moved.
        """
        if any(
            type(value) is not str or not 1 <= len(value) <= 128
            or value != value.strip() or not value.isprintable()
            for value in (identity_id, device_id)
        ):
            raise ValueError("invalid USB device or identity identifier")
        if (type(usb_fingerprint) is not str
                or not 8 <= len(usb_fingerprint) <= 128
                or any(char not in "abcdefghijklmnopqrstuvwxyz"
                       "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-"
                       for char in usb_fingerprint)):
            raise ValueError("invalid USB volume fingerprint")
        if (type(label) is not str or not 1 <= len(label.strip()) <= 120
                or label != label.strip() or not label.isprintable()):
            raise ValueError("invalid USB device label")
        if type(enabled) is not bool:
            raise ValueError("USB device enabled must be explicit boolean")
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM identities WHERE identity_id=?",
                (identity_id,),
            ).fetchone() is None:
                raise ValueError("USB device identity not configured")
            rows = db.execute(
                "SELECT device_id,identity_id,metadata_json FROM device_bindings"
            ).fetchall()
            existing = None
            for stored_id, stored_identity, stored_json in rows:
                metadata = self._json_load(stored_json)
                if type(metadata) is not dict:
                    if stored_id == device_id:
                        raise ValueError("existing USB binding metadata invalid")
                    continue
                stored_fingerprint = metadata.get("usb_fingerprint")
                if stored_id == device_id:
                    existing = (stored_identity, stored_fingerprint)
                elif (type(stored_fingerprint) is str
                      and stored_fingerprint.casefold() == usb_fingerprint.casefold()):
                    raise ValueError("USB volume already bound to another device")
            if existing is not None:
                if existing != (identity_id, usb_fingerprint):
                    raise ValueError("USB device rebind requires explicit unlink")
                # Preserve historical target/metadata and every placement;
                # changing a label/activation cannot refresh device evidence.
                db.execute(
                    "UPDATE device_bindings SET label=?,enabled=?,updated_at=? "
                    "WHERE device_id=? AND identity_id=?",
                    (label, int(enabled), now, device_id, identity_id),
                )
                return device_id
            db.execute(
                "INSERT INTO device_bindings("
                "device_id,identity_id,label,enabled,metadata_json,"
                "created_at,updated_at,target_directory"
                ") VALUES(?,?,?,?,?,?,?,?)",
                (device_id, identity_id, label, int(enabled),
                 self._json_dump({"usb_fingerprint": usb_fingerprint}),
                 now, now, "Books/Cifereca"),
            )
            return device_id

    def device_usb_reader_formats_set(
        self, *, identity_id: str, device_id: str,
        usb_fingerprint: str, supported_formats: tuple[str, ...],
        preferred_format: str | None = None,
        transfer_profile: str | None = None,
    ) -> str:
        """Persist a reader's *declared* formats for its exact bound volume.

        These are manually asserted capabilities, NOT proof of actual
        hardware, readable content, DRM-free bytes, transfer permission or
        USB presence. Empty formats revoke the declaration. Reconfiguration
        never alters enabled, existing intentions, paths or observations.
        """
        from .core.device_usb_variant_review import _SUFFIX

        if (any(type(value) is not str or not value
                or value != value.strip() for value in
                (identity_id, device_id, usb_fingerprint))
                or type(supported_formats) is not tuple
                or len(supported_formats) > len(_SUFFIX)
                or any(type(value) is not str or value not in _SUFFIX
                       for value in supported_formats)
                or len(set(supported_formats)) != len(supported_formats)
                or (preferred_format is not None and (
                    type(preferred_format) is not str or preferred_format not in supported_formats
                ))):
            raise ValueError("USB reader format declaration invalid")
        if (not 8 <= len(usb_fingerprint) <= 128
                or any(char not in
                       "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                       "0123456789._:-" for char in usb_fingerprint)):
            raise ValueError("USB reader volume fingerprint invalid")
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT identity_id,metadata_json FROM device_bindings "
                "WHERE device_id=?", (device_id,),
            ).fetchone()
            if row is None or row[0] != identity_id:
                raise ValueError("USB reader format owner changed")
            metadata = self._json_load(row[1])
            if (type(metadata) is not dict
                    or metadata.get("usb_fingerprint") != usb_fingerprint):
                raise ValueError("USB reader format volume changed")
            if transfer_profile is not None and (
                    type(transfer_profile) is not str or len(transfer_profile) > 160
                    or any(not c.isascii() or not (c.isalnum() or c in "._-")
                           for c in transfer_profile)
                    or (transfer_profile and "epub" not in supported_formats)):
                raise ValueError("reader_transfer_profile_invalid")
            changed = dict(metadata)
            if supported_formats:
                changed["reader_formats"] = list(supported_formats)
            else:
                changed.pop("reader_formats", None)
            if preferred_format is None:
                changed.pop("reader_preferred_format", None)
            else:
                changed["reader_preferred_format"] = preferred_format
            if transfer_profile is not None:
                if transfer_profile:
                    changed["reader_transfer_profile"] = transfer_profile
                else:
                    changed.pop("reader_transfer_profile", None)
            if "epub" not in supported_formats:
                changed.pop("reader_transfer_profile", None)
            if changed != metadata and ("reader_transfer_profile" in metadata
                                        or "reader_transfer_profile" in changed):
                changed["reader_transfer_revision"] = metadata.get("reader_transfer_revision", 0) + 1
            if changed != metadata:
                db.execute(
                    "UPDATE device_bindings SET metadata_json=?,updated_at=? "
                    "WHERE device_id=? AND identity_id=?",
                    (self._json_dump(changed), now, device_id, identity_id),
                )
        return device_id

    def device_binding_get(self, device_id: str) -> dict[str, Any] | None:
        rows = [row for row in self.device_bindings() if row.get("device_id") == str(device_id)]
        return rows[0] if rows else None

    def device_binding_delete(self, device_id: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM device_placements WHERE device_id=?", (str(device_id),))
            db.execute("DELETE FROM device_bindings WHERE device_id=?", (str(device_id),))

    def device_bindings(self, *, identity_id: str | None = None) -> list[dict[str, Any]]:
        columns=["device_id","identity_id","label","enabled","target_directory","metadata_json","created_at","updated_at"]
        sql="SELECT "+",".join(columns)+" FROM device_bindings"; args: tuple[Any,...]=()
        if identity_id is not None:
            sql += " WHERE identity_id=?"; args=(identity_id,)
        sql += " ORDER BY label COLLATE NOCASE, device_id"
        with self._lock, self._connect() as db:
            values=db.execute(sql,args).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["enabled"]=bool(row["enabled"]); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def device_placement_put(self, item: dict[str, Any]) -> str:
        row = dict(item)
        device_id = str(row.get("device_id") or "").strip()
        artifact_id = str(row.get("artifact_id") or "").strip()
        if not device_id or not artifact_id:
            raise ValueError("device placement requires device_id and artifact_id")
        desired = str(row.get("desired_state") or "keep").strip().lower()
        observed = str(row.get("observed_state") or "unknown").strip().lower()
        if desired not in {"keep", "remove"}:
            raise ValueError("invalid desired device placement state")
        if observed not in {"present", "missing", "unknown"}:
            raise ValueError("invalid observed device placement state")
        placement_id = str(row.get("device_placement_id") or self._stable_id("device-placement", device_id, artifact_id))
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO device_placements(device_placement_id,device_id,artifact_id,desired_state,observed_state,target_relative_path,last_observed_at,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(device_id,artifact_id) DO UPDATE SET "
                "desired_state=excluded.desired_state,observed_state=excluded.observed_state,"
                "target_relative_path=COALESCE(excluded.target_relative_path,device_placements.target_relative_path),"
                "last_observed_at=COALESCE(excluded.last_observed_at,device_placements.last_observed_at),"
                "metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (placement_id, device_id, artifact_id, desired, observed, row.get("target_relative_path"),
                 row.get("last_observed_at"), self._json_dump(row.get("metadata")), now, now),
            )
        return placement_id

    def device_usb_send_choice(self, *, identity_id: str, device_id: str,
                               source_placement_id: str) -> tuple:
        """One exact existing wish or new preferred local Artifact; no writes."""
        from .core.device_usb_send_choice import select_reader_send
        with self._lock, self._connect() as db:
            db.execute("BEGIN")
            return select_reader_send(self, db, identity_id=identity_id, device_id=device_id,
                                      source_placement_id=source_placement_id)

    def device_usb_intent_set(
        self, *, identity_id: str, device_id: str, artifact_id: str,
        desired_state: str, source_placement_id: str | None = None,
        expected_send_choice: tuple | None = None,
        prepared_variant: PreparedVariant | None = None,
    ) -> str:
        """Store a user-declared USB intention; never touch device/files.

        The exact binding, any previous intent and the local artifact scope
        are checked under one SQLite writer transaction. This operation is
        NOT a USB-transfer permission or an observation of device presence.
        Existing observation, managed receipts and relative paths are kept
        byte-for-byte, rather than overwritten by a stale GTK form snapshot.
        """
        if any(
            type(value) is not str or not value or value != value.strip()
            for value in (identity_id, device_id, artifact_id)
        ):
            raise ValueError("device intent requires exact nonempty identifiers")
        if type(desired_state) is not str or desired_state not in ("keep", "remove"):
            raise ValueError("device intent must be keep or remove")
        now = int(time.time())
        with self._lock, ExitStack() as publication, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            binding = db.execute(
                "SELECT identity_id FROM device_bindings WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if binding is None or binding[0] != identity_id:
                raise ValueError("device intent requires exact bound identity")
            if (source_placement_id is not None or expected_send_choice is not None
                    or prepared_variant is not None):
                from .core.device_usb_send_choice import select_reader_send
                if (desired_state != "keep" or type(source_placement_id) is not str
                        or type(expected_send_choice) is not tuple
                        or len(expected_send_choice) != 4
                        or expected_send_choice[0] != artifact_id
                        or select_reader_send(self, db, identity_id=identity_id, device_id=device_id,
                            source_placement_id=source_placement_id,
                            prepared_variant=prepared_variant) != expected_send_choice):
                    raise ValueError("reader send choice changed")
            current = db.execute(
                "SELECT device_placement_id,metadata_json FROM device_placements "
                "WHERE device_id=? AND artifact_id=?",
                (device_id, artifact_id),
            ).fetchone()
            if prepared_variant is not None:
                # The connection exits before publication, including rollback.
                publication.enter_context(prepared_variant.guard)
            if current is not None:
                # Older placements have no origin identity. A reassigned
                # device must never silently make its old intentions belong
                # to a new profile, even when the artifact SHA is shared.
                metadata = self._json_load(current[1])
                if type(metadata) is not dict or metadata.get("intent_identity_id") != identity_id:
                    raise ValueError("device intent owner is unproven")
                db.execute(
                    "UPDATE device_placements SET desired_state=?,updated_at=? "
                    "WHERE device_id=? AND artifact_id=?",
                    (desired_state, now, device_id, artifact_id),
                )
                return str(current[0])
            if desired_state == "remove":
                # No Cifereca-managed prior intent: a fresh declaration must
                # not authorize deletion of arbitrary existing device books.
                raise ValueError("cannot remove an unmanaged device artifact")
            # Local ownership must come from an exact active placement, never
            # a globally shared artifact_id or a catalogue/remote right.
            owned = db.execute(
                "SELECT 1 FROM placements WHERE artifact_id=? "
                "AND identity_id=? AND state='present' LIMIT 1",
                (artifact_id, identity_id),
            ).fetchone()
            if owned is None:
                raise ValueError("device intent requires local identity placement")
            placement_id = self._stable_id("device-placement", device_id, artifact_id)
            db.execute(
                "INSERT INTO device_placements("
                "device_placement_id,device_id,artifact_id,desired_state,"
                "observed_state,target_relative_path,last_observed_at,"
                "metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (placement_id, device_id, artifact_id, "keep", "unknown",
                 None, None, self._json_dump({"intent_identity_id": identity_id}),
                 now, now),
            )
            return placement_id

    def device_usb_reserve_pending_target(
        self, *, identity_id: str, device_id: str, artifact_id: str,
    ) -> str | None:
        """Reserve a pending keep wish using the canonical naming policy.

        A refused proposal leaves the wish pending for review; no file is
        touched. The existing target transaction owns collision/owner checks.
        """
        from .core.device_usb_target_proposal import propose_usb_target

        intent = self.device_placement_get(device_id, artifact_id)
        if not intent or intent.get("desired_state") != "keep":
            return None
        if intent.get("target_relative_path") is not None:
            return intent["target_relative_path"]
        artifact = self.artifact_get(artifact_id)
        binding = self.device_binding_get(device_id)
        if not artifact or not binding:
            return None
        try:
            mode = (binding.get("metadata") or {}).get("reader_target_naming", "sha256")
            source_path = None
            if mode == "source":
                with self._lock, self._connect() as db:
                    paths = db.execute(
                        "SELECT path FROM placements WHERE identity_id=? AND artifact_id=? "
                        "AND state='present' LIMIT 2", (identity_id, artifact_id),
                    ).fetchall()
                if len(paths) != 1:
                    return None
                source_path = paths[0][0]
            proposal = propose_usb_target(
                identity_id=identity_id, binding=binding, intention=intent,
                artifact=artifact, selected_format=artifact.get("media_format"),
                other_intentions=self.device_placements(device_id=device_id),
                source_path=source_path,
            )
            self.device_usb_target_set(
                identity_id=identity_id, device_id=device_id, artifact_id=artifact_id,
                target_relative_path=proposal.target_relative_path,
                expected_target_naming=mode,
            )
            return proposal.target_relative_path
        except ValueError:
            return None

    def device_usb_directory_set(
        self, *, identity_id: str, device_id: str, fingerprint: str,
        target_directory: str, target_naming: str | None = None,
    ) -> None:
        """Change layout before reservation; naming applies to future wishes."""
        from .core.device_usb_preview import _relative
        from .core.device_usb_target_name import NAMING_MODES
        if target_naming is not None and (
            type(target_naming) is not str or target_naming not in NAMING_MODES
        ):
            raise ValueError("invalid reader naming mode")
        if not _relative(target_directory):
            raise ValueError("invalid managed directory")
        reserved = {"CON", "PRN", "AUX", "NUL"}
        reserved.update(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))
        for component in target_directory.split("/"):
            if (component.endswith((".", " "))
                    or len(component.encode("utf-8")) > 255
                    or any(char in '<>:"|?*' for char in component)
                    or component.split(".")[0].upper() in reserved):
                raise ValueError("invalid managed directory component")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT identity_id, metadata_json, target_directory FROM device_bindings WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if (row is None or row[0] != identity_id
                    or (self._json_load(row[1]) or {}).get("usb_fingerprint") != fingerprint):
                raise ValueError("reader association changed")
            metadata = self._json_load(row[1])
            if type(metadata) is not dict:
                raise ValueError("reader association changed")
            if row[2] != target_directory and db.execute(
                "SELECT 1 FROM device_placements WHERE device_id=? AND "
                "(target_relative_path IS NOT NULL OR last_observed_at IS NOT NULL) LIMIT 1",
                (device_id,),
            ).fetchone() is not None:
                raise ValueError("existing destinations require explicit migration")
            changed = dict(metadata)
            if target_naming == "sha256":
                changed.pop("reader_target_naming", None)
            elif target_naming == "source":
                changed["reader_target_naming"] = target_naming
            if row[2] == target_directory and changed == metadata:
                return
            db.execute("UPDATE device_bindings SET target_directory=?,metadata_json=?,updated_at=? WHERE device_id=?",
                       (target_directory, self._json_dump(changed), int(time.time()), device_id))

    def device_usb_binding_forget(
        self, *, identity_id: str, device_id: str, fingerprint: str,
    ) -> None:
        """Forget a scoped association and wishes, never destination bytes."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT identity_id, metadata_json FROM device_bindings WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if (row is None or row[0] != identity_id
                    or (self._json_load(row[1]) or {}).get("usb_fingerprint") != fingerprint):
                raise ValueError("reader association changed")
            db.execute("DELETE FROM device_placements WHERE device_id=?", (device_id,))
            db.execute("DELETE FROM device_bindings WHERE device_id=?", (device_id,))

    def device_usb_target_set(
        self, *, identity_id: str, device_id: str, artifact_id: str,
        target_relative_path: str, expected_target_naming: str | None = None,
    ) -> str:
        """Pin the destination of an *existing* USB keep intention only.

        This is purely declarative, not filesystem I/O or a delivery claim.
        A planned destination is immutable once set: changing it later would
        risk orphaning a prior device file or its managed-write receipt.
        An explicit migration/reconciliation must own that later operation.
        """
        from .core.device_usb_preview import _relative

        if any(
            type(value) is not str or not value or value != value.strip()
            for value in (identity_id, device_id, artifact_id)
        ):
            raise ValueError("device target requires exact identifiers")
        if not _relative(target_relative_path):
            raise ValueError("device target relative path invalid")
        # Reject filesystem-sensitive names even before mounting. The Core
        # must never write a hidden Windows/FAT reserved special name on USB.
        reserved = {"CON", "PRN", "AUX", "NUL"}
        reserved.update(f"{prefix}{number}" for prefix in ("COM", "LPT")
                        for number in range(1, 10))
        for component in target_relative_path.split("/"):
            if (component.endswith((".", " "))
                    or len(component.encode("utf-8")) > 255
                    or any(char in '<>:"|?*' for char in component)
                    or component.split(".")[0].upper() in reserved):
                raise ValueError("device target filesystem name invalid")
        now = int(time.time())
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            binding = db.execute(
                "SELECT identity_id,target_directory,metadata_json FROM device_bindings "
                "WHERE device_id=?", (device_id,),
            ).fetchone()
            if binding is None or binding[0] != identity_id:
                raise ValueError("device target requires exact bound identity")
            managed = binding[1]
            if (type(managed) is not str or not _relative(managed)
                    or not target_relative_path.startswith(managed + "/")):
                raise ValueError("device target outside managed directory")
            current = db.execute(
                "SELECT device_placement_id,desired_state,"
                "target_relative_path,observed_state,last_observed_at,metadata_json "
                "FROM device_placements WHERE device_id=? AND artifact_id=?",
                (device_id, artifact_id),
            ).fetchone()
            if current is None:
                raise ValueError("device target requires an existing intention")
            (placement_id, desired, existing_path, observed_state,
             last_observed_at, raw_metadata) = current
            metadata = self._json_load(raw_metadata)
            if (type(metadata) is not dict
                    or metadata.get("intent_identity_id") != identity_id):
                raise ValueError("device target intent owner is unproven")
            if type(existing_path) is str:
                if existing_path != target_relative_path:
                    raise ValueError("device target migration requires supervision")
                return str(placement_id)
            if existing_path is not None:
                raise ValueError("device target original path invalid")
            if desired != "keep":
                raise ValueError("device target requires a keep intention")
            # Bind a readable destination to the same current local Placement
            # and per-reader choice in this transaction. Legacy arbitrary
            # declarative paths are still non-executable unless they match
            # the closed physical target grammar.
            from .core.device_usb_target_name import usb_target_name, usb_target_format
            binding_meta = self._json_load(binding[2])
            mode = binding_meta.get("reader_target_naming", "sha256") if type(binding_meta) is dict else None
            if expected_target_naming is not None and mode != expected_target_naming:
                raise ValueError("reader naming changed")
            artifact = db.execute("SELECT sha256,media_format FROM artifacts WHERE artifact_id=?",
                                  (artifact_id,)).fetchone()
            if artifact is not None:
                digest, fmt = artifact
                name = target_relative_path.rpartition("/")[2]
                qualified_format = usb_target_format(name, digest)
                if qualified_format is not None and name != usb_target_name(digest, qualified_format):
                    sources = db.execute(
                        "SELECT path FROM placements WHERE identity_id=? AND artifact_id=? "
                        "AND state='present' LIMIT 2", (identity_id, artifact_id),
                    ).fetchall()
                    if (mode != "source" or fmt != qualified_format or len(sources) != 1
                            or target_relative_path != managed + "/" + usb_target_name(
                                digest, fmt, mode=mode, source_path=sources[0][0])):
                        raise ValueError("reader named target source changed")
            if (observed_state != "unknown"
                    or last_observed_at is not None
                    or metadata != {"intent_identity_id": identity_id}):
                raise ValueError("device target has prior observation")
            rows = db.execute(
                "SELECT target_relative_path FROM device_placements "
                "WHERE device_id=? AND artifact_id<>?",
                (device_id, artifact_id),
            ).fetchall()
            for (other,) in rows:
                if (type(other) is str
                        and other.casefold() == target_relative_path.casefold()):
                    raise ValueError("device target path already reserved")
            # The choice cannot change observed_state, last_observed_at or
            # any opaque receipt/provider metadata from previous workers.
            db.execute(
                "UPDATE device_placements SET target_relative_path=?,"
                "updated_at=? WHERE device_id=? AND artifact_id=?",
                (target_relative_path, now, device_id, artifact_id),
            )
            return str(placement_id)

    def device_placement_get(self, device_id: str, artifact_id: str) -> dict[str, Any] | None:
        rows = self.device_placements(device_id=device_id, artifact_id=artifact_id)
        return rows[0] if rows else None

    def device_placements(self, *, device_id: str | None = None, artifact_id: str | None = None) -> list[dict[str, Any]]:
        columns = [
            "device_placement_id", "device_id", "artifact_id", "desired_state", "observed_state",
            "target_relative_path", "last_observed_at", "metadata_json", "created_at", "updated_at",
        ]
        clauses: list[str] = []
        args: list[Any] = []
        if device_id is not None:
            clauses.append("device_id=?"); args.append(str(device_id))
        if artifact_id is not None:
            clauses.append("artifact_id=?"); args.append(str(artifact_id))
        sql = "SELECT " + ",".join(columns) + " FROM device_placements"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY device_id, artifact_id"
        with self._lock, self._connect() as db:
            values = db.execute(sql, tuple(args)).fetchall()
        out: list[dict[str, Any]] = []
        for record in values:
            row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def device_placement_delete(self, device_id: str, artifact_id: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM device_placements WHERE device_id=? AND artifact_id=?", (str(device_id), str(artifact_id)))

    # ---- Generic 0.8 acquisition/catalog model ---------------------------------

    def backup_find_by_local_path(self, path: str) -> dict[str, Any] | None:
        target = str(Path(path).expanduser().resolve())
        item_keys = self._backup_keys()
        keys = ["provider_id", "credential_id", "item_id", *item_keys]
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT " + ",".join(keys) + " FROM backup_items WHERE local_path IS NOT NULL"
            ).fetchall()
        match = None
        for row in rows:
            item = dict(zip(keys, row))
            raw = str(item.get("local_path") or "").strip()
            if not raw:
                continue
            try:
                if str(Path(raw).expanduser().resolve()) != target:
                    continue
            except OSError:
                continue
            # A shared path is not a supplier receipt. Two buyers, accounts,
            # editions or providers may legitimately refer to identical
            # bytes. Choosing the first SQLite row was nondeterministic and
            # could reassign catalogue provenance during a local rescan.
            # Treat multiple rows as unproven rather than promoting one.
            if match is not None:
                return None
            match = item
        return match

    def entitlement_realize_missing_loans(
        self, active_entitlement_ids: set[str], *, identity_id: str | None = None,
        complete_scopes: set[tuple[str, str, str]] | frozenset[tuple[str, str, str]] | None = None,
        now: int | None = None,
    ) -> int:
        """Mark absent loans realized only for complete, exact borrower scopes.

        An identity-level union, a successful sync task and a partial supplier
        response are not negative evidence. No file, placement, artifact or
        acquisition record is removed. Expiration is a separate operation.
        """
        if type(identity_id) is not str or not identity_id:
            return 0
        if type(complete_scopes) not in (set, frozenset) or not 0 < len(complete_scopes) <= 1000:
            return 0
        for scope in complete_scopes:
            if (type(scope) is not tuple or len(scope) != 3
                    or any(type(part) is not str for part in scope)
                    or not scope[0] or not scope[1]):
                # A malformed scope invalidates the entire absence decision.
                return 0
        if type(active_entitlement_ids) is not set or any(
            type(value) is not str for value in active_entitlement_ids
        ):
            return 0
        timestamp = int(now if now is not None else time.time())
        changed = 0
        with self._lock, self._connect() as db:
            for provider, credential, account in sorted(complete_scopes):
                rows = db.execute(
                    "SELECT entitlement_id FROM entitlements "
                    "WHERE entitlement_type='loan' AND state='active' "
                    "AND identity_id=? AND provider_id=? AND credential_id=? "
                    "AND account_id=?",
                    (identity_id, provider, credential, account),
                ).fetchall()
                for (entitlement_id,) in rows:
                    if entitlement_id in active_entitlement_ids:
                        continue
                    cur = db.execute(
                        "UPDATE entitlements SET state='realized',updated_at=? "
                        "WHERE entitlement_id=? AND identity_id=? AND provider_id=? "
                        "AND credential_id=? AND account_id=? "
                        "AND entitlement_type='loan' AND state='active'",
                        (timestamp, entitlement_id, identity_id, provider, credential, account),
                    )
                    changed += cur.rowcount
        return changed

    def sync_run_put(self, row: dict[str, Any]) -> str:
        now = int(row.get("updated_at") or time.time())
        started = int(row.get("started_at") or now)
        sync_run_id = str(row.get("sync_run_id") or self._stable_id("sync", row.get("scope") or "opening", row.get("identity_id"), started, now))
        detail = self._json_dump(row.get("detail") or {})
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO sync_runs(sync_run_id,identity_id,scope,status,started_at,finished_at,new_acquisitions,attention_required,errors,detail_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(sync_run_id) DO UPDATE SET status=excluded.status,finished_at=excluded.finished_at,"
                "new_acquisitions=excluded.new_acquisitions,attention_required=excluded.attention_required,errors=excluded.errors,"
                "detail_json=excluded.detail_json,updated_at=excluded.updated_at",
                (sync_run_id, row.get("identity_id"), str(row.get("scope") or "opening"), str(row.get("status") or "running"),
                 started, row.get("finished_at"), int(row.get("new_acquisitions") or 0), int(row.get("attention_required") or 0),
                 int(row.get("errors") or 0), detail, int(row.get("created_at") or now), now),
            )
        return sync_run_id

    def sync_runs(self, *, identity_id: str | None = None, scope: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        cols = ["sync_run_id","identity_id","scope","status","started_at","finished_at","new_acquisitions","attention_required","errors","detail_json","created_at","updated_at"]
        where: list[str] = []
        args: list[Any] = []
        if identity_id is not None:
            where.append("identity_id=?"); args.append(identity_id)
        if scope is not None:
            where.append("scope=?"); args.append(scope)
        sql = "SELECT " + ",".join(cols) + " FROM sync_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        # Preserve the most recently inserted run when two executions share
        # one-second timestamps. Without this tie breaker an old baseline
        # can hide a fresh running/partial opening run indefinitely.
        sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock, self._connect() as db:
            rows = db.execute(sql, tuple(args)).fetchall()
        out: list[dict[str, Any]] = []
        for values in rows:
            item = dict(zip(cols, values))
            item["detail"] = self._json_load(item.pop("detail_json"))
            out.append(item)
        return out

    def latest_sync_run(self, identity_id: str, *, scope: str = "opening") -> dict[str, Any] | None:
        rows = self.sync_runs(identity_id=identity_id, scope=scope, limit=1)
        return rows[0] if rows else None

    def entitlement_put(self, entitlement: Any) -> str:
        source = getattr(entitlement, "source", None)
        if source is not None:
            row = {
                "entitlement_id": getattr(entitlement, "entitlement_id"),
                "provider_id": getattr(source, "provider_id"),
                "credential_id": getattr(source, "credential_id"),
                "account_id": getattr(source, "account_id", None),
                "identity_id": getattr(source, "identity_id", None),
                "item_id": getattr(entitlement, "item_id"),
                "revision_id": getattr(entitlement, "revision_id", None),
                "entitlement_type": getattr(entitlement, "entitlement_type", "owned"),
                "state": getattr(entitlement, "state", "active"),
                "loan_id": getattr(entitlement, "loan_id", None),
                "expires_at": getattr(entitlement, "expires_at", None),
                "metadata": getattr(entitlement, "metadata", {}),
            }
        else:
            row = dict(entitlement)
            row.setdefault("entitlement_id", self._entitlement_id_for(row))
        now = int(time.time())
        with self._lock, self._connect() as db:
            # Entitlement IDs historically omit identity_id. The same
            # provider/credential/borrower/item/loan can therefore be
            # presented while its connection is assigned to another identity.
            # Never let an ordinary sync "move" the old right or replace
            # its provenance/metadata through ON CONFLICT. A real ownership
            # migration needs an explicit, separately reviewed operation.
            # WHERE executes in the SAME atomic UPSERT as the write, so
            # concurrent SQLite writers cannot race a preliminary SELECT.
            cursor = db.execute(
                "INSERT INTO entitlements(entitlement_id,provider_id,credential_id,account_id,item_id,revision_id,"
                "entitlement_type,state,loan_id,expires_at,metadata_json,discovered_at,updated_at,identity_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(entitlement_id) DO UPDATE SET revision_id=excluded.revision_id,state=excluded.state,"
                "loan_id=COALESCE(excluded.loan_id,entitlements.loan_id),expires_at=COALESCE(excluded.expires_at,entitlements.expires_at),"
                "metadata_json=excluded.metadata_json,identity_id=COALESCE(excluded.identity_id,entitlements.identity_id),updated_at=excluded.updated_at "
                "WHERE entitlements.provider_id=excluded.provider_id "
                "AND entitlements.credential_id=excluded.credential_id "
                "AND entitlements.account_id IS excluded.account_id "
                "AND entitlements.item_id=excluded.item_id "
                "AND entitlements.entitlement_type=excluded.entitlement_type "
                "AND entitlements.loan_id IS excluded.loan_id "
                "AND (entitlements.identity_id IS NULL "
                "OR entitlements.identity_id=excluded.identity_id)",
                (
                    row["entitlement_id"], str(row.get("provider_id") or ""), str(row.get("credential_id") or ""),
                    row.get("account_id"), str(row.get("item_id") or ""), row.get("revision_id"),
                    str(row.get("entitlement_type") or "owned"), str(row.get("state") or "active"),
                    row.get("loan_id"), row.get("expires_at"), self._json_dump(row.get("metadata")), now, now, row.get("identity_id"),
                ),
            )
            if cursor.rowcount != 1:
                # Closed error only: account, item, title, loan ID, database
                # path and provider-supplied text must not leave the Core.
                raise ValueError("entitlement_source_scope_conflict")
        return str(row["entitlement_id"])

    def entitlement_put_positive_loans(self, entitlements: tuple[Any, ...]) -> tuple[str, ...]:
        """Persist one complete positive-loan batch, or leave it unchanged.

        The stable entitlement PK excludes the local identity. Even if the
        first observed loan is valid, a later conflicting loan must NOT leave
        a half-refreshed batch in SQLite. Validate all fields before the first
        INSERT, then perform the guarded per-owner upserts in one transaction.
        An exception (including a stale/foreign owner) rolls back every row.
        No negative inventory proof, ledger or placement is written here.
        """
        from .acquisition_engine import Entitlement

        if type(entitlements) is not tuple or len(entitlements) > 100_000:
            raise ValueError("invalid_positive_loan")
        now = int(time.time())
        rows = []
        seen_source_loans: dict[tuple[str, str, str, str], tuple] = {}
        for entitlement in entitlements:
            if type(entitlement) is not Entitlement or entitlement.entitlement_type != "loan":
                raise ValueError("invalid_positive_loan")
            source = entitlement.source
            fields = (
                source.provider_id, source.credential_id, source.account_id,
                source.identity_id, entitlement.item_id, entitlement.loan_id,
            )
            if (any(type(value) is not str for value in fields)
                    or any(not value for value in (
                        source.provider_id, source.credential_id,
                        source.identity_id, entitlement.item_id, entitlement.loan_id,
                    ))
                    or any(len(value) > 1024 or any(c in value for c in "\0\r\n")
                           for value in fields)
                    or entitlement.state != "active"):
                raise ValueError("invalid_positive_loan")
            row = (
                entitlement.entitlement_id, source.provider_id,
                source.credential_id, source.account_id, entitlement.item_id,
                entitlement.revision_id, "loan", "active",
                entitlement.loan_id, entitlement.expires_at,
                self._json_dump(entitlement.metadata), now, now,
                source.identity_id,
            )
            # The upstream loan coordinate does NOT contain an edition ID.
            # Two editions for the same account/loan must not create two
            # concurrent rights, even if their hashed entitlement IDs differ.
            source_key = (source.provider_id, source.credential_id,
                          source.account_id, entitlement.loan_id)
            previous = seen_source_loans.get(source_key)
            if previous is not None:
                if previous != row:
                    raise ValueError("loan_duplicate_ambiguous")
                continue
            seen_source_loans[source_key] = row
            rows.append(row)
        # Empty/physical-only source inventories are read-only: in particular
        # they must not accidentally commit an unrelated cached transaction.
        if not rows:
            return ()
        statement = (
            "INSERT INTO entitlements("
            "entitlement_id,provider_id,credential_id,account_id,item_id,"
            "revision_id,entitlement_type,state,loan_id,expires_at,"
            "metadata_json,discovered_at,updated_at,identity_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(entitlement_id) DO UPDATE SET "
            "revision_id=excluded.revision_id,state=excluded.state,"
            "loan_id=excluded.loan_id,"
            # This is a fresh POSITIVE supplier observation, not a patch
            # of an unrelated acquisition record. If the current supplier
            # omits the expiry, the *old* deadline is no longer attested.
            # Retaining it could immediately re-realize the newly seen loan.
            "expires_at=excluded.expires_at,"
            "metadata_json=excluded.metadata_json,updated_at=excluded.updated_at "
            "WHERE entitlements.identity_id IS excluded.identity_id "
            "AND entitlements.provider_id=excluded.provider_id "
            "AND entitlements.credential_id=excluded.credential_id "
            "AND entitlements.account_id IS excluded.account_id "
            "AND entitlements.item_id=excluded.item_id "
            "AND entitlements.entitlement_type='loan' "
            "AND entitlements.loan_id IS excluded.loan_id"
        )
        with self._lock, self._connect() as db:
            # A SELECT does not acquire SQLite's write reservation. Without
            # BEGIN IMMEDIATE two *different* Core processes can each see
            # "no loan" before either inserts a conflicting edition. The
            # writer lock must precede the first source/loan lookup.
            if db.in_transaction:
                raise ValueError("storage_busy")
            db.execute("BEGIN IMMEDIATE")
            for row in rows:
                # The lookup and UPSERT share ONE writer transaction. A
                # previous refresh may already have assigned this provider
                # loan ID to another edition (or another local profile).
                # Never insert another entitlement merely because the new
                # edition changes the entitlement PK and avoids ON CONFLICT.
                existing = db.execute(
                    "SELECT entitlement_id FROM entitlements "
                    "WHERE provider_id=? AND credential_id=? AND account_id=? "
                    "AND entitlement_type='loan' AND loan_id=? LIMIT 2",
                    (row[1], row[2], row[3], row[8]),
                ).fetchall()
                if any(other_id != row[0] for (other_id,) in existing):
                    raise ValueError("loan_duplicate_ambiguous")
                if db.execute(statement, row).rowcount != 1:
                    # sqlite3.Connection.__exit__ rolls back the WHOLE batch
                    # before any observer can see the partial positive state.
                    raise ValueError("loan_entitlement_scope_conflict")
        return tuple(row[0] for row in rows)

    def entitlement_put_positive_loan(self, entitlement: Any) -> str:
        """Compatibility single-loan entrypoint with the same atomic guard."""
        return self.entitlement_put_positive_loans((entitlement,))[0]

    def entitlements(self, *, provider_id: str | None = None, state: str | None = None) -> list[dict[str, Any]]:
        columns = [
            "entitlement_id", "provider_id", "credential_id", "account_id", "item_id", "revision_id", "identity_id",
            "entitlement_type", "state", "loan_id", "expires_at", "metadata_json", "discovered_at", "updated_at",
        ]
        where: list[str] = []
        args: list[Any] = []
        if provider_id is not None:
            where.append("provider_id=?"); args.append(provider_id)
        if state is not None:
            where.append("state=?"); args.append(state)
        sql = "SELECT " + ",".join(columns) + " FROM entitlements"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC"
        with self._lock, self._connect() as db:
            rows = db.execute(sql, tuple(args)).fetchall()
        out: list[dict[str, Any]] = []
        for values in rows:
            row = dict(zip(columns, values)); row["metadata"] = self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def entitlement_realize_expired(self, *, now: int | None = None) -> int:
        # ISO-8601 UTC timestamps sort lexically when consistently formatted, but
        # provider inputs are not guaranteed to be. SQLite datetime() normalizes
        # the common formats and ignores rows it cannot parse.
        ts = int(now or time.time())
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
        with self._lock, self._connect() as db:
            cur = db.execute(
                "UPDATE entitlements SET state='realized',updated_at=? "
                "WHERE entitlement_type='loan' AND state='active' AND expires_at IS NOT NULL "
                "AND datetime(expires_at) <= datetime(?)",
                (ts, iso),
            )
            return cur.rowcount

    def acquisition_put(self, item: dict[str, Any], *, insert_only: bool = False,
                        completion_lease=None) -> str:
        row = dict(item)
        if completion_lease is not None:
            from .core.loan_completion_epoch import (
                CompletionEpochRevoked, require_completion_epoch,
                validate_completion_receipt,
            )
            if insert_only is not False:
                raise CompletionEpochRevoked("loan_completion_source_changed")
            validate_completion_receipt(row, completion_lease)
            # Freeze the exact JSON before opening the write transaction.
            # Metadata is caller-owned and may change during serialization.
            receipt_json = self._json_dump(row["metadata"])
            validate_completion_receipt(
                {**row, "metadata": json.loads(receipt_json)}, completion_lease,
            )
        # SQLite's TEXT affinity silently coerces int/bool account markers
        # to digit strings. After that conversion the reader cannot tell
        # an untrusted numeric value from a legitimate borrower barcode.
        # Reject the invalid type BEFORE any INSERT/UPSERT or owner check;
        # preserve None for historical unknown and "" for Paris primary.
        if (row.get("account_id") is not None
                and type(row["account_id"]) is not str):
            raise ValueError("acquisition_account_scope_invalid")
        now = int(row.get("updated_at") or time.time())
        acquisition_id = str(row.get("acquisition_id") or self._stable_id(
            "acquisition", row.get("entitlement_id"), row.get("provider_id"), row.get("credential_id"), row.get("item_id")
        ))
        # Discovery must be insert-only: a repeated observation must not
        # erase a completed artifact or an in-flight/error state. Existing
        # callers retain the historical upsert behaviour by default.
        conflict_sql = (
            "ON CONFLICT(acquisition_id) DO NOTHING" if insert_only else
            "ON CONFLICT(acquisition_id) DO UPDATE SET entitlement_id=COALESCE(excluded.entitlement_id,acquisition_ledger.entitlement_id),"
            "title=COALESCE(excluded.title,acquisition_ledger.title),status=excluded.status,strategy=COALESCE(excluded.strategy,acquisition_ledger.strategy),"
            "executor=COALESCE(excluded.executor,acquisition_ledger.executor),candidate_id=COALESCE(excluded.candidate_id,acquisition_ledger.candidate_id),"
            "artifact_id=COALESCE(excluded.artifact_id,acquisition_ledger.artifact_id),attempt_count=MAX(acquisition_ledger.attempt_count,excluded.attempt_count),"
            "last_attempt_at=COALESCE(excluded.last_attempt_at,acquisition_ledger.last_attempt_at),error_code=excluded.error_code,"
            "error_message=excluded.error_message,attention_code=excluded.attention_code,metadata_json=excluded.metadata_json,"
            "identity_id=COALESCE(excluded.identity_id,acquisition_ledger.identity_id),updated_at=excluded.updated_at "
            # A stable acquisition ID may predate a complete account scope.
            # A collision must not update another borrower or provider's
            # state, artifact, identity or entitlement.
            "WHERE acquisition_ledger.provider_id=excluded.provider_id "
            "AND acquisition_ledger.credential_id=excluded.credential_id "
            "AND acquisition_ledger.account_id IS excluded.account_id "
            "AND acquisition_ledger.item_id=excluded.item_id "
            "AND (acquisition_ledger.identity_id IS NULL "
            "OR excluded.identity_id IS NULL "
            "OR acquisition_ledger.identity_id=excluded.identity_id) "
            "AND (acquisition_ledger.entitlement_id IS NULL "
            "OR excluded.entitlement_id IS NULL "
            "OR acquisition_ledger.entitlement_id=excluded.entitlement_id)"
        )
        with self._lock, self._connect() as db:
            if completion_lease is not None:
                # Serialize against connection generation writers in every
                # process. Re-check within the very transaction committing
                # this receipt, not a previous read snapshot.
                db.execute("BEGIN IMMEDIATE")
                require_completion_epoch(db, completion_lease)
            cursor = db.execute(
                "INSERT INTO acquisition_ledger(acquisition_id,entitlement_id,provider_id,credential_id,account_id,item_id,title,status,"
                "strategy,executor,candidate_id,artifact_id,attempt_count,last_attempt_at,error_code,error_message,attention_code,"
                "metadata_json,created_at,updated_at,identity_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                + conflict_sql,
                (
                    acquisition_id, row.get("entitlement_id"), str(row.get("provider_id") or ""), str(row.get("credential_id") or ""),
                    row.get("account_id"), str(row.get("item_id") or ""), row.get("title"), str(row.get("status") or "discovered"),
                    row.get("strategy"), row.get("executor"), row.get("candidate_id"), row.get("artifact_id"), int(row.get("attempt_count") or 0),
                    row.get("last_attempt_at"), row.get("error_code"), row.get("error_message"), row.get("attention_code"),
                    (receipt_json if completion_lease is not None
                     else self._json_dump(row.get("metadata"))), now, now, row.get("identity_id"),
                ),
            )
            if cursor.rowcount != 1:
                if not insert_only:
                    raise ValueError("acquisition_source_scope_conflict")
                # DO NOTHING means *some* receipt already owns this ID.
                # Before returning its ID to discovery (whose next action may
                # update its state), prove it belongs to the exact source,
                # borrower, library identity and entitlement. A legacy NULL
                # is unknown rather than permission to silently claim it.
                # The preceding INSERT holds the SQLite write transaction,
                # so no other worker can swap the row between these checks.
                existing = db.execute(
                    "SELECT 1 FROM acquisition_ledger WHERE acquisition_id=? "
                    "AND provider_id=? AND credential_id=? "
                    "AND account_id IS ? AND item_id=? "
                    "AND identity_id IS ? AND entitlement_id IS ?",
                    (
                        acquisition_id,
                        str(row.get("provider_id") or ""),
                        str(row.get("credential_id") or ""),
                        row.get("account_id"), str(row.get("item_id") or ""),
                        row.get("identity_id"), row.get("entitlement_id"),
                    ),
                ).fetchone()
                if existing is None:
                    raise ValueError("acquisition_source_scope_conflict")
            if completion_lease is not None:
                require_completion_epoch(db, completion_lease)
        return acquisition_id

    def acquisition_get(self, acquisition_id: str) -> dict[str, Any] | None:
        rows = self.acquisitions(acquisition_id=acquisition_id)
        return rows[0] if rows else None

    def source_materialization_evidence(
        self, *, provider_id: str, credential_id: str, account_id: str,
        identity_id: str, max_rows: int = 100_000,
    ) -> dict[str, list[dict[str, Any]]]:
        """Bounded read snapshot for one account's active owned purchases.

        This is evidence, never authorization to acquire. Keep conflicting
        ledger owners for the SAME credential/item: dropping them would turn
        ambiguous acquisitions into apparently missing books. Placements are
        restricted to the requested identity/provider/purchase/artifact, and
        only referenced artifacts are loaded. No global list or per-item SQL.
        """
        if (not all(type(value) is str and value and len(value) <= 1024
                    and not any(c in value for c in "\0\r\n")
                    for value in (provider_id, credential_id, account_id, identity_id))
                or type(max_rows) is not int or not 1 <= max_rows <= 100_000):
            raise ValueError("invalid_evidence_scope")
        cte = (
            "WITH rights AS (SELECT * FROM entitlements WHERE provider_id=? "
            "AND credential_id=? AND account_id=? AND identity_id=? "
            "AND entitlement_type='owned' AND state='active'), "
            "ledger AS (SELECT a.* FROM acquisition_ledger AS a WHERE "
            "a.provider_id=? AND a.credential_id=? AND EXISTS "
            "(SELECT 1 FROM rights AS r WHERE r.item_id=a.item_id)) "
        )
        args = (provider_id, credential_id, account_id, identity_id,
                provider_id, credential_id)
        queries = {
            "entitlements": (
                "SELECT entitlement_id,provider_id,credential_id,account_id,"
                "item_id,identity_id,entitlement_type,state,loan_id,expires_at,"
                "metadata_json FROM rights", (),
            ),
            "acquisitions": (
                "SELECT acquisition_id,entitlement_id,provider_id,credential_id,"
                "account_id,item_id,identity_id,status,artifact_id FROM ledger", (),
            ),
            "placements": (
                "SELECT DISTINCT p.placement_id,p.artifact_id,p.path,p.identity_id,"
                "p.provider_id,p.source_item_id,p.state FROM ledger AS a "
                "JOIN placements AS p ON p.artifact_id=a.artifact_id "
                "AND p.source_item_id=a.item_id "
                "WHERE p.identity_id=? AND p.provider_id=?", (identity_id, provider_id),
            ),
            "artifacts": (
                "SELECT DISTINCT f.artifact_id,f.sha256,f.size,f.media_format,"
                "f.metadata_json FROM ledger AS a JOIN artifacts AS f "
                "ON f.artifact_id=a.artifact_id", (),
            ),
        }
        result = {}
        with self._lock, self._connect() as db:
            # A Python lock alone does not protect against another process.
            # The read transaction keeps all four tables at one SQLite view.
            db.execute("SAVEPOINT materialization_evidence")
            try:
                for name, (query, extra) in queries.items():
                    cursor = db.execute(cte + query + " LIMIT ?", (*args, *extra, max_rows + 1))
                    columns = [column[0] for column in cursor.description]
                    values = cursor.fetchall()
                    if len(values) > max_rows:
                        raise ValueError("evidence_budget_exhausted")
                    rows = []
                    for record in values:
                        row = dict(zip(columns, record))
                        if "metadata_json" in row:
                            row["metadata"] = self._json_load(row.pop("metadata_json"))
                        if name == "artifacts":
                            row = self._artifact_row_with_kind(row)
                        rows.append(row)
                    result[name] = rows
            finally:
                db.execute("RELEASE SAVEPOINT materialization_evidence")
        return result

    def acquisitions(
        self, *, acquisition_id: str | None = None, provider_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        columns = [
            "acquisition_id", "entitlement_id", "provider_id", "credential_id", "account_id", "item_id", "title", "status",
            "strategy", "executor", "candidate_id", "artifact_id", "attempt_count", "last_attempt_at", "error_code", "error_message",
            "attention_code", "metadata_json", "created_at", "updated_at", "identity_id",
        ]
        where: list[str] = []
        args: list[Any] = []
        if acquisition_id is not None:
            where.append("acquisition_id=?"); args.append(acquisition_id)
        if provider_id is not None:
            where.append("provider_id=?"); args.append(provider_id)
        if status is not None:
            where.append("status=?"); args.append(status)
        sql = "SELECT " + ",".join(columns) + " FROM acquisition_ledger"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, acquisition_id"
        with self._lock, self._connect() as db:
            values = db.execute(sql, tuple(args)).fetchall()
        out: list[dict[str, Any]] = []
        for record in values:
            row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def acquisition_bind_observed_display_loan(
        self, acquisition_id: str, *, path: str, artifact_id: str,
        scope: dict[str, str], placement_provider_id: str,
        provenance_field: str,
    ) -> bool:
        """Core-owned CAS: link a manual import to a *display-only* loan.

        A matching indexed placement is not proof of an upstream entitlement,
        a license, a provider receipt or authorization to download.
        """
        from .core.observed_loan_scope import scope_key
        from .core.provider_identifier import valid_provider_identifier
        import re
        key = scope_key(scope)
        if (key is None
                or type(acquisition_id) is not str or not acquisition_id
                or type(path) is not str or not path or "\0" in path
                or type(artifact_id) is not str
                or re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_id) is None
                or not valid_provider_identifier(placement_provider_id)
                or type(provenance_field) is not str
                or re.fullmatch(r"[a-z][a-z0-9_]{0,60}_observed_loan",
                                provenance_field) is None):
            return False
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT metadata_json FROM acquisition_ledger WHERE acquisition_id=? "
                "AND provider_id='manual' AND strategy='manual_acsm' AND status='complete' "
                "AND identity_id=? AND artifact_id=? AND entitlement_id IS NULL",
                (acquisition_id, key[0], artifact_id),
            ).fetchone()
            if row is None:
                return False
            metadata = self._json_load(row[0])
            if (type(metadata) is not dict
                    or metadata.get('path') != path
                    or metadata.get(provenance_field, scope) != scope):
                return False
            placement = db.execute(
                "SELECT 1 FROM placements WHERE path=? AND artifact_id=? AND identity_id=? "
                "AND provider_id=? AND state='present'",
                (path, artifact_id, key[0], placement_provider_id),
            ).fetchone()
            if placement is None:
                return False
            metadata[provenance_field] = dict(scope)
            db.execute(
                "UPDATE acquisition_ledger SET metadata_json=? WHERE acquisition_id=?",
                (self._json_dump(metadata), acquisition_id),
            )
            return True

    def acquisition_update_state(
        self,
        acquisition_id: str,
        status: str,
        *,
        strategy: str | None = None,
        executor: str | None = None,
        candidate_id: str | None = None,
        artifact_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        attention_code: str | None = None,
        metadata: dict[str, Any] | None = None,
        increment_attempt: bool = False,
    ) -> None:
        now = int(time.time())
        with self._lock, self._connect() as db:
            current = db.execute(
                "SELECT metadata_json FROM acquisition_ledger WHERE acquisition_id=?", (acquisition_id,)
            ).fetchone()
            if current is None:
                raise KeyError(acquisition_id)
            merged = self._json_load(current[0])
            if metadata:
                merged.update(metadata)
            db.execute(
                "UPDATE acquisition_ledger SET status=?,strategy=COALESCE(?,strategy),executor=COALESCE(?,executor),"
                "candidate_id=COALESCE(?,candidate_id),artifact_id=COALESCE(?,artifact_id),"
                "attempt_count=attempt_count+?,last_attempt_at=CASE WHEN ? THEN ? ELSE last_attempt_at END,"
                "error_code=?,error_message=?,attention_code=?,metadata_json=?,updated_at=? WHERE acquisition_id=?",
                (
                    status, strategy, executor, candidate_id, artifact_id, int(increment_attempt), int(increment_attempt), now,
                    error_code, error_message, attention_code, self._json_dump(merged), now, acquisition_id,
                ),
            )

    def acquisition_recover_interrupted(self) -> int:
        now = int(time.time())
        with self._lock, self._connect() as db:
            cur = db.execute(
                "UPDATE acquisition_ledger SET status='retryable_error',error_code='interrupted',"
                "error_message='Acquisition interrompue lors de la précédente exécution',updated_at=? WHERE status='acquiring'",
                (now,),
            )
            return cur.rowcount

    @staticmethod
    def _artifact_row_with_kind(row: dict[str, Any]) -> dict[str, Any]:
        metadata = dict(row.get("metadata") or {})
        artifact_id = str(row.get("artifact_id") or "")
        kind = str(metadata.get("artifact_kind") or ("bundle" if artifact_id.startswith("bundle:") else "file"))
        row["metadata"] = metadata
        row["kind"] = kind if kind in {"file", "bundle"} else "file"
        return row

    def artifact_get(self, artifact_id: str) -> dict[str, Any] | None:
        columns = ["artifact_id", "sha256", "size", "media_format", "mime_type", "metadata_json", "created_at", "updated_at"]
        with self._lock, self._connect() as db:
            record = db.execute(
                "SELECT " + ",".join(columns) + " FROM artifacts WHERE artifact_id=?", (artifact_id,)
            ).fetchone()
        if not record:
            return None
        row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json"))
        return self._artifact_row_with_kind(row)

    def artifacts(self) -> list[dict[str, Any]]:
        columns = ["artifact_id", "sha256", "size", "media_format", "mime_type", "metadata_json", "created_at", "updated_at"]
        with self._lock, self._connect() as db:
            values = db.execute("SELECT " + ",".join(columns) + " FROM artifacts ORDER BY created_at,artifact_id").fetchall()
        out: list[dict[str, Any]] = []
        for record in values:
            row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); out.append(self._artifact_row_with_kind(row))
        return out

    def artifact_put(self, artifact: Any, *, catalog_epub_name_only: bool = False,
                     _catalog_epub_guard=None) -> str | None:
        """Persist an artifact; a catalog filename must not rewrite an existing EPUB family format."""
        if isinstance(artifact, dict):
            row = dict(artifact)
        else:
            row = {
                "artifact_id": getattr(artifact, "artifact_id"), "sha256": getattr(artifact, "sha256"),
                "size": getattr(artifact, "size"), "media_format": getattr(artifact, "media_format"),
                "kind": getattr(artifact, "kind", "file"),
                "mime_type": getattr(artifact, "mime_type", None), "metadata": getattr(artifact, "metadata", {}),
            }
        artifact_id = str(row.get("artifact_id") or f"sha256:{row.get('sha256')}")
        metadata = dict(row.get("metadata") or {})
        kind = str(row.get("kind") or metadata.get("artifact_kind") or ("bundle" if artifact_id.startswith("bundle:") else "file"))
        metadata["artifact_kind"] = kind if kind in {"file", "bundle"} else "file"
        now = int(time.time())
        with self._lock, self._connect() as db:
            if _catalog_epub_guard is not None:
                db.execute("BEGIN IMMEDIATE")
                if _catalog_epub_guard(db) is not True:
                    return None
            db.execute(
                "INSERT INTO artifacts(artifact_id,sha256,size,media_format,mime_type,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(artifact_id) DO UPDATE SET size=excluded.size,"
                "media_format=CASE WHEN ?=1 AND artifacts.sha256=excluded.sha256 "
                "AND artifacts.size=excluded.size "
                "AND artifacts.media_format IN ('epub','kepub','fxl.kepub') "
                "AND excluded.media_format IN ('epub','kepub','fxl.kepub') "
                "THEN artifacts.media_format ELSE excluded.media_format END,"
                "mime_type=COALESCE(excluded.mime_type,artifacts.mime_type),metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (artifact_id, str(row.get("sha256") or ""), int(row.get("size") or 0), str(row.get("media_format") or "unknown"),
                 row.get("mime_type"), self._json_dump(metadata), now, now, int(catalog_epub_name_only is True)),
            )
        return artifact_id

    def artifact_variant_put(self, item: dict[str, Any]) -> str:
        row = dict(item); now = int(time.time())
        source_sha256 = str(row.get("source_sha256") or "")
        transformer = str(row.get("transformer_plugin_id") or "")
        profile = str(row.get("profile_plugin_id") or "")
        fingerprint = str(row.get("options_fingerprint") or "")
        if not source_sha256 or not transformer or not row.get("artifact_id") or not row.get("source_artifact_id"):
            raise ValueError("artifact variant requires source/artifact/transformer")
        variant_id = str(row.get("variant_id") or self._stable_id("variant", source_sha256, transformer, profile, fingerprint))
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO artifact_variants(variant_id,artifact_id,source_artifact_id,source_sha256,variant_kind,transformer_plugin_id,transformer_version,profile_plugin_id,profile_version,options_fingerprint,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(variant_id) DO UPDATE SET artifact_id=excluded.artifact_id,variant_kind=excluded.variant_kind,"
                "transformer_version=excluded.transformer_version,profile_version=excluded.profile_version,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (variant_id, str(row["artifact_id"]), str(row["source_artifact_id"]), source_sha256, str(row.get("variant_kind") or "derived"), transformer,
                 str(row.get("transformer_version") or ""), row.get("profile_plugin_id"), row.get("profile_version"), fingerprint, self._json_dump(row.get("metadata")), now, now),
            )
        return variant_id

    def artifact_variants(self, *, source_artifact_id: str | None = None, artifact_id: str | None = None) -> list[dict[str, Any]]:
        columns = ["variant_id","artifact_id","source_artifact_id","source_sha256","variant_kind","transformer_plugin_id","transformer_version","profile_plugin_id","profile_version","options_fingerprint","metadata_json","created_at","updated_at"]
        where=[]; args=[]
        if source_artifact_id is not None: where.append("source_artifact_id=?"); args.append(source_artifact_id)
        if artifact_id is not None: where.append("artifact_id=?"); args.append(artifact_id)
        sql="SELECT "+",".join(columns)+" FROM artifact_variants"
        if where: sql += " WHERE "+" AND ".join(where)
        sql += " ORDER BY created_at,variant_id"
        with self._lock, self._connect() as db: values=db.execute(sql,tuple(args)).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def review_legacy_derived_variant(
        self, *, identity_id: str, variant_id: str, library_root: Path,
    ):
        """Read-only legacy Converter review; never a migration capability."""
        from .core.derived_legacy_review import review_legacy_derived_variant
        return review_legacy_derived_variant(
            self, identity_id=identity_id, variant_id=variant_id,
            library_root=library_root,
        )

    def artifact_variant_delete(self, variant_id: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM artifact_variants WHERE variant_id=?", (str(variant_id),))

    def artifact_variant_retire_atomic(
        self, *, variant_id: str, artifact_id: str,
        source_artifact_id: str, placement_id: str | None,
        placement_path: str | None,
    ) -> None:
        """Retire one checked derivative and its own placement in ONE commit.

        Caller attests the file bytes and loan/identity scope under its
        acquisition lock. SQLite coordinates are rechecked under BEGIN
        IMMEDIATE, including the complete independent-reference guard; if
        any step fails, both the placement and variant remain in SQLite.
        Physical unlink is intentionally done by the caller AFTER commit.
        """
        if (not all(type(v) is str and v for v in
                    (variant_id, artifact_id, source_artifact_id))
                or artifact_id == source_artifact_id
                or (placement_id is None) != (placement_path is None)
                or (placement_id is not None and (
                    type(placement_id) is not str or not placement_id
                    or type(placement_path) is not str or not placement_path))):
            raise ValueError("variant_retire_scope_invalid")
        from .core.duplicate_maintenance_guard import (
            candidate_has_active_dependencies_in_db,
        )
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            variant = db.execute(
                "SELECT variant_id,source_artifact_id FROM artifact_variants "
                "WHERE artifact_id=?", (artifact_id,),
            ).fetchall()
            if variant != [(variant_id, source_artifact_id)]:
                raise ValueError("variant_retire_changed")
            placements = db.execute(
                "SELECT placement_id,path,identity_id,provider_id,"
                "source_item_id,state,metadata_json FROM placements "
                "WHERE artifact_id=?", (artifact_id,),
            ).fetchall()
            if placement_id is None:
                if placements:
                    raise ValueError("variant_retire_placement_changed")
            else:
                if (len(placements) != 1
                        or placements[0][0:2] != (placement_id, placement_path)):
                    raise ValueError("variant_retire_placement_changed")
                _, path, identity, provider, edition, state, raw = placements[0]
                try:
                    meta = json.loads(raw)
                except (TypeError, ValueError, RecursionError):
                    raise ValueError("variant_retire_provenance_invalid") from None
                if (type(meta) is not dict or meta.get("variant") is not True
                        or meta.get("source_artifact_id") != source_artifact_id
                        or state != "present"
                        or any(type(v) is not str or not v
                               for v in (identity, provider, edition))
                        or candidate_has_active_dependencies_in_db(
                            db, placement_id=placement_id, path=path,
                            removable_variant={
                                "artifact_id": artifact_id,
                                "identity_id": identity,
                                "provider_id": provider,
                                "source_item_id": edition,
                                "source_artifact_id": source_artifact_id,
                            },
                        )):
                    raise ValueError("variant_retire_references_changed")
                db.execute(
                    "DELETE FROM catalog_entries WHERE placement_id=?",
                    (placement_id,),
                )
                if db.execute(
                    "DELETE FROM placements WHERE placement_id=? "
                    "AND path=? AND artifact_id=?",
                    (placement_id, path, artifact_id),
                ).rowcount != 1:
                    raise ValueError("variant_retire_placement_changed")
            if db.execute(
                "DELETE FROM artifact_variants WHERE variant_id=? "
                "AND artifact_id=? AND source_artifact_id=?",
                (variant_id, artifact_id, source_artifact_id),
            ).rowcount != 1:
                raise ValueError("variant_retire_changed")
            for purpose in ("read", "export", "transfer"):
                db.execute(
                    "UPDATE metadata SET value='' WHERE key=? AND value=?",
                    (f"artifact.variant.preferred.{source_artifact_id}.{purpose}",
                     artifact_id),
                )

    def artifact_delete_if_unreferenced(self, artifact_id: str) -> bool:
        # A placement is not the only live reference to content-addressed
        # bytes. An unplaced catalogue notice, acquisition receipt or variant
        # with a *different* source can still refer to this artifact. Deleting
        # the authority record would orphan those links in reconciliation.
        artifact_id = str(artifact_id)
        with self._lock, self._connect() as db:
            for table, column in (
                ("placements", "artifact_id"),
                ("catalog_entries", "artifact_id"),
                ("acquisition_ledger", "artifact_id"),
                ("artifact_variants", "source_artifact_id"),
                ("artifact_variants", "artifact_id"),
                # Historical derived origins survive local variant deletion;
                # their source/child Artifacts must remain addressable.
                ("origin_links", "artifact_id"),
                ("origin_links", "parent_artifact_id"),
            ):
                if db.execute(
                    f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1",
                    (artifact_id,),
                ).fetchone():
                    return False
            db.execute("DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,))
            return True

    def artifact_variant_find(self, *, source_sha256: str, transformer_plugin_id: str, profile_plugin_id: str | None = None, options_fingerprint: str = "") -> dict[str, Any] | None:
        profile = str(profile_plugin_id or "")
        for row in self.artifact_variants():
            if str(row.get("source_sha256") or "") == str(source_sha256) and str(row.get("transformer_plugin_id") or "") == str(transformer_plugin_id) and str(row.get("profile_plugin_id") or "") == profile and str(row.get("options_fingerprint") or "") == str(options_fingerprint or ""):
                return row
        return None

    def placement_retire_duplicate_atomic(
        self, *, placement_id: str, keep_placement_id: str,
        candidate_path: str, kept_path: str, artifact_id: str,
        identity_id: str, provider_id: str, source_item_id: str | None,
    ) -> None:
        """Remove one unreferenced duplicate placement in a single SQLite commit.

        The caller hashes both files before entering this method and performs
        the optional physical unlink only AFTER commit. All SQLite scope and
        dependency checks must be repeated under BEGIN IMMEDIATE: otherwise a
        newly attached catalogue/receipt may be cascaded away between the
        broker's precheck and placement deletion.
        """
        if (not all(type(v) is str and v for v in (
                    placement_id, keep_placement_id, candidate_path, kept_path,
                    artifact_id, identity_id, provider_id,
                ))
                or placement_id == keep_placement_id
                or candidate_path == kept_path
                # A missing edition cannot establish two placements'
                # common ownership even if no entitlement exists today.
                or type(source_item_id) is not str or not source_item_id):
            raise ValueError("duplicate_retire_scope_invalid")
        from .core.duplicate_maintenance_guard import (
            candidate_has_active_dependencies_in_db,
        )
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            coordinates = (
                "SELECT path,artifact_id,identity_id,provider_id,"
                "source_item_id,state FROM placements WHERE placement_id=?"
            )
            row = db.execute(coordinates, (placement_id,)).fetchone()
            kept = db.execute(coordinates, (keep_placement_id,)).fetchone()
            expected = (
                candidate_path, artifact_id, identity_id, provider_id,
                source_item_id, "present",
            )
            expected_keep = (
                kept_path, artifact_id, identity_id, provider_id,
                source_item_id, "present",
            )
            if row != expected or kept != expected_keep:
                raise ValueError("duplicate_retire_scope_changed")
            # The keeper/candidate rows omit the credential and borrower:
            # inspect rights for EVERY provider under the same write lock.
            # Older rights without an identity cannot prove the local owner.
            if db.execute(
                "SELECT 1 FROM entitlements WHERE provider_id=? "
                "AND item_id=? AND identity_id IS NULL LIMIT 1",
                (provider_id, source_item_id),
            ).fetchone():
                raise ValueError("duplicate_retire_unscoped_owner")
            owners = set(db.execute(
                "SELECT credential_id,account_id FROM entitlements "
                "WHERE provider_id=? AND identity_id=? AND item_id=?",
                (provider_id, identity_id, source_item_id),
            ))
            if len(owners) > 1:
                raise ValueError("duplicate_retire_ambiguous_owner")
            if candidate_has_active_dependencies_in_db(
                db, placement_id=placement_id, path=candidate_path,
            ):
                raise ValueError("duplicate_retire_references_changed")
            if db.execute(
                "DELETE FROM placements WHERE placement_id=? AND path=? "
                "AND artifact_id=?",
                (placement_id, candidate_path, artifact_id),
            ).rowcount != 1:
                raise ValueError("duplicate_retire_scope_changed")

    def placement_delete(self, placement_id: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("SAVEPOINT placement_delete")
            try:
                # Only the explicit canonical recovery transaction may remove
                # its pending tombstone after verifying the original inode.
                if db.execute(
                    "SELECT 1 FROM placements WHERE placement_id=? "
                    "AND state='dedup_cleanup_pending'",
                    (str(placement_id),),
                ).fetchone():
                    raise ValueError("dedup_cleanup_pending")
                db.execute("DELETE FROM catalog_entries WHERE placement_id=?", (str(placement_id),))
                db.execute("DELETE FROM placements WHERE placement_id=?", (str(placement_id),))
                db.execute("RELEASE SAVEPOINT placement_delete")
            except Exception:
                db.execute("ROLLBACK TO SAVEPOINT placement_delete"); db.execute("RELEASE SAVEPOINT placement_delete"); raise

    def catalog_entry_update_metadata(self, catalog_entry_id: str, metadata: dict[str, Any]) -> None:
        with self._lock, self._connect() as db:
            db.execute("UPDATE catalog_entries SET metadata_json=?,updated_at=? WHERE catalog_entry_id=?", (self._json_dump(metadata), int(time.time()), str(catalog_entry_id)))

    def placement_get(self, placement_id: str) -> dict[str, Any] | None:
        columns = ["placement_id", "artifact_id", "path", "identity_id", "provider_id", "source_item_id", "state", "last_seen_at", "metadata_json", "created_at", "updated_at"]
        with self._lock, self._connect() as db:
            record = db.execute(
                "SELECT " + ",".join(columns) + " FROM placements WHERE placement_id=?", (placement_id,)
            ).fetchone()
        if not record:
            return None
        row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); return row

    @staticmethod
    def _available_placement_id_in_db(db, path: str, preferred: str) -> str:
        """Allocate a physical occurrence ID inside the caller's write transaction.

        A relocation preserves its Placement ID. The old path can later
        contain a different occurrence (including a surviving hardlink).
        Do not reuse the relocated row's ID or move its references.
        """
        candidate = preferred
        for generation in range(64):
            if db.execute("SELECT 1 FROM placements WHERE placement_id=?",
                          (candidate,)).fetchone() is None:
                return candidate
            candidate = Storage._stable_id("placement", path, "occurrence", generation + 1)
        raise ValueError("placement_id_allocation_exhausted")

    def placement_put(self, item: dict[str, Any]) -> str:
        row = dict(item); now = int(time.time())
        path = str(Path(str(row.get("path") or "")).expanduser().resolve())
        placement_id = str(row.get("placement_id") or self._stable_id("placement", path))
        with self._lock, self._connect() as db:
            # Inserting an already known path must neither transfer its
            # account/provider/edition nor return a non-existent placement ID.
            # Lock the read + upsert against concurrent SQLite writers.
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT placement_id,identity_id,provider_id,source_item_id,state "
                "FROM placements WHERE path=?", (path,),
            ).fetchone()
            if current is not None:
                # A post-placement dedup tombstone is not a materialization.
                # Do not resurrect or overwrite its original inode evidence
                # while an explicit recovery is still pending.
                if current[4] == "dedup_cleanup_pending":
                    raise ValueError("dedup_cleanup_pending")
                for stored, proposed in zip(
                    current[1:4],
                    (row.get("identity_id"), row.get("provider_id"),
                     row.get("source_item_id")),
                ):
                    if stored and proposed and stored != proposed:
                        raise ValueError("placement_scope_conflict")
                placement_id = str(current[0])
            elif not row.get("placement_id"):
                placement_id = self._available_placement_id_in_db(db, path, placement_id)
            db.execute(
                "INSERT INTO placements(placement_id,artifact_id,path,identity_id,provider_id,source_item_id,state,last_seen_at,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET artifact_id=excluded.artifact_id,identity_id=COALESCE(excluded.identity_id,placements.identity_id),"
                "provider_id=COALESCE(excluded.provider_id,placements.provider_id),source_item_id=COALESCE(excluded.source_item_id,placements.source_item_id),"
                "state=excluded.state,last_seen_at=excluded.last_seen_at,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (placement_id, row.get("artifact_id"), path, row.get("identity_id"), row.get("provider_id"), row.get("source_item_id"),
                 str(row.get("state") or "present"), row.get("last_seen_at"), self._json_dump(row.get("metadata")), now, now),
            )
            if str(row.get("state") or "present") == "invalid":
                # A corrupted/unreadable file must not remain presented as a
                # locally available catalogue entry after its placement was
                # invalidated. Keep this transition in the SAME SQLite commit,
                # including when ON CONFLICT(path) selected an existing ID.
                db.execute(
                    "UPDATE catalog_entries SET local_state='invalid',updated_at=? "
                    "WHERE placement_id=(SELECT placement_id FROM placements WHERE path=?)",
                    (now, path),
                )
            # ON CONFLICT(path) keeps the original primary key; callers must
            # receive that actual key rather than their proposed new one.
            canonical = db.execute(
                "SELECT placement_id FROM placements WHERE path=?", (path,),
            ).fetchone()
            return str(canonical[0])

    def placements(self, *, state: str | None = None) -> list[dict[str, Any]]:
        columns = ["placement_id", "artifact_id", "path", "identity_id", "provider_id", "source_item_id", "state", "last_seen_at", "metadata_json", "created_at", "updated_at"]
        sql = "SELECT " + ",".join(columns) + " FROM placements"
        args: tuple[Any, ...] = ()
        if state is not None:
            sql += " WHERE state=?"; args = (state,)
        sql += " ORDER BY path"
        with self._lock, self._connect() as db:
            values = db.execute(sql, args).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out

    def placements_mark_missing(
        self, root: Path, seen_paths: set[str], *, seen_at: int | None = None,
        candidate_placement_ids: set[str] | None = None,
    ) -> int:
        root_resolved = root.expanduser().resolve()
        now = int(seen_at or time.time())
        changed = 0
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT placement_id,path,state FROM placements").fetchall()
            for placement_id, path_text, state in rows:
                # A concurrent acquisition may have created or reactivated
                # this row after the scan started. It is not a valid negative
                # candidate for a snapshot that predates its presence.
                if (candidate_placement_ids is not None
                        and placement_id not in candidate_placement_ids):
                    continue
                try:
                    # Do not resolve the *stored* leaf or its parents here:
                    # a previously indexed book replaced by a symlink could
                    # now point outside the root and incorrectly retain its
                    # old "present" attestation. The scan's verified
                    # seen_paths are physical paths; only lexical membership
                    # of an already stored absolute path is needed.
                    path = Path(str(path_text))
                    if (not path.is_absolute() or ".." in path.parts
                            or path == root_resolved):
                        continue
                    path.relative_to(root_resolved)
                except (OSError, ValueError):
                    continue
                # A pending dedup tombstone is intentionally absent from the
                # indexed library. A scan must never turn its recovery
                # checkpoint into a generic missing placement.
                if (str(path) not in seen_paths
                        and state not in ("missing", "dedup_cleanup_pending")):
                    # The scan's SELECT may predate a concurrent SQLite
                    # tombstone commit. Check state AND path atomically when
                    # writing, and never rewrite a recovery tombstone.
                    updated = db.execute(
                        "UPDATE placements SET state='missing',updated_at=? "
                        "WHERE placement_id=? AND path=? AND state=? "
                        "AND state<>'dedup_cleanup_pending'",
                        (now, placement_id, path_text, state),
                    )
                    if updated.rowcount != 1:
                        continue
                    db.execute(
                        "UPDATE catalog_entries SET local_state='missing',updated_at=? WHERE placement_id=?", (now, placement_id)
                    )
                    changed += 1
        return changed

    def catalog_entry_put(self, item: dict[str, Any]) -> str:
        row = dict(item); now = int(time.time())
        entry_id = str(row.get("catalog_entry_id") or self._stable_id("catalog", row.get("placement_id"), row.get("artifact_id"), row.get("item_id")))
        with self._lock, self._connect() as db:
            # A local catalog entry's ID must not silently move its book to a
            # different physical placement, identity, provider or edition.
            # Explicit relocation/reconciliation use their own reviewed paths.
            # Remote-only entries (without a placement) retain their normal
            # provider-catalog refresh semantics.
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT placement_id,identity_id,provider_id,item_id "
                "FROM catalog_entries WHERE catalog_entry_id=?", (entry_id,),
            ).fetchone()
            if current is not None and current[0]:
                if row.get("placement_id") != current[0]:
                    raise ValueError("catalog_entry_scope_conflict")
                for stored, proposed in zip(
                    current[1:],
                    (row.get("identity_id"), row.get("provider_id"),
                     row.get("item_id")),
                ):
                    if stored and proposed and stored != proposed:
                        raise ValueError("catalog_entry_scope_conflict")
            db.execute(
                "INSERT INTO catalog_entries(catalog_entry_id,artifact_id,placement_id,title,author,media_format,identity_id,provider_id,item_id,local_state,metadata_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(catalog_entry_id) DO UPDATE SET artifact_id=excluded.artifact_id,placement_id=excluded.placement_id,"
                "title=excluded.title,author=COALESCE(excluded.author,catalog_entries.author),media_format=excluded.media_format,identity_id=COALESCE(excluded.identity_id,catalog_entries.identity_id),"
                "provider_id=COALESCE(excluded.provider_id,catalog_entries.provider_id),item_id=COALESCE(excluded.item_id,catalog_entries.item_id),"
                "local_state=excluded.local_state,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at",
                (entry_id, row.get("artifact_id"), row.get("placement_id"), str(row.get("title") or "Sans titre"), row.get("author"),
                 row.get("media_format"), row.get("identity_id"), row.get("provider_id"), row.get("item_id"),
                 str(row.get("local_state") or "local"), self._json_dump(row.get("metadata")), now, now),
            )
        return entry_id

    def catalog_entry_get(self, catalog_entry_id: str) -> dict[str, Any] | None:
        columns = ["catalog_entry_id", "artifact_id", "placement_id", "title", "author", "media_format", "identity_id", "provider_id", "item_id", "local_state", "metadata_json", "created_at", "updated_at"]
        with self._lock, self._connect() as db:
            record = db.execute(
                "SELECT " + ",".join(columns) + " FROM catalog_entries WHERE catalog_entry_id=?",
                (str(catalog_entry_id),),
            ).fetchone()
        if record is None:
            return None
        row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); return row

    def catalog_entries_by_ids(self, catalog_entry_ids: list[str] | tuple[str, ...] | set[str]) -> dict[str, dict[str, Any]]:
        """Fetch a catalogue subset without scanning the complete table."""
        ids = list(dict.fromkeys(str(value) for value in catalog_entry_ids if str(value)))
        if not ids:
            return {}
        columns = ["catalog_entry_id", "artifact_id", "placement_id", "title", "author", "media_format", "identity_id", "provider_id", "item_id", "local_state", "metadata_json", "created_at", "updated_at"]
        records: list[tuple[Any, ...]] = []
        with self._lock, self._connect() as db:
            for offset in range(0, len(ids), 800):
                chunk = ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                records.extend(db.execute(
                    "SELECT " + ",".join(columns) + f" FROM catalog_entries WHERE catalog_entry_id IN ({placeholders})",
                    tuple(chunk),
                ).fetchall())
        out: dict[str, dict[str, Any]] = {}
        for record in records:
            row = dict(zip(columns, record)); row["metadata"] = self._json_load(row.pop("metadata_json")); out[str(row["catalog_entry_id"])] = row
        return out

    def catalog_entries_upsert_many(self, items: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> list[str]:
        """Upsert a catalogue batch in one transaction.

        This mirrors ``catalog_entry_put`` semantics but avoids one SQLite
        transaction per provider result during progressive searches/sync.
        """
        if not items:
            return []
        now = int(time.time())
        rows: list[tuple[Any, ...]] = []
        ids: list[str] = []
        for item in items:
            row = dict(item)
            entry_id = str(row.get("catalog_entry_id") or self._stable_id("catalog", row.get("placement_id"), row.get("artifact_id"), row.get("item_id")))
            ids.append(entry_id)
            rows.append((
                entry_id, row.get("artifact_id"), row.get("placement_id"), str(row.get("title") or "Sans titre"), row.get("author"),
                row.get("media_format"), row.get("identity_id"), row.get("provider_id"), row.get("item_id"),
                str(row.get("local_state") or "local"), self._json_dump(row.get("metadata")), now, now,
            ))
        sql = (
            "INSERT INTO catalog_entries(catalog_entry_id,artifact_id,placement_id,title,author,media_format,identity_id,provider_id,item_id,local_state,metadata_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(catalog_entry_id) DO UPDATE SET artifact_id=excluded.artifact_id,placement_id=excluded.placement_id,"
            "title=excluded.title,author=COALESCE(excluded.author,catalog_entries.author),media_format=excluded.media_format,identity_id=COALESCE(excluded.identity_id,catalog_entries.identity_id),"
            "provider_id=COALESCE(excluded.provider_id,catalog_entries.provider_id),item_id=COALESCE(excluded.item_id,catalog_entries.item_id),"
            "local_state=excluded.local_state,metadata_json=excluded.metadata_json,updated_at=excluded.updated_at"
        )
        with self._lock, self._connect() as db:
            # Batch writes have the same ownership contract as
            # catalog_entry_put. Validate the complete batch before SQL writes
            # so one conflicting local row cannot partially publish others.
            db.execute("BEGIN IMMEDIATE")
            staged: dict[str, tuple[Any, Any, Any, Any]] = {}
            unique_ids = list(dict.fromkeys(ids))
            for offset in range(0, len(unique_ids), 800):
                chunk = unique_ids[offset:offset + 800]
                placeholders = ",".join("?" for _ in chunk)
                for record in db.execute(
                    "SELECT catalog_entry_id,placement_id,identity_id,provider_id,item_id "
                    f"FROM catalog_entries WHERE catalog_entry_id IN ({placeholders}) "
                    "AND placement_id IS NOT NULL", tuple(chunk),
                ):
                    staged[str(record[0])] = tuple(record[1:])
            for raw in rows:
                entry_id = str(raw[0])
                current = staged.get(entry_id)
                proposed = (raw[2], raw[6], raw[7], raw[8])
                if current is not None and current[0]:
                    if proposed[0] != current[0] or any(
                        stored and new and stored != new
                        for stored, new in zip(current[1:], proposed[1:])
                    ):
                        raise ValueError("catalog_entry_scope_conflict")
                # Even repeated IDs within one batch must not transfer the
                # placement introduced by an earlier row of that same batch.
                staged[entry_id] = (
                    proposed[0],
                    proposed[1] or (current[1] if current else None),
                    proposed[2] or (current[2] if current else None),
                    proposed[3] or (current[3] if current else None),
                )
            db.executemany(sql, rows)
        return ids

    def catalog_entries(
        self, *, state: str | None = None, identity_id: str | None = None,
        provider_id: str | None = None, limit: int | None = None,
        placement_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read optional exact scopes before loading/decoding catalogue rows."""
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 100_001):
            raise ValueError("invalid catalogue read limit")
        columns = ["catalog_entry_id", "artifact_id", "placement_id", "title", "author", "media_format", "identity_id", "provider_id", "item_id", "local_state", "metadata_json", "created_at", "updated_at"]
        sql = "SELECT " + ",".join(columns) + " FROM catalog_entries"
        conditions = []
        args: list[Any] = []
        for column, value in (
            ("local_state", state), ("identity_id", identity_id), ("provider_id", provider_id),
            ("placement_id", placement_id),
        ):
            if value is not None:
                if type(value) is not str:
                    raise ValueError("invalid catalogue scope")
                conditions.append(column + "=?")
                args.append(value)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY title COLLATE NOCASE, catalog_entry_id"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock, self._connect() as db:
            values = db.execute(sql, args).fetchall()
        out=[]
        for record in values:
            row=dict(zip(columns,record)); row["metadata"]=self._json_load(row.pop("metadata_json")); out.append(row)
        return out
