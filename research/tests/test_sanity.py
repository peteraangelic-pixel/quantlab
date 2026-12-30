"""Testy dashboardu sanity: pokrycie/spread, luki, dryf zegara, kody wyjścia.

Wszystkie dane syntetyczne — zaszyte wartości pozwalają sprawdzić, że
raporty i detektory problemów zwracają dokładnie to, co powinny."""

import polars as pl

from quantlab_research.sanity import (
    GAP_WARN_S,
    clock_drift_ms_per_hour,
    clock_report,
    coverage_report,
    find_issues,
    load_ticks,
    main,
    orphan_issues,
)

H = 3_600_000  # ms w godzinie


def _ticks(rows: list[dict]) -> pl.DataFrame:
    """Buduje DataFrame ticków z pełnym schematem (brakujące pola = domyślne)."""
    base = {
        "recv_ts_ms": 0,
        "event_ts_ms": 0,
        "symbol": "XAUUSD",
        "symbol_id": 1,
        "bid_raw": 0,
        "ask_raw": 0,
        "bid": 100.0,
        "ask": 100.2,
        "bid_vol": None,
        "ask_vol": None,
        "seq": 0,
        "src": "test",
    }
    return pl.DataFrame([{**base, **r} for r in rows])


def test_coverage_liczy_ticki_i_spread():
    df = _ticks(
        [
            {"recv_ts_ms": 1000, "bid": 100.0, "ask": 100.2},
            {"recv_ts_ms": 2000, "bid": 100.0, "ask": 100.4},
            {"recv_ts_ms": 3000, "bid": 100.0, "ask": 100.6},
        ]
    )
    cov = coverage_report(df)
    r = cov.row(0, named=True)
    assert r["n_ticks"] == 3
    # spready: 0.2, 0.4, 0.6 -> mediana 0.4
    assert abs(r["spread_median"] - 0.4) < 1e-9


def test_coverage_wykrywa_duza_luke():
    df = _ticks(
        [
            {"recv_ts_ms": 0},
            {"recv_ts_ms": 60_000},  # luka 60 s
            {"recv_ts_ms": 61_000},
        ]
    )
    cov = coverage_report(df)
    r = cov.row(0, named=True)
    assert abs(r["max_gap_s"] - 60.0) < 1e-9
    assert r["n_gaps_over_warn"] == 1


def test_issue_dla_luki_przy_otwartym_rynku():
    df = _ticks([{"recv_ts_ms": 0}, {"recv_ts_ms": 45_000}])  # 45 s > GAP_WARN
    cov = coverage_report(df)
    clock = clock_report(df)
    issues = find_issues(cov, clock)
    assert any(i.scope == "XAUUSD" and "luka" in i.message for i in issues)


def test_dluga_przerwa_weekendowa_nie_jest_flagowana():
    # 2 h przerwy > WEEKEND_GAP_S -> spodziewane zamknięcie rynku, bez ostrzeżenia
    df = _ticks([{"recv_ts_ms": 0}, {"recv_ts_ms": 2 * H}])
    issues = find_issues(coverage_report(df), clock_report(df))
    assert not any("luka" in i.message for i in issues)


def test_ujemny_spread_to_blad():
    df = _ticks(
        [
            {"recv_ts_ms": 1000, "bid": 100.5, "ask": 100.0},
            {"recv_ts_ms": 2000, "bid": 100.5, "ask": 100.0},
        ]
    )
    issues = find_issues(coverage_report(df), clock_report(df))
    assert any(i.severity == "error" for i in issues)


def test_dryf_zegara_liniowy():
    # offset rośnie o 90 ms co godzinę: -0, -90, -180, ... przez 6 h
    rows = []
    for h in range(6):
        recv = h * H + 1000
        # recv - event = -90*h  => event = recv + 90*h
        rows.append({"recv_ts_ms": recv, "event_ts_ms": recv + 90 * h})
    clock = clock_report(_ticks(rows))
    drift = clock_drift_ms_per_hour(clock)
    assert drift is not None
    assert abs(drift - (-90.0)) < 1e-6


def test_dryf_wyzwala_ostrzezenie_zegara():
    rows = []
    for h in range(6):
        recv = h * H + 1000
        rows.append({"recv_ts_ms": recv, "event_ts_ms": recv + 90 * h})
    df = _ticks(rows)
    issues = find_issues(coverage_report(df), clock_report(df))
    assert any(i.scope == "clock" and "dryf" in i.message for i in issues)


def test_symbol_zamrozony_flagowany():
    # XAUUSD płynie przez 6 h; XTIUSD ma 1 tick na starcie i milczy (>4 h stale).
    rows = []
    for h in range(6):
        for k in range(50):
            rows.append(
                {"recv_ts_ms": h * H + k * 1000, "symbol": "XAUUSD"}
            )
    rows.append({"recv_ts_ms": 0, "symbol": "XTIUSD"})
    df = _ticks(rows)
    issues = find_issues(coverage_report(df), clock_report(df))
    assert any(i.scope == "XTIUSD" and "zamrożony" in i.message for i in issues)
    assert not any(i.scope == "XAUUSD" and "zamrożony" in i.message for i in issues)


def test_dzienna_przerwa_zlota_nie_jest_zamrozeniem():
    # XAUUSD kończy 1 h przed resztą (dzienna przerwa metali) — NIE flagujemy.
    rows = []
    for h in range(3):
        for k in range(50):
            rows.append({"recv_ts_ms": h * H + k * 1000, "symbol": "EURUSD"})
    # XAUUSD urywa się godzinę przed końcem EURUSD
    for k in range(50):
        rows.append({"recv_ts_ms": 1 * H + k * 1000, "symbol": "XAUUSD"})
    df = _ticks(rows)
    issues = find_issues(coverage_report(df), clock_report(df))
    assert not any(i.scope == "XAUUSD" and "zamrożony" in i.message for i in issues)


def test_symbol_ubogi_flagowany():
    rows = [{"recv_ts_ms": k * 1000, "symbol": "XAUUSD"} for k in range(300)]
    rows.append({"recv_ts_ms": 1000, "symbol": "XTIUSD"})  # 1 vs 300
    df = _ticks(rows)
    issues = find_issues(coverage_report(df), clock_report(df))
    assert any(i.scope == "XTIUSD" and "brak danych" in i.message for i in issues)


def test_load_ticks_brak_plikow(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        load_ticks(tmp_path)


def test_load_ticks_czyta_parquet(tmp_path):
    df = _ticks([{"recv_ts_ms": 5}, {"recv_ts_ms": 1}])
    df.write_parquet(tmp_path / "ticks-20260101-00-1.parquet")
    loaded = load_ticks(tmp_path)
    # posortowane rosnąco po recv_ts_ms
    assert loaded["recv_ts_ms"].to_list() == [1, 5]


def test_main_kod_wyjscia_czysto(tmp_path):
    df = _ticks(
        [
            {"recv_ts_ms": 1000, "event_ts_ms": 1000, "bid": 100.0, "ask": 100.2},
            {"recv_ts_ms": 2000, "event_ts_ms": 2000, "bid": 100.0, "ask": 100.2},
        ]
    )
    df.write_parquet(tmp_path / "ticks-20260101-00-1.parquet")
    assert main([str(tmp_path)]) == 0


def test_osierocone_partial_flagowane(tmp_path):
    """Ubita sesja recordera zostawia .partial.orphan — sanity ma to widzieć,
    bo w pokryciu strata jest niewidoczna (kolejna sesja domyka tę godzinę)."""
    df = _ticks(
        [
            {"recv_ts_ms": 1000, "event_ts_ms": 1000, "bid": 100.0, "ask": 100.2},
            {"recv_ts_ms": 2000, "event_ts_ms": 2000, "bid": 100.0, "ask": 100.2},
        ]
    )
    df.write_parquet(tmp_path / "ticks-20260101-00-1-0001.parquet")
    assert main([str(tmp_path)]) == 0  # czysto, dopóki nie ma sierot

    (tmp_path / "ticks-20260101-00-9-0003.parquet.partial.orphan").write_bytes(b"PAR1")
    issues = orphan_issues(tmp_path)
    assert len(issues) == 1 and issues[0].scope == "recorder"
    assert main([str(tmp_path)]) == 1  # ostrzeżenie podnosi kod wyjścia


def test_main_kod_wyjscia_blad(tmp_path):
    df = _ticks(
        [
            {"recv_ts_ms": 1000, "bid": 100.5, "ask": 100.0},
            {"recv_ts_ms": 2000, "bid": 100.5, "ask": 100.0},
        ]
    )
    df.write_parquet(tmp_path / "ticks-20260101-00-1.parquet")
    assert main([str(tmp_path)]) == 2
