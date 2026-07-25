"""Odtworzenie reguly wejscia Smart_Trade_H4 z jego wlasnych transakcji.

Pytanie: czy da sie zbudowac PRZEJRZYSTA regule, ktora wchodzi tam, gdzie
wchodzil zaszyfrowany bot? (Regula jest deterministyczna i lokalna: manifest
nie ma AccessRights, backtesty sa powtarzalne offline.)

Co ta wersja robi inaczej niz `entry_mining.py` (v1, 2026-07-21):

1. **Cenzurowana przestrzen negatywna.** Bot z MaxOpenPositions=2 nie MOGL
   wejsc, gdy oba sloty byly zajete — "brak wejscia" w takim momencie nie jest
   jego decyzja "nie". Uczenie na niecenzurowanych negatywach uczy modelu
   zajetosci slotow (trywialnej i bezuzytecznej), nie reguly wejscia. Kazdy
   bar kandydacki jest wiec etykietowany per KONFIGURACJA, z jej wlasnym
   MaxOpenPositions i jej wlasnymi oknami zajetosci.
2. **Wiele konfiguracji naraz.** Kazdy plik `parameters.cbotset` ma inny
   PipFall/MinSMC/BarsLookUp, a wiec inny prog tej samej reguly. Wspolne
   uczenie na roznych progach oddziela KSZTALT reguly od jej progu.
3. **Referencje zgodne z tym, co bot widzial w czasie rzeczywistym.** Bar
   ZAMKNIETY (searchsorted po czasie zamkniecia — lekcja look-aheadu z
   2026-07-22) oraz BIEGNACE ekstremum bara formujacego sie (to dla bota
   legalne: `Bars.LowPrices.LastValue` w cTrader jest biegnacym minimum).
   Zadna cecha nie zaglada za czas `t`.

Zmierzone PRZED budowa modelu (sondy w opisie PR, wpis w experiments.jsonl):

- hipoteza "PipFall = poziom pod dolkiem 4H" — ODRZUCONA. Rozklad odleglosci
  ceny wejscia od dolka N zamknietych barow 4H jest szeroki (p10..p90 rzedu
  3 ATR) i NIE przesuwa sie razem z parametrem PipFall miedzy konfiguracjami
  (-69, -81, -85, -99, +10). Gdyby to byl poziom, przesuwalby sie.
- wejscia siedza blisko BIEGNACEGO ekstremum bara 4H (mediana 0.0-0.3 ATR),
  ale czestosc bazowa takiego momentu to ~50% wszystkich barow M5 — sam
  wyzwalacz "kup przy lokalnym dolku" nie niesie prawie zadnej informacji.
  Cala selektywnosc siedzi w filtrze (MinSMC): przepuszcza 0.1-2% kandydatow.

Stad ten modul: skoro filtr robi cala robote, mierzymy go uczeniem nadzorowanym
i sprawdzamy na NIEOGLADANYM okresie, ile wejsc bota odtwarza.

CLI:
    python -m quantlab_research.smc_reverse <kat_barow> [--train 2025] [--test 2026]
        [--out raport.json]

`kat_barow` zawiera XAUUSD_m5/h1/h4/d1.parquet (bary zbudowane z tikow).
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

CBOTY = "C:/Users/Vizua/quantlab/cboty"

#: Konfiguracje z backtestami na danych, ktore mamy w cache'u tikowym
#: (2022, 2025, 2026). Kazda ma wlasne parametry — o to chodzi.
CONFIGS: list[tuple[str, str, str | None]] = [
    ("2022t1", f"{CBOTY}/Tests/2022/test1", None),
    ("2022t2", f"{CBOTY}/Tests/2022/test2", None),
    ("2022t3", f"{CBOTY}/Tests/2022/test3", None),
    ("2022t4", f"{CBOTY}/Tests/2022/test4", None),
    ("2022t7", f"{CBOTY}/Tests/2022/test7", None),
    ("Test1_25", f"{CBOTY}/Tests/Test1 kwi-gru25", None),
    ("Test6_25", f"{CBOTY}/Tests/Test6 sty-gry25", None),
    ("Best1", f"{CBOTY}/Best1", None),
    ("Best2", f"{CBOTY}/Best2", None),
    ("Best3", f"{CBOTY}/Best3", None),
    ("STH4tick_25", CBOTY, "Smart_Trade_H4_tick_"),
    ("STM5tick_25", CBOTY, "Smart_Trade_M5_tick_best_"),
    ("Test2_26", f"{CBOTY}/Tests/Test2 sty-gru26", None),
    ("Test3_26", f"{CBOTY}/Tests/Test3 sty-gru26", None),
    ("Test4_26", f"{CBOTY}/Tests/Test4 sty-gru26", None),
    ("Test5_26", f"{CBOTY}/Tests/Test5-M5-sty-gry26", None),
    ("STH4_26", CBOTY, "Smart_Trade_H4"),
]


@dataclass
class ConfigRun:
    """Jeden backtest bota: parametry + jego wejscia i okna zajetosci."""

    name: str
    params: dict
    entries: list[dict] = field(default_factory=list)
    #: (t_open_ms, t_close_ms) kazdej pozycji — do cenzurowania negatywow
    spans: list[tuple[int, int]] = field(default_factory=list)

    @property
    def max_open(self) -> int:
        return int(self.params.get("MaxOpenPositions", 1))


def load_config(folder: str, prefix: str | None, name: str) -> ConfigRun | None:
    """Wczytuje events.json + parameters.cbotset jednego backtestu."""
    ev_p = os.path.join(folder, f"{prefix or ''}events.json")
    pr_p = os.path.join(folder, f"{prefix or ''}parameters.cbotset")
    if not (os.path.exists(ev_p) and os.path.exists(pr_p)):
        return None
    params = json.load(open(pr_p, encoding="utf-8"))["Parameters"]
    ev = json.load(open(ev_p, encoding="utf-8"))
    by_pos: dict = {}
    for e in ev:
        by_pos.setdefault(e["positionId"], []).append(e)
    entries, spans = [], []
    for evs in by_pos.values():
        evs.sort(key=lambda x: x["serial"])
        op = next((x for x in evs if x.get("entryPrice") and "Utw" in x["event"]), None)
        cl = next((x for x in evs if x.get("closePrice") is not None), None)
        if op is None:
            continue
        entries.append(
            {"t_ms": op["time"], "side": 1 if op["type"] == "Buy" else -1, "px": op["entryPrice"]}
        )
        spans.append((op["time"], cl["time"] if cl else op["time"]))
    entries.sort(key=lambda x: x["t_ms"])
    return ConfigRun(name=name, params=params, entries=entries, spans=spans)


def load_all_configs() -> list[ConfigRun]:
    out = []
    for name, folder, prefix in CONFIGS:
        c = load_config(folder, prefix, name)
        if c is not None and c.entries:
            out.append(c)
    return out


def open_count_at(spans: list[tuple[int, int]], t_ms: int) -> int:
    """Ile pozycji konfiguracji bylo otwartych w chwili t_ms."""
    return sum(1 for a, b in spans if a <= t_ms < b)


# ------------------------------- bary i cechy --------------------------------


class Bars:
    """Bary M5/H1/H4/D1 + indeksy czasu ZAMKNIECIA (nigdy otwarcia)."""

    def __init__(self, bars_dir: str, symbol: str = "XAUUSD"):
        self.tf = {}
        for tf, dur in (("m5", "5min"), ("h1", "1h"), ("h4", "4h"), ("d1", "1D")):
            b = pd.read_parquet(os.path.join(bars_dir, f"{symbol}_{tf}.parquet"))
            idx = b.index.values.astype("datetime64[ns]")
            self.tf[tf] = {
                "open_t": idx,
                "close_t": (b.index + pd.Timedelta(dur)).values.astype("datetime64[ns]"),
                "o": b["open"].to_numpy(),
                "h": b["high"].to_numpy(),
                "l": b["low"].to_numpy(),
                "c": b["close"].to_numpy(),
            }
        h1 = self.tf["h1"]
        prev_c = np.concatenate([[np.nan], h1["c"][:-1]])
        tr = np.maximum(
            h1["h"] - h1["l"],
            np.maximum(np.abs(h1["h"] - prev_c), np.abs(h1["l"] - prev_c)),
        )
        self.atr1 = pd.Series(tr).ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
        self.atr1_med = pd.Series(self.atr1).rolling(500, min_periods=50).median().to_numpy()

    def last_closed(self, tf: str, t: np.datetime64) -> int:
        """Indeks ostatniego bara ZAMKNIETEGO przed/o czasie t (-1 = brak).

        `side="right"` jest tu istotne: bar zamkniety dokladnie o `t` jest juz
        wiadomy. Odwrotnosc tego blednego indeksu byla zrodlem look-aheadu
        naprawionego 2026-07-22.
        """
        return int(np.searchsorted(self.tf[tf]["close_t"], t, side="right")) - 1

    def forming(self, tf: str, t: np.datetime64) -> int:
        """Indeks bara FORMUJACEGO sie w chwili t (-1 = brak)."""
        return int(np.searchsorted(self.tf[tf]["open_t"], t, side="right")) - 1


def running_extreme(bars: Bars, tf: str, t: np.datetime64) -> tuple[float, float, int]:
    """Biegnace (min, max) bara `tf` formujacego sie w chwili t, liczone z
    barow M5 do t wlacznie — to widzi bot w czasie rzeczywistym.

    Zwraca (low, high, minuty_od_ekstremum_min_lub_max_blizszego_ceny)."""
    j = bars.forming(tf, t)
    m5 = bars.tf["m5"]
    i5 = bars.last_closed("m5", t)
    if j < 0 or i5 < 0:
        return np.nan, np.nan, -1
    start = int(np.searchsorted(m5["close_t"], bars.tf[tf]["open_t"][j], side="right"))
    if i5 < start:
        return np.nan, np.nan, -1
    lo_seg, hi_seg = m5["l"][start : i5 + 1], m5["h"][start : i5 + 1]
    ilo = start + int(np.argmin(lo_seg))
    ihi = start + int(np.argmax(hi_seg))
    return float(lo_seg.min()), float(hi_seg.max()), (i5 - min(ilo, ihi)) * 5


#: Nazwy cech w kolejnosci zwracanej przez `features_at`.
FEATURES = [
    "pos_run4",      # pozycja ceny w biegnacym zakresie bara 4H (0=dolek)
    "pos_h4c",       # pozycja w ostatnim ZAMKNIETYM barze 4H
    "pos_d1c",       # pozycja w ostatnim ZAMKNIETYM barze D1
    "d_run_lo_atr",  # (cena - biegnacy dolek 4H) / ATR
    "d_run_hi_atr",  # (biegnacy szczyt 4H - cena) / ATR
    "d_h4c_lo_atr",
    "d_h4c_hi_atr",
    "atr_ratio",     # ATR1 / mediana krocząca ATR1
    "mom_h1_atr",    # zwrot ostatniego zamknietego H1 w ATR
    "mom_m5_12",     # zwrot 12 zamknietych barow M5 w ATR
    "d1_dir",        # kierunek ostatniego ZAMKNIETEGO dnia (-1/0/+1)
    "sweep_lo",      # biegnacy bar 4H zszedl pod dolek poprzedniego i wrocil
    "sweep_hi",
    "hour",
    "dow",
]


def features_at(bars: Bars, t: np.datetime64, price: float) -> np.ndarray | None:
    """Wektor cech w chwili t. WYLACZNIE dane dostepne bez zagladania w przod."""
    k = bars.last_closed("h1", t)
    j4 = bars.last_closed("h4", t)
    jd = bars.last_closed("d1", t)
    i5 = bars.last_closed("m5", t)
    if k < 20 or j4 < 2 or jd < 2 or i5 < 12:
        return None
    a = bars.atr1[k]
    if not np.isfinite(a) or a <= 0:
        return None
    run_lo, run_hi, _ = running_extreme(bars, "h4", t)
    if not np.isfinite(run_lo):
        return None
    h4, d1, m5, h1 = bars.tf["h4"], bars.tf["d1"], bars.tf["m5"], bars.tf["h1"]
    rng_run = max(run_hi - run_lo, 1e-9)
    rng_h4 = max(h4["h"][j4] - h4["l"][j4], 1e-9)
    rng_d1 = max(d1["h"][jd] - d1["l"][jd], 1e-9)
    med = bars.atr1_med[k]
    ts = pd.Timestamp(t)
    return np.array(
        [
            (price - run_lo) / rng_run,
            (price - h4["l"][j4]) / rng_h4,
            (price - d1["l"][jd]) / rng_d1,
            (price - run_lo) / a,
            (run_hi - price) / a,
            (price - h4["l"][j4]) / a,
            (h4["h"][j4] - price) / a,
            a / med if np.isfinite(med) and med > 0 else 1.0,
            (h1["c"][k] - h1["o"][k]) / a,
            (m5["c"][i5] - m5["c"][i5 - 12]) / a,
            float(np.sign(d1["c"][jd] - d1["o"][jd])),
            float(run_lo < h4["l"][j4] and price > h4["l"][j4]),
            float(run_hi > h4["h"][j4] and price < h4["h"][j4]),
            float(ts.hour),
            float(ts.dayofweek),
        ],
        dtype=float,
    )


# ------------------------------ zbior uczacy ---------------------------------


def build_dataset(
    bars: Bars,
    configs: list[ConfigRun],
    years: set[int],
    neg_every: int = 12,
    seed: int = 0,
    only_configs: set[str] | None = None,
) -> pd.DataFrame:
    """Buduje zbior (cechy, etykieta) na siatce M5.

    Pozytyw: bar M5, w ktorym konfiguracja OTWORZYLA pozycje (etykieta = strona).
    Negatyw: bar M5, w ktorym ta sama konfiguracja miala WOLNY SLOT i nie
    weszla (co `neg_every`-ty bar, zeby zbior nie eksplodowal).

    Cenzura slotow jest kluczowa: bez niej model uczy sie "bot nie wchodzi,
    gdy ma otwarte pozycje" — prawdy o limicie, nie o regule.
    """
    rng = np.random.default_rng(seed)
    m5 = bars.tf["m5"]
    m5_ts = m5["close_t"]
    m5_year = pd.DatetimeIndex(m5_ts).year.to_numpy()
    rows, labels, cfg_names, times = [], [], [], []

    for cfg in configs:
        if only_configs is not None and cfg.name not in only_configs:
            continue
        ent_by_bar: dict[int, int] = {}
        for e in cfg.entries:
            t = np.datetime64(pd.Timestamp(e["t_ms"], unit="ms").to_datetime64())
            i5 = int(np.searchsorted(m5_ts, t, side="left"))
            if 0 <= i5 < len(m5_ts):
                ent_by_bar[i5] = e["side"]
        if not ent_by_bar:
            continue
        lo_i, hi_i = min(ent_by_bar), max(ent_by_bar)
        for i5 in range(lo_i, hi_i + 1):
            if m5_year[i5] not in years:
                continue
            side = ent_by_bar.get(i5)
            if side is None:
                if i5 % neg_every != int(rng.integers(0, neg_every)) % neg_every:
                    continue
                t_ms = int(pd.Timestamp(m5_ts[i5]).value // 1_000_000)
                if open_count_at(cfg.spans, t_ms) >= cfg.max_open:
                    continue  # slot zajety — to nie jest decyzja "nie"
            f = features_at(bars, m5_ts[i5], float(m5["c"][i5]))
            if f is None:
                continue
            rows.append(f)
            labels.append(0 if side is None else side)
            cfg_names.append(cfg.name)
            times.append(m5_ts[i5])

    df = pd.DataFrame(rows, columns=FEATURES)
    df["label"] = labels
    df["config"] = cfg_names
    df["t"] = times
    return df


# --------------------------------- ocena -------------------------------------


def evaluate(
    train: pd.DataFrame, test: pd.DataFrame, seed: int = 0, perm_seeds: int = 5
) -> dict:
    """Uczy model na `train`, ocenia zdolnosc ODTWORZENIA wejsc na `test`.

    Metryka glowna: precyzja w top-N (N = liczba prawdziwych wejsc w tescie)
    wobec czestosci bazowej — czyli ile razy lepiej niz losowe wskazanie.
    """
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import roc_auc_score
    from sklearn.tree import DecisionTreeClassifier, export_text

    x_tr, y_tr = train[FEATURES].to_numpy(), (train["label"] != 0).astype(int).to_numpy()
    x_te, y_te = test[FEATURES].to_numpy(), (test["label"] != 0).astype(int).to_numpy()
    if y_tr.sum() < 20 or y_te.sum() < 10:
        return {"error": "za malo wejsc w zbiorze"}

    tie_rng = np.random.default_rng(seed + 7)

    def top_n(scores: np.ndarray, n: int) -> np.ndarray:
        """Indeksy n najwyzszych wynikow z LOSOWYM rozstrzyganiem remisow.

        Bez tego `argsort` przy plaskich wynikach (drzewo, model na
        przetasowanych etykietach) bierze wiersze w kolejnosci zbioru, czyli
        z poczatku okresu — i kontrola negatywna falszywie pokazuje lift.
        """
        return np.lexsort((tie_rng.random(len(scores)), -scores))[:n]

    gb = HistGradientBoostingClassifier(
        max_depth=4, max_iter=300, learning_rate=0.06, random_state=seed
    )
    gb.fit(x_tr, y_tr)
    p = gb.predict_proba(x_te)[:, 1]

    n_pos = int(y_te.sum())
    base = float(y_te.mean())
    prec_top = float(y_te[top_n(p, n_pos)].mean())

    tree = DecisionTreeClassifier(max_depth=3, min_samples_leaf=200, random_state=seed)
    tree.fit(x_tr, y_tr)
    p_tree = tree.predict_proba(x_te)[:, 1]
    top_t = top_n(p_tree, n_pos)

    # KONTROLA NEGATYWNA (kanon projektu): te same cechy, PRZETASOWANE
    # etykiety treningowe. Model nie ma sie czego nauczyc, wiec lift powinien
    # siedziec kolo 1.0 — ale wiersze NIE SA niezalezne (ten sam moment rynku
    # wystepuje raz na konfiguracje), wiec pojedyncze ziarno miewa lift 1.3.
    # Dlatego liczymy ROZRZUT po kilku ziarnach i porownujemy z jego maksimum.
    ctrl_auc, ctrl_lift = [], []
    for s in range(perm_seeds):
        rng = np.random.default_rng(seed + 101 + s)
        y_perm = y_tr.copy()
        rng.shuffle(y_perm)
        gbp = HistGradientBoostingClassifier(
            max_depth=4, max_iter=300, learning_rate=0.06, random_state=seed + s
        )
        gbp.fit(x_tr, y_perm)
        pp = gbp.predict_proba(x_te)[:, 1]
        ctrl_auc.append(float(roc_auc_score(y_te, pp)))
        ctrl_lift.append(float(y_te[top_n(pp, n_pos)].mean()) / base if base > 0 else np.nan)

    return {
        "kontrola_auc_med": float(np.median(ctrl_auc)),
        "kontrola_lift_med": float(np.median(ctrl_lift)),
        "kontrola_lift_max": float(np.max(ctrl_lift)),
        "kontrola_lift_wszystkie": [round(v, 3) for v in ctrl_lift],
        "regula_bije_kazda_kontrole": bool(prec_top / base > max(ctrl_lift)) if base > 0 else False,
        "n_train": int(len(train)),
        "n_train_wejsc": int(y_tr.sum()),
        "n_test": int(len(test)),
        "n_test_wejsc": n_pos,
        "czestosc_bazowa": base,
        "auc_gb": float(roc_auc_score(y_te, p)),
        "precyzja_top_n_gb": prec_top,
        "lift_gb": prec_top / base if base > 0 else float("nan"),
        "auc_drzewo": float(roc_auc_score(y_te, p_tree)),
        "precyzja_top_n_drzewo": float(y_te[top_t].mean()),
        "lift_drzewo": float(y_te[top_t].mean()) / base if base > 0 else float("nan"),
        "regula_drzewa": export_text(tree, feature_names=FEATURES, max_depth=3),
        "waznosc_permutacyjna": _perm_importance(gb, x_te, y_te, seed),
    }


def _perm_importance(model, x: np.ndarray, y: np.ndarray, seed: int) -> dict:
    """Spadek AUC po przetasowaniu kazdej cechy z osobna."""
    from sklearn.metrics import roc_auc_score

    rng = np.random.default_rng(seed)
    base = roc_auc_score(y, model.predict_proba(x)[:, 1])
    out = {}
    for i, name in enumerate(FEATURES):
        xx = x.copy()
        rng.shuffle(xx[:, i])
        out[name] = round(base - roc_auc_score(y, model.predict_proba(xx)[:, 1]), 4)
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bars_dir")
    ap.add_argument("--train", default="2022,2025", help="lata treningowe")
    ap.add_argument("--test", default="2026", help="lata testowe (nieogladane)")
    ap.add_argument("--neg-every", type=int, default=12)
    ap.add_argument(
        "--month-split",
        default="",
        help="YYYY-MM: podzial W CZASIE wewnatrz tych samych konfiguracji "
        "(train = miesiace wczesniejsze). Uczciwszy niz podzial po latach, "
        "bo nie miesza zmiany reguly ze zmiana zestawu konfiguracji.",
    )
    ap.add_argument("--perm-seeds", type=int, default=5,
                    help="ile ziaren kontroli permutacyjnej")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)

    bars = Bars(a.bars_dir)
    configs = load_all_configs()
    tr_years = {int(y) for y in a.train.split(",")}
    te_years = {int(y) for y in a.test.split(",")}
    print(f"konfiguracji: {len(configs)}, wejsc razem: {sum(len(c.entries) for c in configs)}")

    if a.month_split:
        years = tr_years | te_years
        common = {c.name for c in configs
                  if any(pd.Timestamp(e["t_ms"], unit="ms").year in years for e in c.entries)}
        full = build_dataset(bars, configs, years, a.neg_every, only_configs=common)
        cut = np.datetime64(a.month_split + "-01")
        train, test = full[full["t"] < cut].copy(), full[full["t"] >= cut].copy()
        print(f"podzial czasowy na {a.month_split}; konfiguracje wspolne: {len(common)}")
    else:
        train = build_dataset(bars, configs, tr_years, a.neg_every)
        test = build_dataset(bars, configs, te_years, a.neg_every)
    print(f"trening {len(train)} wierszy ({int((train['label'] != 0).sum())} wejsc), "
          f"test {len(test)} wierszy ({int((test['label'] != 0).sum())} wejsc)")

    res = evaluate(train, test, perm_seeds=a.perm_seeds)
    res["lata_train"], res["lata_test"] = sorted(tr_years), sorted(te_years)
    res["konfiguracje"] = [c.name for c in configs]
    print(json.dumps({k: v for k, v in res.items() if k != "regula_drzewa"},
                     indent=2, ensure_ascii=False, default=str))
    print("\n--- regula drzewa (glebokosc 3) ---")
    print(res.get("regula_drzewa", ""))
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2, ensure_ascii=False, default=str)
        print(f"raport -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
