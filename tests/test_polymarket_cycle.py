"""Polymarket-Zyklus Ende-zu-Ende: Data-API-v2-Antwort → run_cycle → Strategien mit Historie.

Kein Netzwerk: Gamma, CLOB und Data-API sind Speicher-Fakes mit den echten Antwortformen.
"""
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from paperbot.config import BotConfig
from paperbot.data.base import DataError
from paperbot.data.polymarket import HISTORY_PATH, PolymarketClient
from paperbot.engine import HISTORY_MAX_FAILS, run_cycle
from paperbot.strategies.simple import MomentumStrategy, ReversionStrategy

FIX = Path(__file__).parent / "fixtures" / "polymarket"
DAY = 86_400
HOUR = 3_600
NOW = 1_797_000_000


class FakeHttp:
    def __init__(self, routes: Dict[str, Any]) -> None:
        self.routes = routes
        self.calls: List[tuple] = []

    def get_json(self, path: str, params: Any = None) -> Any:
        self.calls.append((path, dict(params or {})))
        route = self.routes[path]
        return route(params or {}) if callable(route) else route


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _market_rows(n: int, price: float = 0.70) -> List[dict]:
    base = json.loads((FIX / "markets_open.json").read_text(encoding="utf-8"))[0]
    rows = []
    for i in range(n):
        row = dict(base)
        row.update(id=str(7000 + i), question=f"Will event {i} happen?",
                   clobTokenIds=json.dumps([f"yes-{i}", f"no-{i}"]),
                   outcomePrices=json.dumps([f"{price:.2f}", f"{1 - price:.2f}"]),
                   createdAt=_iso(NOW - 30 * DAY), startDate=_iso(NOW - 30 * DAY),
                   endDate=_iso(NOW + 10 * DAY))
        rows.append(row)
    return rows


def _paged(rows: List[dict]):
    def handler(p: dict) -> List[dict]:
        off = p.get("offset", 0)
        return rows[off: off + p.get("limit", 100)]
    return handler


def _step_series() -> List[tuple]:
    """Stündlich über 8 Tage: 0.50, ab NOW − 2 Tage sprunghaft 0.70 (Momentum +0.20 in 3 Tagen)."""
    return [(t, 0.50 if t < NOW - 2 * DAY else 0.70) for t in range(NOW - 8 * DAY, NOW, HOUR)]


def _v2_server(series: List[tuple]):
    def handler(p: dict) -> dict:
        rows = [{"timestamp": t, "price": px, "resolution_seconds": p["bucket_seconds"]}
                for t, px in series if p["start"] <= t < p["end"]]
        return {"data": rows, "pagination": {"limit": p["limit"], "offset": 0,
                                             "has_more": False, "next_cursor": None}}
    return handler


def _client(n_markets: int, history_route: Any):
    gamma = FakeHttp({"markets": _paged(_market_rows(n_markets))})
    clob = FakeHttp({"book": json.loads((FIX / "book.json").read_text(encoding="utf-8"))})
    data = FakeHttp({HISTORY_PATH: history_route})
    return PolymarketClient(gamma=gamma, clob=clob, data=data), data


def _cfg(tmp_path, **kw):
    return replace(BotConfig(state_dir=tmp_path, report_dir=tmp_path / "r"), arb_scan=False, **kw)


def _strats():
    return [MomentumStrategy(0.10, 3.0, name="momentum"), ReversionStrategy(0.15, 1.0, name="reversion")]


def test_v2_history_reaches_momentum_and_reversion(tmp_path):
    client, data = _client(1, _v2_server(_step_series()))
    report = run_cycle(client, _cfg(tmp_path), NOW, _strats())

    assert report.eligible == 1
    assert not [e for e in report.errors if e.startswith("Historie")]
    # genau ein v2-Abruf über 8 Tage, explizites Fenster (≤ 15 Tage), nie die alte CLOB-Route
    assert [p["token_id"] for _, p in data.calls] == ["yes-0"]
    assert data.calls[0][1]["start"] == NOW - 8 * DAY and data.calls[0][1]["end"] == NOW + 1
    # Momentum sieht +0.20 in 3 Tagen → Signal; Reversion sieht in 1 Tag keine Bewegung → nichts
    assert report.signals == 1
    assert not any(o.startswith("reversion:") for o in report.opened)


def test_flat_v2_history_means_no_trade(tmp_path):
    flat = [(t, 0.70) for t in range(NOW - 8 * DAY, NOW, HOUR)]
    client, _ = _client(3, _v2_server(flat))
    report = run_cycle(client, _cfg(tmp_path), NOW, _strats())
    assert report.eligible == 3 and report.signals == 0 and report.opened == []


def _failing(params: dict) -> dict:
    raise DataError("HTTP 410 bei prices-history")


def test_history_errors_stop_after_streak_and_are_summarised(tmp_path):
    n = HISTORY_MAX_FAILS + 5
    client, data = _client(n, _failing)
    report = run_cycle(client, _cfg(tmp_path), NOW, _strats())

    assert report.eligible == n
    assert len(data.calls) == HISTORY_MAX_FAILS          # danach keine weiteren Abrufe
    hist_errors = [e for e in report.errors if e.startswith("Historie")]
    assert len(hist_errors) == HISTORY_MAX_FAILS + 1      # Einzelfehler + eine Zusammenfassung
    assert f"{n - HISTORY_MAX_FAILS} Märkte ohne Historie" in hist_errors[-1]
    assert report.signals == 0 and report.opened == []    # ohne Historie kein Kauf


def test_history_streak_resets_after_success(tmp_path):
    """Vereinzelte Fehler lösen den Schalter nicht aus, nur Fehler in Folge."""
    calls = {"n": 0}
    ok = _v2_server(_step_series())

    def flaky(params: dict) -> dict:
        calls["n"] += 1
        if calls["n"] % 2 == 1:                           # jeder zweite Abruf scheitert
            raise DataError("kurzzeitig nicht erreichbar")
        return ok(params)

    n = 2 * HISTORY_MAX_FAILS + 2
    client, data = _client(n, flaky)
    report = run_cycle(client, _cfg(tmp_path), NOW, _strats())
    assert len(data.calls) == n                           # alle Märkte wurden abgefragt
    assert not any("ausgesetzt" in e for e in report.errors)
