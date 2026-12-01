"""Tests für Kalshi-Runde 3 (H9–H12): Kausalität, NO TRADE, eingebauter Vorteil, Stichtag."""
from collections import Counter

import pytest

from paperbot.backtest import round3 as r3
from paperbot.backtest.engine import CostModel
from paperbot.fees import FeeModel
from paperbot.models import Market, PricePoint
from paperbot.view import MarketInfo, MarketView

H = 3_600
DAY = 86_400
T0 = 1_790_000_000


def _m(mid="m1", **kw):
    base = dict(source="kalshi", market_id=mid, question="Q?", category="sports",
                created_ts=T0, end_ts=T0 + 5 * DAY, end_known_in_advance=True,
                closed=True, outcome=1, resolved_ts=T0 + 5 * DAY, event_id="E1")
    base.update(kw)
    return Market(**base)


def _flat(p, spread=0.02, start=T0, n=5 * 24, step=H):
    return [PricePoint(start + k * step, p, round(p - spread / 2, 4), round(p + spread / 2, 4))
            for k in range(1, n)]


# ── H9 Endspurt ──────────────────────────────────────────────────────────

def test_endspurt_needs_known_end_and_window():
    s = r3.EndspurtStrategy(0.80, 0.95, 1.0, name="t")
    hist = _flat(0.9)
    known = MarketInfo.from_market(_m())
    unknown = MarketInfo.from_market(_m(end_known_in_advance=False))
    early = T0 + 2 * DAY
    late = T0 + 4 * DAY + 6 * H
    assert s.evaluate(MarketView(known, hist, early)) is None          # noch 3 Tage
    sig = s.evaluate(MarketView(known, hist, late))
    assert sig is not None and sig.side == "YES"
    assert s.evaluate(MarketView(unknown, hist, late)) is None         # Ende unbekannt: nie


def test_endspurt_no_signal_means_no_trade():
    s = r3.EndspurtStrategy(0.80, 0.95, 1.0, name="t")
    ds = [(_m(), _flat(0.5))]                                          # kein Favorit
    assert r3._run(ds, s, 24) == []


def test_endspurt_decision_ignores_future():
    s = r3.EndspurtStrategy(0.65, 0.90, 2.0, name="t")
    hist = _flat(0.8)
    info = MarketInfo.from_market(_m())
    t = T0 + 3 * DAY + 5 * H
    a = s.evaluate(MarketView(info, hist, t))
    b = s.evaluate(MarketView(info, [p for p in hist if p.t <= t], t))
    assert a == b


# ── H11 Summen-Fehler ────────────────────────────────────────────────────

def _event(mids, outcome_idx=0, spread=0.02, eid="E1", hist_fn=None):
    """Lückenlose Wetter-Partition: less 80, between 80–81, 82–83, greater 83."""
    specs = [("less", None, 80.0), ("between", 80.0, 81.0), ("between", 82.0, 83.0), ("greater", 83.0, None)]
    ds = []
    for k, ((kind, lo, hi), mid) in enumerate(zip(specs, mids)):
        m = _m(f"{eid}-{k}", category="climate and weather", event_id=eid, strike_type=kind,
               floor_strike=lo, cap_strike=hi, outcome=1 if k == outcome_idx else 0,
               end_known_in_advance=False, end_ts=T0 + 2 * DAY, resolved_ts=T0 + 2 * DAY)
        h = hist_fn(k, mid) if hist_fn else _flat(mid, spread, n=2 * 24)
        ds.append((m, h))
    return ds


def test_complete_partition():
    ds = _event([0.25, 0.25, 0.25, 0.25])
    assert r3.complete_partition([m for m, _ in ds])
    assert not r3.complete_partition([m for m, _ in ds][:3])           # Lücke: greater fehlt


def test_event_sum_fair_prices_no_trade():
    ds = _event([0.10, 0.40, 0.30, 0.20])                              # Summe 1,0
    rule = r3.EventSumRule(0.03, "t")
    assert r3.run_event_sum(ds, rule) == []


def test_event_sum_finds_built_in_mispricing():
    # Summe 0,70: jede Seite ist normiert 1/0,7-mal so wahrscheinlich → YES zu billig
    ds = _event([0.05, 0.35, 0.20, 0.10], outcome_idx=1)
    trades = r3.run_event_sum(ds, r3.EventSumRule(0.03, "t"))
    assert trades and all(t.side == "YES" for t in trades)
    assert {t.event_id for t in trades} == {"E1"}
    st = Counter()
    r3.run_event_sum(ds, r3.EventSumRule(0.03, "t"), stats=st)
    assert st["echte Arbitrage"] > 0                                    # Σ YES-Brief < 1


def test_event_sum_incomplete_event_skipped():
    ds = _event([0.05, 0.35, 0.20, 0.10])[:3]
    assert r3.run_event_sum(ds, r3.EventSumRule(0.03, "t")) == []


def test_event_sum_decision_ignores_future_of_siblings():
    """Kurse nach dem Einstieg (auch der Geschwister) dürfen den Einstieg nicht ändern."""
    def hist_a(k, mid):
        return _flat(mid, n=2 * 24)

    def hist_b(k, mid):                       # gleiche Vergangenheit, wilde Zukunft
        pts = _flat(mid, n=2 * 24)
        cut = T0 + 6 * H
        return [p if p.t <= cut else PricePoint(p.t, 0.5, 0.49, 0.51) for p in pts]

    mids = [0.05, 0.35, 0.20, 0.10]
    a = r3.run_event_sum(_event(mids, hist_fn=hist_a), r3.EventSumRule(0.03, "t"))
    b = r3.run_event_sum(_event(mids, hist_fn=hist_b), r3.EventSumRule(0.03, "t"))
    first_a = [(t.market_id, t.side, t.entry_ts, t.quoted_cost) for t in a if t.entry_ts <= T0 + 6 * H]
    first_b = [(t.market_id, t.side, t.entry_ts, t.quoted_cost) for t in b if t.entry_ts <= T0 + 6 * H]
    assert first_a and first_a == first_b


def test_event_sum_stale_sibling_blocks_trade():
    def hist(k, mid):
        pts = _flat(mid, n=2 * 24)
        return pts[:1] if k == 3 else pts     # Geschwister 3 hat nur einen uralten Kurs
    ds = _event([0.05, 0.35, 0.20, 0.10], hist_fn=hist)
    assert r3.run_event_sum(ds, r3.EventSumRule(0.03, "t")) == []


def test_event_sum_controls_use_same_entries():
    ds = _event([0.05, 0.35, 0.20, 0.10], outcome_idx=1)
    rule = r3.EventSumRule(0.03, "t")
    base = r3.run_event_sum(ds, rule)
    yes = r3.run_event_sum(ds, rule, mode="yes")
    assert [(t.market_id, t.entry_ts) for t in base] == [(t.market_id, t.entry_ts) for t in yes]
    assert all(t.side == "YES" for t in yes)


# ── Verdikt und Auswahl ──────────────────────────────────────────────────

def test_selection_names_resolve():
    for key, (variants, _, _) in r3.HYPOTHESES.items():
        for v in variants():
            assert r3._variant(key, v.name).name == v.name
    assert sum(len(v()) for v, _, _ in r3.HYPOTHESES.values()) == r3.N_VARIANTS_R3


def test_verdict_needs_trades():
    from paperbot.backtest.experiment import evaluate
    cost = CostModel(fee=FeeModel("kalshi"))
    e = evaluate("x", [], cost, clustered=True)
    assert r3.verdict_r3(e).startswith("nicht prüfbar")


# ── Frische Daten: Stichtag ──────────────────────────────────────────────

class _FakeHttp:
    def __init__(self, rows):
        self.rows = rows

    def get_json(self, path, params=None):
        if path == "series":
            return {"series": [{"ticker": "KXS", "category": "Sports"}]}
        if path == "markets":
            return {"markets": self.rows, "cursor": ""}
        if path == "markets/candlesticks":
            tks = params["market_tickers"].split(",")
            c = [{"end_period_ts": params["start_ts"] + k * 3600,
                  "yes_bid": {"close_dollars": "0.40"}, "yes_ask": {"close_dollars": "0.42"}}
                 for k in range(1, 4)]
            return {"markets": [{"market_ticker": t, "candlesticks": c} for t in tks]}
        raise AssertionError(path)


def _raw(ticker, open_iso, close_iso):
    return {"ticker": ticker, "event_ticker": "KXS-26NOV10", "market_type": "binary",
            "status": "finalized", "result": "yes", "open_time": open_iso, "close_time": close_iso,
            "volume_fp": "5000", "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.42"}


def test_fresh_broad_respects_cutoff():
    from paperbot.data.kalshi import KalshiClient
    rows = [_raw("OLD", "2026-10-20T00:00:00Z", "2026-11-05T00:00:00Z"),
            _raw("NEW", "2026-10-29T00:00:00Z", "2026-11-05T00:00:00Z"),
            _raw("SHORT", "2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z")]
    ds = r3.fresh_broad(KalshiClient(http=_FakeHttp(rows)))
    assert [m.market_id for m, _ in ds] == ["NEW"]
