"""
Kalshi-Runde 3 (docs/HYPOTHESEN.md, H9–H12).

Ablauf in zwei getrennten Schritten:

1. `select`: je Hypothese genau eine Variante auf den alten, schon gesehenen
   Kalshi-Daten wählen und in results/r3_selection.json festschreiben.
2. `confirm`: frische Märkte (eröffnet ab FRESH_SINCE) laden und die
   festgeschriebene Variante einmal prüfen, mit Kontrollen und Bonferroni.

Aufruf:  python -m paperbot.backtest.round3 select
         python -m paperbot.backtest.round3 confirm
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from paperbot.backtest import metrics
from paperbot.backtest.engine import (BTTrade, CostModel, Dataset, MAX_TRADABLE, _period,
                                      decision_times, run_strategy, trading_end)
from paperbot.backtest.experiment import ALPHA, MIN_TRADES, _bump_register, _json_default, evaluate
from paperbot.fees import FeeModel, kalshi_fee_per_share
from paperbot.models import Market, PricePoint, Signal
from paperbot.strategies import AlwaysYesControl, FavoriteStrategy, RandomSideControl
from paperbot.strategies.base import make_signal
from paperbot.strategies.simple import _coin
from paperbot.view import MarketInfo, MarketView

N_VARIANTS_R3 = 7            # H9: 2, H10: 1, H11: 2, H12: 2
MAX_SPREAD = 0.10
MAX_QUOTE_PERIODS = 2
BROAD_OFFSET_H = 24
WEATHER_OFFSET_H = 6
FRESH_SINCE = int(datetime(2026, 10, 28, tzinfo=timezone.utc).timestamp())
FRESH_WEATHER_SINCE = date(2026, 10, 29)
QUIET_CATEGORIES = ("sports", "financials", "economics", "mentions")

# Frische breite Stichprobe (vorab festgelegt, HYPOTHESEN.md Runde 3)
FRESH_MAX_SERIES = 150
FRESH_PER_SERIES = 30
FRESH_PER_CATEGORY = 600
FRESH_MIN_VOLUME = 1_000.0
FRESH_MIN_DAYS = 2.0

RESULTS = Path("results")
SELECTION_PATH = RESULTS / "r3_selection.json"


# ── Strategien ───────────────────────────────────────────────────────────────

@dataclass
class EndspurtStrategy:
    """H9: Favorit im Band [lo, hi], aber nur, wenn das vorab bekannte Ende
    höchstens max_days entfernt ist. Ohne bekanntes Ende: nie."""
    lo: float
    hi: float
    max_days: float
    name: str = "endspurt"
    needs_history: bool = False
    live_only: bool = False

    def evaluate(self, view: MarketView) -> Optional[Signal]:
        days = view.days_to_end()
        if days is None or days > self.max_days or days < 0:
            return None
        p = view.price()
        if p is None:
            return None
        for side, s in (("YES", p), ("NO", 1.0 - p)):
            if self.lo <= s <= self.hi:
                return make_signal(self.name, view, side, None,
                                   f"Endspurt: {side} zu {s:.3f}, {days:.2f} Tage bis Ende")
        return None


def h9_variants():
    return [EndspurtStrategy(0.80, 0.95, 1.0, name="endspurt_1d_80_95"),
            EndspurtStrategy(0.65, 0.90, 2.0, name="endspurt_2d_65_90")]


def h10_variants():
    return [FavoriteStrategy(0.90, 0.98, name="ruhig_90_98", categories=QUIET_CATEGORIES)]


def h12_variants():
    return [FavoriteStrategy(0.60, 0.85, name="unterkonf_60_85"),
            FavoriteStrategy(0.55, 0.80, name="unterkonf_55_80")]


# ── H11: Summen-Fehler verwandter Märkte ─────────────────────────────────────

@dataclass(frozen=True)
class EventSumRule:
    min_edge: float
    name: str


def h11_variants():
    return [EventSumRule(0.03, "eventsumme_03"), EventSumRule(0.06, "eventsumme_06")]


def complete_partition(markets: Sequence[Market]) -> bool:
    """Genau ein 'less', ein 'greater', sonst 'between' und lückenlos (Wetter-Spannen)."""
    kinds = Counter(m.strike_type for m in markets)
    if kinds.get("less") != 1 or kinds.get("greater") != 1 or kinds.get("between", 0) < 1:
        return False
    if len(markets) != sum(kinds.values()) or set(kinds) - {"less", "greater", "between"}:
        return False
    less = next(m for m in markets if m.strike_type == "less")
    greater = next(m for m in markets if m.strike_type == "greater")
    betw = sorted((m for m in markets if m.strike_type == "between"), key=lambda m: m.floor_strike or 0)
    if less.cap_strike is None or greater.floor_strike is None:
        return False
    edge = less.cap_strike
    for m in betw:
        if m.floor_strike is None or m.cap_strike is None or abs(m.floor_strike - edge) > 1e-9:
            return False
        edge = m.cap_strike + 1.0          # Kalshi: B102.5 = 102–103, nächste ab 104
    return abs(greater.floor_strike - (edge - 1.0)) < 1e-9


def _fresh_point(view: MarketView, period: Optional[int]) -> Optional[PricePoint]:
    last = view.last_point()
    if last is None or last.bid is None or last.ask is None:
        return None
    if period and view.now_ts - last.t > MAX_QUOTE_PERIODS * period:
        return None
    return last


def group_events(dataset: Dataset) -> Dict[str, List[Tuple[Market, List[PricePoint]]]]:
    by: Dict[str, List[Tuple[Market, List[PricePoint]]]] = defaultdict(list)
    for m, h in dataset:
        if m.outcome in (0, 1) and h and m.event_id:
            by[m.event_id].append((m, h))
    return {e: g for e, g in by.items() if complete_partition([m for m, _ in g])}


def run_event_sum(dataset: Dataset, rule: EventSumRule, *, mode: str = "signal",
                  offset_h: int = WEATHER_OFFSET_H, stats: Optional[Counter] = None) -> List[BTTrade]:
    """H11. mode: 'signal' (Regel), 'random' (Zufallsseite) oder 'yes' (immer YES) mit den
    Einstiegszeitpunkten der Regel. Zur Zeit t nur Kurse ≤ t aller Geschwister."""
    trades: List[BTTrade] = []
    for event, group in sorted(group_events(dataset).items()):
        infos = [MarketInfo.from_market(m) for m, _ in group]
        tss = [[p.t for p in h] for _, h in group]
        periods = [_period(ts) for ts in tss]
        known = [x for x in periods if x]
        # Ein Geschwister mit nur einem Punkt hat keine eigene Periode: die des Events gilt,
        # sonst würde ein uralter Einzelkurs nie als veraltet erkannt.
        periods = [x or (min(known) if known else None) for x in periods]
        done = set()
        grids = [set(decision_times(m, h, 24, offset_h)) for m, h in group]
        times = sorted(set().union(*grids))
        for t in times:
            views = [MarketView.from_sorted(info, h, ts, t) for info, (_, h), ts in zip(infos, group, tss)]
            pts = [_fresh_point(v, per) for v, per in zip(views, periods)]
            if any(p is None for p in pts):
                continue
            total = sum(p.p for p in pts)
            if total <= 0:
                continue
            if stats is not None:
                stats["Zeitpunkte"] += 1
                n = len(pts)
                yes_cost = sum(p.ask + kalshi_fee_per_share(p.ask) for p in pts)
                no_cost = sum((1 - p.bid) + kalshi_fee_per_share(1 - p.bid) for p in pts)
                if yes_cost < 1.0 or no_cost < n - 1:
                    stats["echte Arbitrage"] += 1
                stats["Summe Mitte x1000"] += int(round(total * 1000))
            for (m, h), pt, grid in zip(group, pts, grids):
                if m.market_id in done or t not in grid:
                    continue
                if pt.spread is None or pt.spread > MAX_SPREAD:
                    continue
                q = pt.p / total
                best = None
                for side, prob in (("YES", q), ("NO", 1.0 - q)):
                    ask = pt.side_ask(side)
                    if ask is None or ask > MAX_TRADABLE + 1e-9:
                        continue
                    edge = prob - (ask + kalshi_fee_per_share(ask))
                    if edge >= rule.min_edge and (best is None or edge > best[2]):
                        best = (side, prob, edge)
                if best is None:
                    continue
                side, prob = best[0], best[1]
                if mode == "random":
                    side, prob = _coin(m.market_id), None
                elif mode == "yes":
                    side, prob = "YES", None
                ask = pt.side_ask(side)
                if ask is None or ask > MAX_TRADABLE + 1e-9:
                    continue
                done.add(m.market_id)
                resolved = m.resolved_ts or trading_end(m, h)
                trades.append(BTTrade(
                    strategy=rule.name if mode == "signal" else f"{mode}@{rule.name}",
                    market_id=m.market_id, question=m.question, category=m.category,
                    entry_ts=t, resolved_ts=max(resolved, t), side=side,
                    side_price=pt.p if side == "YES" else 1.0 - pt.p, prob=prob,
                    outcome=int(m.outcome), quoted_cost=ask, event_id=m.event_id))
    return trades


# ── Auswertung ───────────────────────────────────────────────────────────────

def _run(ds: Dataset, strat, offset: int) -> List[BTTrade]:
    if isinstance(strat, EventSumRule):
        return run_event_sum(ds, strat, offset_h=offset)
    return run_strategy(ds, strat, start_offset_hours=offset, max_spread=MAX_SPREAD,
                        max_quote_periods=MAX_QUOTE_PERIODS)


def _controls(ds: Dataset, strat, offset: int) -> Dict[str, List[BTTrade]]:
    if isinstance(strat, EventSumRule):
        return {f"zufall@{strat.name}": run_event_sum(ds, strat, mode="random", offset_h=offset),
                f"immer_yes@{strat.name}": run_event_sum(ds, strat, mode="yes", offset_h=offset)}
    return {c.name: _run(ds, c, offset) for c in
            (RandomSideControl(strat, name=f"zufall@{strat.name}"),
             AlwaysYesControl(strat, name=f"immer_yes@{strat.name}"))}


HYPOTHESES = {  # Schlüssel -> (Varianten, Datensatz 'broad'/'weather', Raster-Versatz)
    "H9": (h9_variants, "broad", BROAD_OFFSET_H),
    "H10": (h10_variants, "broad", BROAD_OFFSET_H),
    "H11": (h11_variants, "weather", WEATHER_OFFSET_H),
    "H12": (h12_variants, "broad", BROAD_OFFSET_H),
}


def verdict_r3(ev) -> str:
    if ev.n < MIN_TRADES:
        return "nicht prüfbar (zu wenige Trades)"
    if ev.mean > 0 and ev.ci_lo > 0 and ev.p_value <= ALPHA / N_VARIANTS_R3:
        return "bestätigt"
    return "verworfen"


def select(broad: Dataset, weather: Dataset, cost: CostModel) -> dict:
    """Schritt 1: je Hypothese eine Variante auf den alten Daten wählen."""
    data = {"broad": broad, "weather": weather}
    out = {"erstellt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "daten": {"broad": len(broad), "weather": len(weather)}, "hypothesen": {}}
    for key, (variants, which, offset) in HYPOTHESES.items():
        rows, best, best_ev = [], None, None
        for v in variants():
            e = evaluate(v.name, _run(data[which], v, offset), cost, clustered=True)
            rows.append({"variante": v.name, "n": e.n, "mean": e.mean, "ci_lo": e.ci_lo,
                         "ci_hi": e.ci_hi, "p_value": e.p_value, "hit_rate": e.hit_rate})
            if e.n >= MIN_TRADES and (best_ev is None or e.mean > best_ev.mean):
                best, best_ev = v, e
        out["hypothesen"][key] = {"varianten": rows, "gewählt": best.name if best else None}
    return out


def _variant(key: str, name: str):
    for v in HYPOTHESES[key][0]():
        if v.name == name:
            return v
    raise KeyError(f"{key}: Variante {name} unbekannt")


def confirm(broad: Dataset, weather: Dataset, selection: dict, cost: CostModel,
            weather_stats: Optional[Counter] = None) -> dict:
    """Schritt 2: festgeschriebene Variante einmal auf frischen Daten prüfen."""
    data = {"broad": broad, "weather": weather}
    res = {"daten": {"broad": len(broad), "weather": len(weather)}, "hypothesen": {},
           "bonferroni": ALPHA / N_VARIANTS_R3}
    for key, (_, which, offset) in HYPOTHESES.items():
        name = selection["hypothesen"][key]["gewählt"]
        if name is None:
            res["hypothesen"][key] = {"gewählt": None, "urteil": "nicht prüfbar (auf alten Daten keine Variante mit ≥ 30 Trades)"}
            continue
        strat = _variant(key, name)
        trades = _run(data[which], strat, offset)
        e = evaluate(name, trades, cost, clustered=True)
        ctrl = {k: evaluate(k, t, cost, clustered=True).as_dict()
                for k, t in _controls(data[which], strat, offset).items()}
        res["hypothesen"][key] = {"gewählt": name, "frisch": e.as_dict(), "urteil": verdict_r3(e),
                                  "kontrollen": ctrl,
                                  "trades": [t.__dict__ for t in trades]}
    # Explorativ (kein Urteil): alle Varianten auf den frischen Daten, auch nicht gewählte.
    expl = []
    for key, (variants, which, offset) in HYPOTHESES.items():
        for v in variants():
            e = evaluate(v.name, _run(data[which], v, offset), cost, clustered=True)
            expl.append({"hypothese": key, "variante": v.name, "n": e.n, "mean": e.mean,
                         "ci_lo": e.ci_lo, "ci_hi": e.ci_hi})
    res["explorativ"] = expl
    if weather_stats is not None:
        res["h11_nebenbei"] = dict(weather_stats)
    return res


# ── Frische Daten ────────────────────────────────────────────────────────────

def fresh_broad(client, since_ts: int = FRESH_SINCE) -> Dataset:
    from paperbot.data.kalshi import BROAD_CATEGORIES, _rows, _spread_pick, _stable_order, parse_market
    cats = client.categories()
    by_cat: Dict[str, List[str]] = defaultdict(list)
    for s, c in cats.items():
        by_cat[c].append(s)
    chosen: List[Market] = []
    for cat in BROAD_CATEGORIES:
        got: List[Market] = []
        for s in _stable_order(by_cat.get(cat, []))[:FRESH_MAX_SERIES]:
            if len(got) >= FRESH_PER_CATEGORY:
                break
            try:
                rows = _rows(client.http.get_json("markets", params={
                    "series_ticker": s, "status": "settled", "limit": 200}), "markets")
            except Exception as exc:          # einzelne Serie: zählen, weiter
                client.stats["Serie fehlgeschlagen"] += 1
                print(f"[r3] Serie {s}: {exc}", file=sys.stderr)
                continue
            keep = []
            for raw in rows:
                m = parse_market(raw, cat, s)
                if (m is None or m.outcome not in (0, 1) or m.volume < FRESH_MIN_VOLUME
                        or m.created_ts is None or m.end_ts is None or m.created_ts < since_ts
                        or (m.end_ts - m.created_ts) / 86_400 < FRESH_MIN_DAYS):
                    continue
                keep.append(m)
            got.extend(_spread_pick(keep, FRESH_PER_SERIES)[:FRESH_PER_CATEGORY - len(got)])
        print(f"[r3] {cat}: {len(got)} frische Märkte", file=sys.stderr)
        chosen.extend(got)
    return client._with_history(chosen)


def fresh_weather(client, since: date = FRESH_WEATHER_SINCE) -> Dataset:
    from paperbot.data.kalshi import WEATHER_SERIES, _rows, event_date, parse_market
    chosen: List[Market] = []
    for s in WEATHER_SERIES:
        rows = _rows(client.http.get_json("markets", params={
            "series_ticker": s, "status": "settled", "limit": 1000}), "markets")
        n = 0
        for raw in rows:
            d = event_date(str(raw.get("event_ticker") or ""))
            if d is None or d < since:
                continue
            m = parse_market(raw, "Climate and Weather", s)
            if m is None or m.outcome not in (0, 1) or m.created_ts is None or m.end_ts is None:
                continue
            chosen.append(m)
            n += 1
        print(f"[r3] {s}: {n} frische Wettermärkte", file=sys.stderr)
    return client._with_history(chosen)


def save_ds(ds: Dataset, path: Path) -> None:
    from paperbot.backtest.datasets import save_dataset
    save_dataset(ds, path)


# ── Bericht ──────────────────────────────────────────────────────────────────

def _pct(x) -> str:
    return "–" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x * 100:+.2f} %"


def report(selection: dict, res: dict, quality: dict) -> str:
    lines = ["# Kalshi-Runde 3 (H9–H12): Bestätigung auf frischen Daten", "",
             f"Frische Märkte: eröffnet ab 2026-10-28 (Wetter: Events ab 2026-10-29), abgerechnet bis zum Lauf. "
             f"Breit: {res['daten']['broad']} Märkte, Wetter: {res['daten']['weather']} Märkte. "
             f"Auswahl vorher auf den alten Daten ({selection['daten']['broad']} breit, "
             f"{selection['daten']['weather']} Wetter), festgeschrieben in `results/r3_selection.json`.",
             f"Kosten: echter Briefkurs + Kalshi-Taker-Gebühr. Bonferroni: p ≤ {res['bonferroni']:.4f} (7 Varianten).", "",
             "## Ergebnis (frische Daten, einmal geprüft)", "",
             "| Hypothese | Variante | Trades | Events | Ø Ertrag pro € | 95 %-Intervall | p-Wert | Treffer | Ø Preis | Urteil |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for key, h in res["hypothesen"].items():
        e = h.get("frisch")
        if not e:
            lines.append(f"| {key} | – | – | – | – | – | – | – | – | {h['urteil']} |")
            continue
        pv = "–" if e["p_value"] is None or np.isnan(e["p_value"]) else f"{e['p_value']:.4f}"
        hit = "–" if e["n"] == 0 else f"{e['hit_rate'] * 100:.1f} %"
        px = "–" if e["n"] == 0 else f"{e['mean_price'] * 100:.1f} %"
        lines.append(f"| {key} | {h['gewählt']} | {e['n']} | {e.get('n_clusters') or '–'} | {_pct(e['mean'])} | "
                     f"[{_pct(e['ci_lo'])}, {_pct(e['ci_hi'])}] | {pv} | {hit} | {px} | {h['urteil']} |")
    lines += ["", "## Kontrollen (gleiche Einstiegszeitpunkte)", "",
              "| Kontrolle | Trades | Ø Ertrag pro € | 95 %-Intervall |", "|---|---|---|---|"]
    for h in res["hypothesen"].values():
        for k, c in (h.get("kontrollen") or {}).items():
            lines.append(f"| {k} | {c['n']} | {_pct(c['mean'])} | [{_pct(c['ci_lo'])}, {_pct(c['ci_hi'])}] |")
    lines += ["", "## Kosten-Sensitivität (zusätzlicher Schlupf auf den Briefkurs)", "",
              "| Hypothese | 0 ct | 1 ct | 2 ct | 3 ct |", "|---|---|---|---|---|"]
    for key, h in res["hypothesen"].items():
        bc = (h.get("frisch") or {}).get("by_cost") or {}
        lines.append(f"| {key} | " + " | ".join(_pct(bc.get(k)) for k in ("0.00", "0.01", "0.02", "0.03")) + " |")
    lines += ["", "## Auswahl auf den alten Daten (gesehen, nur zur Wahl)", "",
              "| Hypothese | Variante | Trades | Ø Ertrag pro € | 95 %-Intervall | gewählt |", "|---|---|---|---|---|---|"]
    for key, h in selection["hypothesen"].items():
        for r in h["varianten"]:
            lines.append(f"| {key} | {r['variante']} | {r['n']} | {_pct(r['mean'])} | "
                         f"[{_pct(r['ci_lo'])}, {_pct(r['ci_hi'])}] | {'ja' if r['variante'] == h['gewählt'] else ''} |")
    lines += ["", "## Alle Varianten auf frischen Daten (explorativ, kein Urteil)", "",
              "Nicht gewählte Varianten werden hier nur gezeigt. Wer daraus eine neue Idee ableitet, "
              "braucht wieder neue Daten.", "",
              "| Hypothese | Variante | Trades | Ø Ertrag pro € | 95 %-Intervall |", "|---|---|---|---|---|"]
    for r in res.get("explorativ", []):
        lines.append(f"| {r['hypothese']} | {r['variante']} | {r['n']} | {_pct(r['mean'])} | "
                     f"[{_pct(r['ci_lo'])}, {_pct(r['ci_hi'])}] |")
    nb = res.get("h11_nebenbei") or {}
    if nb.get("Zeitpunkte"):
        lines += ["", "## H11 nebenbei (kein Urteil)", "",
                  f"Event-Zeitpunkte mit vollständigen Kursen: {nb['Zeitpunkte']}, davon echte Arbitrage "
                  f"(nach Gebühr): {nb.get('echte Arbitrage', 0)}. Ø Summe der YES-Mittelkurse: "
                  f"{nb['Summe Mitte x1000'] / nb['Zeitpunkte'] / 1000:.3f}."]
    lines += ["", "## Datenqualität", "", "```", json.dumps(quality, indent=1, ensure_ascii=False), "```", "",
              "Bekannte Schwächen: Volumenfilter nutzt Wissen vom Marktende; in einem Monat lösen sich vor "
              "allem kurze Märkte auf; nur Taker-Kosten, keine Maker-Simulation."]
    return "\n".join(lines) + "\n"


# ── CLI ──────────────────────────────────────────────────────────────────────

def _load(path: Path) -> Dataset:
    from paperbot.backtest.datasets import load_dataset
    ds = load_dataset(path)
    if ds is None:
        raise SystemExit(f"Datensatz fehlt: {path}")
    return ds


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="paperbot.backtest.round3")
    ap.add_argument("step", choices=["select", "confirm"])
    ap.add_argument("--data", default="data/paperbot/datasets")
    args = ap.parse_args(argv)
    cost = CostModel(fee=FeeModel("kalshi"))
    root = Path(args.data)
    RESULTS.mkdir(exist_ok=True)
    if args.step == "select":
        if SELECTION_PATH.exists():
            raise SystemExit("Auswahl existiert schon – nicht überschreiben.")
        sel = select(_load(root / "kalshi_6000.json.gz"), _load(root / "kalshi_weather_30000.json.gz"), cost)
        SELECTION_PATH.write_text(json.dumps(sel, indent=1, default=_json_default, ensure_ascii=False),
                                  encoding="utf-8")
        print(json.dumps({k: v["gewählt"] for k, v in sel["hypothesen"].items()}))
        return 0
    from paperbot.data.kalshi import KalshiClient
    selection = json.loads(SELECTION_PATH.read_text(encoding="utf-8"))
    out = RESULTS / "r3"
    out.mkdir(exist_ok=True)
    cb = KalshiClient()
    broad = fresh_broad(cb)
    save_ds(broad, out / "fresh_broad.json.gz")
    cw = KalshiClient()
    weather = fresh_weather(cw)
    save_ds(weather, out / "fresh_weather.json.gz")
    quality = {"breit": dict(cb.stats), "wetter": dict(cw.stats),
               "wetter_events_vollständig": len(group_events(weather)),
               "geladen_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    wstats: Counter = Counter()
    run_event_sum(weather, h11_variants()[0], stats=wstats)     # Zählung hängt nicht an der Variante
    res = confirm(broad, weather, selection, cost, weather_stats=wstats)
    res["datenqualität"] = quality
    (out / "r3_result.json").write_text(json.dumps(res, indent=1, default=_json_default, ensure_ascii=False),
                                        encoding="utf-8")
    (RESULTS / "BACKTEST_kalshi_r3.md").write_text(report(selection, res, quality), encoding="utf-8")
    _bump_register(RESULTS / "trials.json", "kalshi_r3", N_VARIANTS_R3)
    print((RESULTS / "BACKTEST_kalshi_r3.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
