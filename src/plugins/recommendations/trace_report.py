from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import math
import statistics
import sys


TRACE_MARKERS = (
    "TRACE recommendations performance ",
    "TRACE recommendations ui ",
    "TRACE recommendations library-snapshot ",
    "TRACE recommendations catalogue-dispatch ",
)


@dataclass(frozen=True)
class TraceRecord:
    kind: str
    values: dict[str, object]


def _coerce(value: str) -> object:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def parse_trace_lines(lines: Iterable[str]) -> list[TraceRecord]:
    records: list[TraceRecord] = []
    for raw in lines:
        line = str(raw).strip()
        marker = next((candidate for candidate in TRACE_MARKERS if candidate in line), None)
        if marker is None:
            continue
        payload = line.split(marker, 1)[1].strip()
        kind = marker.removeprefix("TRACE recommendations ").strip()
        values: dict[str, object] = {}
        for token in payload.split():
            if "=" not in token:
                continue
            key, value = token.split("=", 1)
            if key:
                values[key] = _coerce(value)
        records.append(TraceRecord(kind=kind, values=values))
    return records


def _numbers(records: Iterable[TraceRecord], key: str) -> list[float]:
    out: list[float] = []
    for record in records:
        value = record.values.get(key)
        if isinstance(value, bool):
            continue
        if type(value) in (int, float):
            try:
                number = float(value)
            except OverflowError:
                continue
            if math.isfinite(number) and number >= 0:
                out.append(number)
    return out


def _format_stats(label: str, values: list[float]) -> str | None:
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    p50 = ordered[math.ceil(0.50 * n) - 1]
    p95 = ordered[math.ceil(0.95 * n) - 1]
    return (
        f"{label}: médiane={statistics.median(values):.3f} ms "
        f"min={ordered[0]:.3f} max={ordered[-1]:.3f} "
        f"n={n} p50={p50:.3f} ms p95={p95:.3f} ms"
    )


def _dispatch_summary(rows: list[TraceRecord]) -> list[str]:
    if not rows:
        return ["catalogue-dispatch: non observé"]
    lines = [f"catalogue-dispatch: records={len(rows)} (appels broker, pas HTTP)"]
    for key in ("broker_search_calls", "known_notice_calls", "cached_batches",
                "noncached_batches", "legacy_observed_calls"):
        values = [row.values.get(key) for row in rows]
        valid = [value for value in values if type(value) is int and value >= 0]
        if valid:
            lines.append(f"{key}={sum(valid)} coverage={len(valid)}/{len(rows)}")
        else:
            lines.append(f"{key}=non observé coverage=0/{len(rows)}")
    return lines


def build_report(records: Iterable[TraceRecord]) -> str:
    rows = list(records)
    performance = [row for row in rows if row.kind == "performance"]
    ui = [row for row in rows if row.kind == "ui"]
    snapshots = [row for row in rows if row.kind == "library-snapshot"]
    dispatch = [row for row in rows if row.kind == "catalogue-dispatch"]
    # Do not match separate events by position or time: concurrent workers
    # can interleave them. The policy belongs to the performance event.
    documentary = [row for row in performance
                   if row.values.get("snapshot_policy") == "documentary_fresh"]
    direct = [row for row in performance
              if row.values.get("snapshot_policy") == "legacy_direct"]
    legacy = [row for row in performance
              if row.values.get("snapshot_policy") in (None, "legacy_cache")]
    unknown = len(performance) - len(documentary) - len(direct) - len(legacy)
    legacy_cached = [row for row in legacy if row.values.get("snapshot_cached") is True]
    legacy_uncached = [row for row in legacy if row.values.get("snapshot_cached") is False]

    cached = sum(row.values.get("snapshot_cached") is True for row in performance)
    uncached = sum(row.values.get("snapshot_cached") is False for row in performance)

    lines = [
        f"refreshes={len(performance)} ui={len(ui)} snapshots={len(snapshots)}",
        f"snapshot_cache: cached={cached} uncached={uncached}",
        f"snapshot_policy: documentary_fresh={len(documentary)} "
        f"legacy_direct={len(direct)} legacy_cache_or_historical={len(legacy)} unknown={unknown}",
        f"calculs: annulés={sum(row.values.get('cancelled') is True for row in performance)} "
        f"non annulés={sum(row.values.get('cancelled') is False for row in performance)}",
    ]
    for label, key, source in (
        ("snapshot", "snapshot_ms", performance),
        ("snapshot documentaire frais", "snapshot_ms", documentary),
        ("snapshot direct historique", "snapshot_ms", direct),
        ("snapshot cache historique froid", "snapshot_ms", legacy_uncached),
        ("snapshot cache historique chaud", "snapshot_ms", legacy_cached),
        ("profil", "profile_ms", performance),
        ("catalogues", "providers_ms", performance),
        ("recherche", "catalog_ms", performance),
        ("classement", "rank_ms", performance),
        ("total calcul", "total_ms", performance),
        ("application UI", "apply_ms", ui),
        ("total UI", "total_ui_ms", ui),
    ):
        formatted = _format_stats(label, _numbers(source, key))
        if formatted:
            lines.append(formatted)

    uncached_snapshot = _numbers(legacy_uncached, "snapshot_ms")
    cached_snapshot = _numbers(legacy_cached, "snapshot_ms")
    if uncached_snapshot and cached_snapshot:
        lines.append(
            "snapshot chaud/froid: "
            f"{statistics.median(uncached_snapshot):.3f} ms → "
            f"{statistics.median(cached_snapshot):.3f} ms"
        )

    if len(legacy_uncached) + len(legacy_cached) >= 3:
        if len(legacy_uncached) > 1:
            lines.append(
                "ATTENTION: plusieurs snapshots non cachés sur des relances historiques; "
                "vérifier les invalidations explicites et notifications identity_overview "
                "avant de conclure à une anomalie."
            )
        elif len(legacy_cached) >= 2:
            lines.append("OK: après l'amorçage, les relances observées réutilisent le snapshot.")
    lines.extend(_dispatch_summary(dispatch))
    lines.append("HTTP effectifs: non mesurés par ces traces")
    return "\n".join(lines)


def _read_lines(path: str) -> Iterable[str]:
    if path == "-":
        return sys.stdin
    return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Résume les traces de performance et dispatches de Recommendations."
    )
    parser.add_argument(
        "log",
        nargs="?",
        default="-",
        help="fichier de log à analyser, ou - pour stdin",
    )
    args = parser.parse_args(argv)
    records = parse_trace_lines(_read_lines(args.log))
    if not records:
        print("Aucune trace Recommendations reconnue.", file=sys.stderr)
        return 2
    print(build_report(records))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
