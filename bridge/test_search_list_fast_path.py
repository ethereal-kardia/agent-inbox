"""cycle 106 / B153: 検索一覧 (`GET /threads?q=`) のホットパス短縮の契約。

実DBコピー（2784スレッド・654会話・実DB 1.07GB）・隔離 :8766 実測（gzip p50 15サンプル）:
  ?q=the 12.65 → 9.21ms (1.37x) / ?q=git 12.63 → 9.22ms (1.37x) /
  ?q=th 13.29 → 10.13ms (1.31x) / ?q=設定 13.39 → 9.12ms (1.47x)。
  レスポンスは全経路で旧新 sha256 一致（バイト一致）。

このファイルで固定する不変条件:
1. q 検索は一致したスレッドにだけ apply_state_override を呼ぶ（全件コピーしない）
2. 実行中判定は running_thread_ids() の一括判定だけ（全件 is_running を呼ばない）
3. 状態の custom_title / note / labels が model_copy 無しの実効メタに反映される
4. q + agent/label/workspace フィルタの組み合わせが従来と同じ結果になる
5. q 応答も gzip 本文キャッシュを使い回し、解凍後は無圧縮とバイト一致
6. _scan_transcripts の dir_fd 実装が従来と同じ (mtime, size) を返す
"""

import gzip
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import main as M  # noqa: E402
from agent_inbox_bridge import search_index as si  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _clear_caches():
    si.clear_normalize_cache()
    si.clear_search_presentation_cache()
    si.clear_search_hit_cache()
    M.clear_gzip_body_cache()
    yield
    si.clear_normalize_cache()
    si.clear_search_presentation_cache()
    si.clear_search_hit_cache()
    M.clear_gzip_body_cache()


def _insert_session(session_id, title, activity_at, snippet="short"):
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT OR REPLACE INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id, None, title, "/home/testuser", activity_at, activity_at - 10,
            None, 1, activity_at, 0, 0, 0, snippet,
        ),
    )
    conn.commit()
    conn.close()


def _list(client, headers, **params):
    q = {"limit": "150", "include_archived": "true", **params}
    return client.get("/api/v1/threads", headers=headers, params=q)


def test_q_search_only_overrides_matched_threads(client, monkeypatch):
    now = time.time()
    for i in range(20):
        _insert_session(f"nomatch{i}", f"Unrelated thread {i}", now - 100 + i)
    for i in range(2):
        _insert_session(f"hit{i}", f"Needle target {i}", now - 50 + i)

    calls = []
    real = M.apply_state_override

    def spy(thread, state, running_ids=None):
        calls.append(thread.id)
        return real(thread, state, running_ids=running_ids)

    monkeypatch.setattr(M, "apply_state_override", spy)
    headers = _get_auth_headers(client)
    r = _list(client, headers, q="needle")
    assert r.status_code == 200
    body = r.json()
    ids = {t["id"] for t in body["items"]}
    assert ids == {"hermes:hit0", "hermes:hit1"}
    # 全件 (22+) ではなく一致した2件だけに state 適用（全件 model_copy をしない）
    assert len(calls) == 2
    assert all(cid in ids for cid in calls)


def test_q_search_does_not_call_is_running_per_thread(client, monkeypatch):
    now = time.time()
    for i in range(30):
        _insert_session(f"t{i}", f"Thread {i}", now - 100 + i)
    _insert_session("needleonly", "needle hit", now)

    headers = _get_auth_headers(client)
    calls = []
    real = ReplyDispatcher.is_running.__func__

    def spy(cls, thread_id):
        calls.append(thread_id)
        return real(cls, thread_id)

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(spy))
    r = _list(client, headers, q="needle")
    assert r.status_code == 200
    assert r.json()["total"] == 1
    # running_thread_ids() は候補集合（実行中0件）だけを見るので is_running は呼ばれない
    assert calls == []


def test_state_mutations_feed_search_meta_without_copy(client):
    now = time.time()
    _insert_session("smeta", "Plain original title", now, snippet="plain snippet")
    headers = _get_auth_headers(client)
    patch = client.patch(
        "/api/v1/threads/hermes:smeta/state",
        headers=headers,
        json={
            "custom_title": "  Customx heading  ",
            "note": "notex memo",
            "labels": ["labelx"],
        },
    )
    assert patch.status_code == 200
    data = patch.json()
    assert data["title"] == "Customx heading"
    assert data["note"] == "notex memo"
    assert data["labels"] == ["labelx"]

    # state で変わる3フィールドが実効メタ（copy なし経路）で一致する
    for term in ("customx", "notex", "labelx"):
        r = _list(client, headers, q=term)
        assert r.status_code == 200
        ids = [t["id"] for t in r.json()["items"]]
        assert ids == ["hermes:smeta"], term

    # フィルタを q と組み合わせても同じ結果（順序を入れ替えた影響が出ないこと）
    r = _list(client, headers, q="customx", label="labelx", agent="hermes")
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["items"]] == ["hermes:smeta"]
    assert _list(client, headers, q="customx", label="other").json()["total"] == 0
    assert _list(client, headers, q="customx", agent="agy").json()["total"] == 0


def test_q_search_response_matches_legacy_pipeline(client, monkeypatch):
    """旧手順（全件 apply_state_override → フィルタ → 検索 → sort）と items/total が同値。"""
    now = time.time()
    for i in range(6):
        _insert_session(f"row{i}", f"needle item {i}", now - 10 + i, snippet="s" * 40)
    headers = _get_auth_headers(client)
    client.patch(
        "/api/v1/threads/hermes:row0/state",
        headers=headers,
        json={"custom_title": "needle relabeled", "labels": ["needle-label"], "pinned": True},
    )

    raw = M._load_raw_threads({"hermes", "agy", "opencode"})
    overrides = M.get_state_store().get_all_thread_states()
    legacy = [M.apply_state_override(t, overrides.get(t.id)) for t in raw]
    legacy = [t for t in legacy if t.agent == "hermes"]
    matches = si.search_thread_matches(legacy, "needle", {"hermes", "agy", "opencode"})
    assert matches.matched_ids is not None
    legacy = [t for t in legacy if t.id in matches.matched_ids]
    legacy.sort(key=lambda t: (1 if t.pinned else 0, M.parse_epoch(t.updated_at)), reverse=True)
    expected_ids = [t.id for t in legacy[:50]]
    expected_total = len(legacy)

    r = _list(client, headers, q="needle", agent="hermes", limit="50")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == expected_total
    assert [t["id"] for t in body["items"]] == expected_ids
    assert expected_ids[0] == "hermes:row0"  # pinned が先頭


def test_q_search_reuses_gzip_body(client, monkeypatch):
    now = time.time()
    for i in range(8):
        _insert_session(f"gzq{i}", f"needle gzip body {i}", now - 20 + i, snippet="長い抜粋。" * 30)
    headers = _get_auth_headers(client)
    gz_headers = {**headers, "Accept-Encoding": "gzip"}
    calls = {"n": 0}
    real = gzip.compress

    def spy(data, *a, **kw):
        calls["n"] += 1
        return real(data, *a, **kw)

    monkeypatch.setattr(M.gzip, "compress", spy)
    first = _list(client, gz_headers, q="needle")
    second = _list(client, gz_headers, q="needle")
    assert first.status_code == 200 and second.status_code == 200
    assert first.headers["content-encoding"] == "gzip"
    assert calls["n"] == 1
    plain = _list(client, {**headers, "Accept-Encoding": "identity"}, q="needle")
    assert first.content == plain.content
    assert second.content == plain.content


def test_scan_transcripts_matches_reference(tmp_path):
    brain = tmp_path / "brain"
    logs = brain / "conv1" / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    transcript = logs / "transcript.jsonl"
    transcript.write_text('{"type":"USER_INPUT","content":"hi"}\n', encoding="utf-8")
    (brain / "empty_conv").mkdir()
    (brain / "not_a_dir.txt").write_text("x", encoding="utf-8")

    index = si.AgySearchIndex(str(tmp_path / "search_index.db"))
    scans = index._scan_transcripts(str(brain))
    st = os.stat(str(transcript))
    assert scans == {"conv1": (st.st_mtime, st.st_size)}
