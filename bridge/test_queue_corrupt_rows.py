"""B199 (N2): run_queue の壊れた1行が復元・API 全体を巻き込まない。

B197 で active_runs / finished_runs / finished_run_history の壊れた行は読み飛ばす
ようにしたが、run_queue は対象外だった。list_run_queue_items() は
`int(dispatched or 0)` を全行に対して行い、1行でも非数値の dispatched があると
リスト全体が例外になり、起動時の RunQueue.attach() が何も復元せずに中断する
（＝再起動前のキュー項目が API からも消えたまま永久に dispatch されない）。
さらに attach() が壊れた thread_json 行を消す delete_run_queue_item() の失敗も
そのまま例外になり、同じく残りの行を復元しない。created_at が非数値の行は
attach() を素通りして to_dict() の datetime.fromtimestamp() で GET /queue が 500 になる。

固定する不変条件:
  1. list_run_queue_items() は壊れた行だけ読み飛ばして正常行を返す
  2. attach() は壊れた thread_json 行の削除に失敗しても正常行を復元する
  3. created_at が非数値の行は attach() で読み飛ばされ、QueueItem.to_dict() が落ちない
  4. 正常な行は従来どおり順序を保って復元される
"""

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:corruptq"


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(tid: str = THREAD_ID) -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-12T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _thread_json() -> str:
    return json.dumps(_thread().model_dump(mode="json"))


def _insert(db: str, item_id: str, message: str, created_at, thread_json, dispatched=0):  # noqa: ANN001
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO run_queue (id, thread_id, message, created_at, thread_json, dispatched) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, THREAD_ID, message, created_at, thread_json, dispatched),
        )


def test_list_run_queue_items_skips_corrupt_rows(tmp_path):
    """壊れた dispatched / created_at の1行で一覧全体が例外にならず、正常行だけ返す。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    _insert(db, "ok", "ok", 10.0, _thread_json())
    _insert(db, "bad_time", "bad_time", "not-a-number", _thread_json())
    _insert(db, "bad_flag", "bad_flag", 11.0, _thread_json(), dispatched="oops")

    rows = store.list_run_queue_items(include_dispatched=True)
    assert [r["message"] for r in rows] == ["ok"]
    assert rows[0]["created_at"] == 10.0
    assert rows[0]["dispatched"] == 0


def test_attach_survives_corrupt_thread_json_and_delete_failure(tmp_path, monkeypatch):
    """壊れた thread_json 行の削除が失敗しても、正常な項目は復元される。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    # 正常行は created_at の順（first → second）
    _insert(db, "good1", "first", 10.0, _thread_json())
    _insert(db, "bad", "corrupt", 15.0, "{not json")
    _insert(db, "good2", "second", 20.0, _thread_json())

    def _delete_boom(self, item_id):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(StateStore, "delete_run_queue_item", _delete_boom)

    loaded = RunQueue.attach(store)
    assert loaded == 2
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["first", "second"]


def test_attach_skips_non_numeric_created_at(tmp_path):
    """created_at が非数値の行は復元せず、キューの to_dict() が落ちない。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    _insert(db, "bad_time", "bad_time", "not-a-number", _thread_json())
    _insert(db, "good", "good", 10.0, _thread_json())

    assert RunQueue.attach(store) == 1
    items = RunQueue.items(THREAD_ID)
    assert [i["message"] for i in items] == ["good"]
    assert items[0]["position"] == 1
