from trace_report import build_report, parse_trace_lines


def sample_lines():
    return [
        "INFO TRACE recommendations performance books=1000 queries=8 providers=2 snapshot_ms=812.000 snapshot_cached=false profile_ms=19.000 providers_ms=1.000 catalog_ms=120.000 rank_ms=35.000 total_ms=990.000 cancelled=false",
        "INFO TRACE recommendations ui books=1000 results=120 apply_ms=12.000 total_ui_ms=1010.000",
        "INFO TRACE recommendations performance books=1000 queries=8 providers=2 snapshot_ms=0.020 snapshot_cached=true profile_ms=18.000 providers_ms=1.000 catalog_ms=115.000 rank_ms=34.000 total_ms=180.000 cancelled=false",
        "INFO TRACE recommendations ui books=1000 results=120 apply_ms=11.000 total_ui_ms=195.000",
        "INFO TRACE recommendations performance books=1000 queries=8 providers=2 snapshot_ms=0.015 snapshot_cached=true profile_ms=18.000 providers_ms=1.000 catalog_ms=116.000 rank_ms=33.000 total_ms=181.000 cancelled=false",
        "INFO TRACE recommendations ui books=1000 results=120 apply_ms=10.000 total_ui_ms=196.000",
    ]


def test_parse_trace_lines_extracts_typed_values():
    rows = parse_trace_lines(sample_lines())

    assert len(rows) == 6
    assert rows[0].kind == "performance"
    assert rows[0].values["books"] == 1000
    assert rows[0].values["snapshot_cached"] is False
    assert rows[0].values["snapshot_ms"] == 812.0


def test_build_report_summarizes_warm_cache_and_ui_timings():
    report = build_report(parse_trace_lines(sample_lines()))

    assert "refreshes=3 ui=3" in report
    assert "snapshot_cache: cached=2 uncached=1" in report
    assert "snapshot chaud/froid: 812.000 ms → 0.018 ms" in report
    assert "total UI:" in report
    assert "OK: après l'amorçage" in report


def test_report_flags_repeated_uncached_snapshots():
    lines = [
        f"TRACE recommendations performance books=1000 queries=8 providers=1 snapshot_ms={value} snapshot_cached=false profile_ms=1 providers_ms=1 catalog_ms=1 rank_ms=1 total_ms=10 cancelled=false"
        for value in (800, 700, 750)
    ]

    report = build_report(parse_trace_lines(lines))

    assert "ATTENTION: plusieurs snapshots non cachés" in report


def test_parser_ignores_unrelated_log_lines():
    assert parse_trace_lines(["INFO startup ok", "TRACE autre chose"]) == []


def test_documentary_policy_is_not_a_legacy_cache_miss():
    lines = [
        f"TRACE recommendations performance snapshot_ms={value} snapshot_cached=false "
        "snapshot_policy=documentary_fresh cancelled=false"
        for value in range(1, 21)
    ]
    lines.extend([
        "TRACE recommendations performance snapshot_ms=100 snapshot_cached=false snapshot_policy=legacy_cache",
        "TRACE recommendations performance snapshot_ms=1 snapshot_cached=true snapshot_policy=legacy_cache",
        "TRACE recommendations performance snapshot_ms=2 snapshot_cached=true snapshot_policy=legacy_cache",
        "TRACE recommendations performance snapshot_ms=50 snapshot_cached=false snapshot_policy=legacy_direct",
    ])
    report = build_report(parse_trace_lines(lines))
    assert "documentary_fresh=20 legacy_direct=1 legacy_cache_or_historical=3 unknown=0" in report
    assert "snapshot documentaire frais: médiane=10.500 ms min=1.000 max=20.000 n=20 p50=10.000 ms p95=19.000 ms" in report
    assert "snapshot chaud/froid: 100.000 ms → 1.500 ms" in report
    assert "ATTENTION" not in report
    assert "OK: après l'amorçage" in report


def test_dispatch_counts_have_independent_coverage_and_no_http_inference():
    rows = parse_trace_lines([
        "TRACE recommendations catalogue-dispatch broker_search_calls=3 known_notice_calls=3 cached_batches=5 noncached_batches=2 legacy_observed_calls=0",
        "TRACE recommendations performance snapshot_ms=1 snapshot_cached=false cancelled=true",
        "TRACE recommendations catalogue-dispatch broker_search_calls=2 known_notice_calls=2 cached_batches=0 noncached_batches=0 legacy_observed_calls=2",
        "TRACE recommendations catalogue-dispatch broker_search_calls=true known_notice_calls=-1 cached_batches=nan noncached_batches=1",
    ])
    report = build_report(rows)
    assert "catalogue-dispatch: records=3 (appels broker, pas HTTP)" in report
    assert "broker_search_calls=5 coverage=2/3" in report
    assert "known_notice_calls=5 coverage=2/3" in report
    assert "cached_batches=5 coverage=2/3" in report
    assert "noncached_batches=3 coverage=3/3" in report
    assert "legacy_observed_calls=2 coverage=2/3" in report
    assert "HTTP effectifs: non mesurés" in report
    assert "annulés=1 non annulés=0" in report


def test_invalid_or_missing_durations_are_not_counted_as_samples():
    report = build_report(parse_trace_lines([
        f"TRACE recommendations performance snapshot_ms={value} snapshot_cached=false"
        for value in ("nan", "inf", "-1", "true", "3", "7")
    ]))
    assert "snapshot: médiane=5.000 ms min=3.000 max=7.000 n=2 p50=3.000 ms p95=7.000 ms" in report
    assert "catalogue-dispatch: non observé" in report
