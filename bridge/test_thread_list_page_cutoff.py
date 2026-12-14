"""cycle 79 / B127: 一覧の1ページを「時刻で絞ってから」組み立てる契約を固定する。

背景（実DBコピー・2757スレッド・隔離 :8766 実HTTP p50/10サンプル）:
  `GET /api/v1/threads?limit=150&include_archived=true` は 74.2ms かかっていた。
  cProfile では 3アダプタ×150件＝450件ぶんの ThreadSummary を組み立ててから
  全体を並べ替えて150件に切っており、特に opencode の `_threads_from_rows()`
  （part を JSON パース）だけで 31ms（ページに残るのは実際には10件）だった。
  → 各アダプタの「上位 page 件の時刻」だけを先に集め、全体 page 位の時刻で
    カットオフを決め、残った行だけ本構築する（35.4ms / 2.1x・レスポンスはバイト一致）。

このファイルで固定する不変条件:
  1. 本構築に渡す ids はちょうど「全体で page 位までに入りうる行」だけ
     （＝3アダプタ×page 件を毎回組み立てる退行を検出する）
  2. カットオフと同時刻の行は落とさない（同着で1件欠ける退行を検出する）
  3. ページに届かないアダプタは本構築そのものを呼ばない
  4. `list_page_meta()` の並びは `get_threads()` の先頭と一致（2つの SELECT がズレたら落ちる）
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import (  # noqa: E402
    AgyAdapter,
    HermesAdapter,
    OpenCodeAdapter,
    to_iso_utc,
)

from test_bridge import client  # noqa: E402,F401


class _Fake:
    """ThreadSummary の代わり（`_load_page_threads` は id しか見ない）。"""

    def __init__(self, tid):
        self.id = tid


BASE_TS = 1765700000.0  # 2026-12-14 ごろの固定時刻（並び順の比較用）


def _meta(agent, i, offset):
    """`offset` 秒ぶんの差だけを持つ有効な ISO タイムスタンプ。"""
    return {
        "id": f"{agent}:{i}",
        "external_id": str(i),
        "agent": agent,
        "updated_at": to_iso_utc(BASE_TS + offset),
    }


def _patch_meta(monkeypatch, agent, rows):
    fn = {"hermes": HermesAdapter, "agy": AgyAdapter, "opencode": OpenCodeAdapter}[agent]
    # 実際のアダプタと同じく「更新の新しい順に limit 件」を返す
    ordered = sorted(rows, key=lambda m: m["updated_at"], reverse=True)
    monkeypatch.setattr(fn, "list_page_meta", staticmethod(lambda limit: ordered[:limit]))


def _patch_build(monkeypatch, agent, calls):
    fn = {"hermes": HermesAdapter, "agy": AgyAdapter, "opencode": OpenCodeAdapter}[agent]

    def build(limit=None, ids=None):
        calls.append((limit, list(ids or [])))
        return [_Fake(f"{agent}:{i}") for i in (ids or [])]

    monkeypatch.setattr(fn, "get_threads", staticmethod(build))


def test_builds_only_the_rows_that_can_reach_the_page(monkeypatch):
    """3アダプタ×page 件を毎回組み立てる実装に戻ったら落ちる。"""
    monkeypatch.setattr(bridge_main, "get_enabled_agents", lambda: ["hermes", "agy", "opencode"])
    _patch_meta(monkeypatch, "hermes", [_meta("hermes", i, 1000+i) for i in range(150)])
    _patch_meta(monkeypatch, "agy", [_meta("agy", i, 500+i) for i in range(150)])
    _patch_meta(monkeypatch, "opencode", [_meta("opencode", i, 100+i) for i in range(150)])
    calls = {a: [] for a in ("hermes", "agy", "opencode")}
    for a in calls:
        _patch_build(monkeypatch, a, calls[a])

    out = bridge_main._load_page_threads({"hermes", "agy", "opencode"}, 150)

    built = sum(len(ids) for per in calls.values() for _limit, ids in per)
    # 450件ではなく150件（同着なしのこのデータではちょうど page 件）
    assert built == 150, calls
    assert len(out) == 150
    # hermes が新しい順に上位150件を占めるので、agy/opencode は本構築されない
    assert calls["agy"] == [] and calls["opencode"] == []
    assert out[0].id == "hermes:149"


def test_ties_at_the_cutoff_are_not_dropped(monkeypatch):
    """同時刻の行をカットオフで切ると、ページ末尾の1件が欠ける。"""
    monkeypatch.setattr(bridge_main, "get_enabled_agents", lambda: ["hermes"])
    _patch_meta(
        monkeypatch,
        "hermes",
        [_meta("hermes", 0, 30), _meta("hermes", 1, 20),
         _meta("hermes", 2, 20), _meta("hermes", 3, 10)],
    )
    calls = []
    _patch_build(monkeypatch, "hermes", calls)

    out = bridge_main._load_page_threads({"hermes"}, 3)

    # 3位（=カットオフ）と同じ時刻の行を `>` で切るとページ末尾が欠ける。3件とも対象。
    assert calls == [(None, ["0", "1", "2"])], calls
    assert [t.id for t in out] == ["hermes:0", "hermes:1", "hermes:2"]


def test_adapter_that_cannot_reach_the_page_is_not_built(monkeypatch):
    """opencode の part パース（1スレッド約0.2ms）を丸ごと省けることの根拠。"""
    monkeypatch.setattr(bridge_main, "get_enabled_agents", lambda: ["hermes", "opencode"])
    _patch_meta(monkeypatch, "hermes", [_meta("hermes", 0, 200), _meta("hermes", 1, 100)])
    _patch_meta(monkeypatch, "opencode", [_meta("opencode", 0, 50)])
    calls = {"hermes": [], "opencode": []}
    _patch_build(monkeypatch, "hermes", calls["hermes"])
    _patch_build(monkeypatch, "opencode", calls["opencode"])

    out = bridge_main._load_page_threads({"hermes", "opencode"}, 2)

    assert calls["opencode"] == [], calls
    assert [t.id for t in out] == ["hermes:0", "hermes:1"]


def test_page_larger_than_all_threads_keeps_everything(monkeypatch):
    monkeypatch.setattr(bridge_main, "get_enabled_agents", lambda: ["hermes"])
    _patch_meta(monkeypatch, "hermes", [_meta("hermes", i, 100+i) for i in range(3)])
    calls = []
    _patch_build(monkeypatch, "hermes", calls)

    out = bridge_main._load_page_threads({"hermes"}, 150)

    assert calls == [(None, ["2", "1", "0"])], calls
    assert len(out) == 3


def test_hermes_page_meta_matches_get_threads_prefix(client):  # noqa: F811
    """2つの SELECT（時刻だけ／本構築）がズレたら落ちる。"""
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    for i in range(5):
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"s{i}", None, f"Task {i}", "/home/testuser", now - 100 + i, now - 110, None,
             1, now, 0, 0, 0, "note"),
        )
    conn.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("hid", None, "Hidden", "/home/testuser", now + 5, now, None, 1, now, 0, 0, 1, "h"),
    )
    conn.commit()
    conn.close()

    for limit in (1, 3, 6, 50):
        meta_ids = [m["id"] for m in HermesAdapter.list_page_meta(limit)]
        full_ids = [t.id for t in HermesAdapter.get_threads(limit)]
        assert meta_ids == full_ids, limit
        assert "hermes:hid" not in meta_ids  # hidden は両方から外れる


def test_agy_page_meta_matches_get_threads_prefix(client):  # noqa: F811
    for limit in (1, 2, 50):
        meta_ids = [m["id"] for m in AgyAdapter.list_page_meta(limit)]
        full_ids = [t.id for t in AgyAdapter.get_threads(limit)]
        assert meta_ids == full_ids, limit
