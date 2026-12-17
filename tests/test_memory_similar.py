"""get_similar_past_decisions: Rangfolge nach Stichwort-Treffern, dann Aktualität."""
import asyncio

import pytest

pytest.importorskip("aiosqlite")
pytest.importorskip("structlog")

from backend.core.memory import MemoryManager  # noqa: E402


def _session(sid, query, created_at, status="completed"):
    return {"session_id": sid, "query": query, "status": status,
            "decision": "WATCH", "confidence": 0.5, "predicted_prob": 0.5,
            "created_at": created_at}


def _run(tmp_path, sessions, query, limit=3):
    async def go():
        mem = MemoryManager(db_path=tmp_path / "m.db")
        for s in sessions:
            await mem.save_session(s)
        return await mem.get_similar_past_decisions(query, limit=limit)
    return asyncio.run(go())


def test_more_keyword_hits_beat_recency(tmp_path):
    rows = _run(tmp_path, [
        _session("old_relevant", "Will Bayern Munich beat Dortmund", "2026-01-01T00:00:00"),
        _session("new_vague", "Dortmund transfer news", "2026-03-01T00:00:00"),
    ], "bayern munich dortmund")
    assert [r["session_id"] for r in rows] == ["old_relevant", "new_vague"]
    assert rows[0]["relevance"] == 3 and rows[1]["relevance"] == 1


def test_recency_breaks_ties(tmp_path):
    rows = _run(tmp_path, [
        _session("a", "Bayern win", "2026-01-01T00:00:00"),
        _session("b", "Bayern win", "2026-02-01T00:00:00"),
    ], "bayern")
    assert [r["session_id"] for r in rows] == ["b", "a"]


def test_only_completed_and_matching_sessions(tmp_path):
    rows = _run(tmp_path, [
        _session("done", "Bayern win", "2026-01-01T00:00:00"),
        _session("pending", "Bayern win", "2026-02-01T00:00:00", status="pending"),
        _session("other", "Lakers game", "2026-02-01T00:00:00"),
    ], "bayern")
    assert [r["session_id"] for r in rows] == ["done"]


def test_limit_and_empty_query(tmp_path):
    sessions = [_session(f"s{i}", "Bayern win", f"2026-01-0{i + 1}T00:00:00") for i in range(5)]
    assert len(_run(tmp_path, sessions, "bayern", limit=2)) == 2
    assert _run(tmp_path, sessions, "   ") == []
