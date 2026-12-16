import threading
import time
from functools import lru_cache
from typing import Callable, Dict, List, Literal, Optional, Tuple

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .detector import get_enabled_agents
from .hermes_settings import (
    VALID_REASONING_EFFORTS,
    apply_hermes_context_length,
    build_hermes_model_option,
    read_hermes_settings,
)
from .models import (
    ModelOption,
    ThreadMessage,
    ThreadSummary,
    WorkspaceBrowseEntry,
    WorkspaceBrowseResponse,
    WorkspaceOption,
)


# B137: 一覧/page 組み立ては同じタイムスタンプ文字列・epoch を1リクエストで何百回も
# 変換する（`/threads?limit=150` 実測: to_iso_utc 450回・parse_epoch 1051回）。
# 入力は DB の行由来の不変値で関数は純粋なので、値単位で結果をメモ化する
# （版管理は不要。DB が変われば新しい値が来る）。件数は上限付き。
@lru_cache(maxsize=8192)
def to_iso_utc(val) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            return val
    return str(val)


def _pid_alive(pid: int) -> bool:
    """pid が生きているか（EPERM は生存扱い）。"""
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _parse_start_ticks(value) -> Optional[int]:
    """DB から読んだ start_ticks を整数へ（B203: 壊れた値で adopt 全体を落とさない）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_started_at(value, fallback: float) -> float:
    """DB から読んだ started_at を安全に float へ（B206）。

    非数値・bool・NaN/Inf は観測時刻（fallback）へ倒す。壊れた1行の started_at で
    adopted run の終了記録（N1 通知）や起動時の adopt（N2 キュー復元）を止めない。
    B209: datetime で表現できない範囲外（1e30 等）も fallback へ倒す
    （`to_dict()` の `datetime.fromtimestamp()` が 500 になるため）。
    """
    if value is None or isinstance(value, bool):
        return fallback
    try:
        result = float(value)
    except (TypeError, ValueError):
        return fallback
    if result != result or result in (float("inf"), float("-inf")):
        return fallback
    try:
        datetime.fromtimestamp(result, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return fallback
    return result


def _parse_finished_at(value) -> Optional[float]:
    """DB から読んだ finished_at を検証する（B209）。不正なら None。

    finished_at は通知の差分APIの基準時刻なので、`started_at` のように現在時刻へ
    フォールバックすると存在しない時刻の完了を通知してしまう。範囲外・非有限は
    「読めない行」として None を返し、呼び出し側が行ごとスキップする。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    try:
        datetime.fromtimestamp(result, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return result


def _proc_start_ticks(pid: int) -> Optional[int]:
    """プロセス起動時刻（`/proc/<pid>/stat` の field 22 starttime、clock tick 単位）。読めなければ None。

    B82: pid は再利用されるので、pid の一致だけでは「再起動前の run」と「その pid を
    引き継いだ無関係なプロセス」を区別できない。pid + starttime はプロセスの一意な識別子
    （同じ pid を再利用した新プロセスは必ず starttime が異なる）。
    """
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            raw = f.read().decode("utf-8", "replace")
    except Exception:
        return None
    # comm (field 2) は ')' を含み得るので、最後の ')' より後ろ（field 3 以降）だけを分割する
    tail = raw.rsplit(")", 1)[-1].split()
    try:
        return int(tail[19])  # field 3 が tail[0] なので field 22 は index 19
    except (IndexError, ValueError):
        return None


@lru_cache(maxsize=16384)
def parse_epoch(val: Optional[str]) -> float:
    if not val:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def normalize_role(role: str) -> str:
    # notification は bridge が付ける role（main._retag_internal_notices）。
    # 遷移先の system に倒すと再正規化で内部通知が一般メッセージに化ける。
    if role in ("user", "assistant", "tool", "system", "thinking", "notification"):
        return role
    return "system"


def _clean_line(text: str, max_len: int) -> str:
    return " ".join((text or "").split())[:max_len]


# Hermes は context compaction のハンドオフ（要約）を role=user/assistant の通常メッセージ行として
# 保存する。本文は「[CONTEXT COMPACTION — REFERENCE ONLY] …」で始まる内部状態なので、
# Agent Inbox の会話には出さない（Hermes 自身も session_search 等で同じ接頭辞を除外している）。
# 尚、新形式は「[CONTEXT COMPACTION」，旧形式は「[CONTEXT SUMMARY]:」。
_COMPACTION_PREFIXES = ("[CONTEXT COMPACTION", "[CONTEXT SUMMARY]:")


def is_compaction_handoff(content: str) -> bool:
    """context compaction のハンドオフ行（会話に表示しない内部メッセージ）かどうか。"""
    return (content or "").lstrip(" \t\r\n").startswith(_COMPACTION_PREFIXES)


# 一覧・単票で同じ列と式を使う（件数やタイトル規則が経路でズレないように）。
# 空行（B87）と compaction ハンドオフは可視件数・タイトル・末尾プレビューの対象から外す。
_HERMES_VISIBLE_SQL = (
    "m.active = 1"
    " AND TRIM(COALESCE(m.content, '')) <> ''"
    " AND LTRIM(COALESCE(m.content, ''), ' ' || char(9) || char(10) || char(13))"
    " NOT LIKE '[CONTEXT COMPACTION%'"
    " AND LTRIM(COALESCE(m.content, ''), ' ' || char(9) || char(10) || char(13))"
    " NOT LIKE '[CONTEXT SUMMARY]:%'"
)
_HERMES_THREAD_SELECT = f"""
    SELECT
        s.id, s.display_name, s.title, s.cwd,
        s.last_activity_at, s.started_at, s.last_read_at,
        s.message_count, s.ended_at, s.archived, s.pinned,
        s.last_activity_description,
        (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id AND {_HERMES_VISIBLE_SQL}) AS visible_message_count,
        (SELECT m.content FROM messages m WHERE m.session_id = s.id AND {_HERMES_VISIBLE_SQL} AND m.role = 'user' ORDER BY m.id ASC LIMIT 1) AS first_user_msg,
        (SELECT m.content FROM messages m WHERE m.session_id = s.id AND {_HERMES_VISIBLE_SQL} AND m.role IN ('assistant', 'user') ORDER BY m.id DESC LIMIT 1) AS last_msg
    FROM sessions s
"""


# --- B128: 同じソースDB版なら同じ行を読み直さない（プロセス内メモ化） -----------
#
# アプリは一覧更新のたびに `/threads`(limit=150) `/stats` `/labels` を叩く。
# それぞれが毎回「ヘルメス state.db の全メッセージ集計」を新しい接続で読み直して
# いたため、DB が1バイトも変わっていない20秒周期のポーリングでも一覧だけで
# 19.7ms（hermes の visible_message_count 相関サブクエリ）を払っていた。
#
# ここでは「DBファイル（と -wal）の版」をキーに、**SQL の結果行だけ**を
# プロセス内に保持する。時間依存の値（status の running 判定など）は
# 呼び出し側が毎回 now から計算するので、キャッシュしても応答内容は変わらない。
# 版はクエリを投げる**前**に読む（読んだ後に書き込みが入った場合は次回ミスして
# 読み直す＝安全側。逆順にすると新しい版で古い行を固定してしまう）。
_ROW_CACHE_LOCK = threading.Lock()
_ROW_CACHE: Dict[Tuple[object, ...], list] = {}
_ROW_CACHE_MAX_ENTRIES = 24
_ROW_CACHE_MAX_ROWS = 4000


# --- B139: 単票取得（詳細・メッセージ）のたびに hermes state.db へ新規接続しない --
#
# 実DB（935MB・WAL）では、1行だけの `get_thread()` / 1セッションの `get_messages()` が
# 呼ばれるたびに `sqlite3.connect()` で新しい読み取り専用接続を作っていた。同じクエリを
# 既存接続で実行すると thread 0.047ms / messages 0.244ms なのに、新規接続だと
# 0.79ms / 0.98ms（実測 2026-12-15）＝接続ごとに SQLite がスキーマとページキャッシュを
# 読み直すコストが支配的だった。詳細（`/threads/{id}`）と `/messages` は毎回この2つを
# 呼ぶので、HTTP p50 の約半分（in-process 2.2ms 中 1.8ms）がここだった。
#
# スレッドローカルに読み取り専用接続を使い回す（スレッド間で接続を共有しないので
# ロック不要）。`isolation_level=None` で各 SELECT が独立トランザクションになり、
# 他プロセス（hermes）のコミットは次のクエリからそのまま見える。DB ファイルが
# 入れ替わった（dev/ino が変わった）時だけ接続を張り直す。
_READ_CONN_LOCAL = threading.local()
_READ_CONN_MAX_FILES = 8


def _read_only_connection(db_path: str) -> sqlite3.Connection:
    """そのスレッド用の読み取り専用接続を再利用して返す（B139）。"""
    st = os.stat(db_path)
    key = (st.st_dev, st.st_ino)
    cached = getattr(_READ_CONN_LOCAL, "conns", None)
    if cached is None:
        cached = {}
        _READ_CONN_LOCAL.conns = cached
    hit = cached.get(db_path)
    if hit is not None and hit[0] == key:
        return hit[1]
    if hit is not None:
        try:
            hit[1].close()
        except Exception:
            pass
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if len(cached) >= _READ_CONN_MAX_FILES:
        for other in list(cached):
            if other != db_path:
                try:
                    cached[other][1].close()
                except Exception:
                    pass
        cached.clear()
    cached[db_path] = (key, conn)
    return conn


def _db_version(db_path: str) -> Tuple:
    """DB と WAL の (inode, mtime_ns, size)。他プロセスの書き込みを検出する版番号。"""
    version = []
    for path in (db_path, f"{db_path}-wal"):
        try:
            st = os.stat(path)
            version.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            version.append(None)
    return tuple(version)


def _cached_rows(key: Tuple[object, ...], db_path: str, sql: str, params: tuple = (), timeout: float = None) -> list:
    """`sql` の結果行を DB 版つきでメモ化して返す（B128）。

    返す行は sqlite3.Row（読み取り専用）。呼び出し側は行からモデルを組み立てる
    だけなので、キャッシュしても応答は同一になる。
    """
    full_key = (key, db_path, _db_version(db_path))
    with _ROW_CACHE_LOCK:
        hit = _ROW_CACHE.get(full_key)
    if hit is not None:
        return hit

    if timeout is not None:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    if len(rows) <= _ROW_CACHE_MAX_ROWS:
        with _ROW_CACHE_LOCK:
            if len(_ROW_CACHE) >= _ROW_CACHE_MAX_ENTRIES:
                _ROW_CACHE.clear()
            _ROW_CACHE[full_key] = rows
    return rows


def clear_row_cache() -> None:
    """メモ化を捨てる（テスト・DB差し替え用）。"""
    with _ROW_CACHE_LOCK:
        _ROW_CACHE.clear()
    clear_thread_cache()
    clear_flag_cache()
    clear_message_cache()


# --- B143: メッセージ一覧（get_messages）もソースの版が同じ間は再パースしない ------
#
# 詳細（/threads/{id}）と /messages（ページング含む）は毎回 get_messages() で
# そのスレッドの全メッセージを読み直す。アプリは実行中スレッドを2.5秒ごとに詳細取得し、
# ページングでは後半ページごとに全件を再度読むため、実測（実DB・2026-12-15）:
#   agy 1430メッセージの詳細 = 21.7ms（transcript.jsonl 2.9MB を毎回 json.loads）
#   opencode 36メッセージの詳細 = 12.1ms（part 1.1MB の JSON を毎回パース）
#   hermes 212メッセージの詳細 = 5.1ms（SQL 全件 + pydantic 構築）
# ソース（sqlite ファイル or transcript.jsonl）の版が変わらない間は、組み立て済みの
# ThreadMessage を使い回す。版は既存の `_db_version`（DB+WAL）とファイル stat を使うので、
# 書き換え・追記があれば必ず作り直す（内容が古いまま返ることはない）。
_MESSAGE_CACHE_LOCK = threading.Lock()
# (key, version) -> List[ThreadMessage]
_MESSAGE_CACHE: Dict[Tuple[object, ...], list] = {}
_MESSAGE_CACHE_MAX_ENTRIES = 16
_MESSAGE_CACHE_MAX_ITEMS = 4000
_MESSAGE_CACHE_MAX_CHARS = 4_000_000


def clear_message_cache() -> None:
    """メッセージ一覧のメモ化を捨てる（テスト・DB差し替え用）。"""
    with _MESSAGE_CACHE_LOCK:
        _MESSAGE_CACHE.clear()


def _file_version(path: str) -> Tuple:
    """ファイルの (inode, mtime_ns, size)。transcript.jsonl の追記を検出する版番号。"""
    try:
        st = os.stat(path)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return (None, None, None)


def _cached_messages(key: Tuple[object, ...], version: Tuple, build) -> List[ThreadMessage]:
    """1スレッド分の ThreadMessage 一覧をソースの版つきでメモ化して返す。"""
    full_key = (key, version)
    with _MESSAGE_CACHE_LOCK:
        hit = _MESSAGE_CACHE.get(full_key)
    if hit is not None:
        return list(hit)
    messages = build()
    total_chars = sum(len(m.content or "") for m in messages)
    if len(messages) <= _MESSAGE_CACHE_MAX_ITEMS and total_chars <= _MESSAGE_CACHE_MAX_CHARS:
        with _MESSAGE_CACHE_LOCK:
            if len(_MESSAGE_CACHE) >= _MESSAGE_CACHE_MAX_ENTRIES:
                _MESSAGE_CACHE.clear()
            _MESSAGE_CACHE[full_key] = messages
    return list(messages)


# --- B138: /stats・/labels 用の軽量一覧（id＋フラグ）も DB 版が同じ間は作り直さない ---
#
# B128 で SQL の結果行は DB 版つきでメモ化したが、行 → dict（実DB 2768件）の変換は
# /stats と /labels が呼ばれるたびにやり直していた（実DBコピー実測内訳:
# hermes 0.70ms / agy 0.40ms / opencode 0.04ms ＋ agent 付け替え 0.23ms ＝ 約1.37ms/回）。
# アプリは20秒周期で /threads・/stats・/labels を叩くので、DBが変わっていない回は
# 同じ dict 列を作り直しているだけだった。
#
# 時間依存なのは hermes の status（未終了かつ直近120秒に動きがあれば running）だけ。
# キャッシュには「build 時に running だった行の (index, last_activity_at)」を一緒に持ち、
# ヒット時はその行だけ now で再評価する（idle→running は DB 書き込みが無い限り起きない）。
# 返す dict はキャッシュ本体と共有なので、呼び出し側は書き換えないこと（読み取り専用）。
_FLAG_CACHE_LOCK = threading.Lock()
# (key, db_path, version) -> (flags, [(index, last_activity_at), ...])
_FLAG_CACHE: Dict[Tuple[object, ...], Tuple[list, list]] = {}
_FLAG_CACHE_MAX_ENTRIES = 8


def clear_flag_cache() -> None:
    """軽量一覧（/stats・/labels 用）のメモ化を捨てる（テスト・DB差し替え用）。"""
    with _FLAG_CACHE_LOCK:
        _FLAG_CACHE.clear()


def _put_flag_cache(key: Tuple[object, ...], flags: list, running: list) -> None:
    with _FLAG_CACHE_LOCK:
        if len(_FLAG_CACHE) >= _FLAG_CACHE_MAX_ENTRIES:
            _FLAG_CACHE.clear()
        _FLAG_CACHE[key] = (flags, running)


def _cached_flag_dicts(key: Tuple[object, ...], db_path: str, version: Tuple, build) -> List[dict]:
    """時間依存の無いアダプタの Flags 一覧を DB 版つきでメモ化する（B138）。"""
    full_key = (key, db_path, version)
    with _FLAG_CACHE_LOCK:
        hit = _FLAG_CACHE.get(full_key)
    if hit is not None:
        return list(hit[0])
    flags = build()
    _put_flag_cache(full_key, flags, [])
    return list(flags)


# --- B130: 組み立て済み ThreadSummary も DB 版が同じ間は使い回す -------------------
#
# B128 で「SQL の結果行」は DB 版つきでメモ化したが、行 → ThreadSummary の変換
# （タイトルの組み立て・ISO 時刻化・pydantic 検証）は毎回やり直していた。
# 検索（`?q=`）はフィルタが本文に依存するため LIMIT 押し込みが効かず全件列挙
# （`_load_raw_threads`）を通るので、その 1 リクエストごとに
# hermes 25.5ms / agy 11.2ms / opencode 51.1ms（opencode は `part` の JSON 集計 SQL も
# 毎回実行）＝ 合計 90ms を払っていた（実DBコピー・2026-12-14 実測。`?q=the` 232ms のうち）。
#
# キャッシュは「行」ではなく「組み立て済みモデル」。時間依存なのは hermes の `status`
# （未終了かつ直近120秒に動きがあれば running）だけなので、ヒット時は
# `refresh`（行由来の入力から status を計算し直す関数）を通してから返す。
# 他のフィールド（unread/archived/starred/本文抜粋/件数）は SQL 結果だけから決まり、
# その SQL は DB 版が変われば必ず引き直される（＝応答内容は従来と一致）。
_THREAD_CACHE_LOCK = threading.Lock()
# key -> (summaries, refresh)
_THREAD_CACHE: Dict[Tuple[object, ...], Tuple[list, Optional[Callable[[list], list]]]] = {}
# B132: ページ組み立て用の `get_threads(ids=...)` も同じキャッシュに載せる。ids ごとに
# 1エントリ増える（アプリの limit=50/150 程度で数エントリ）ので上限を広げる。
_THREAD_CACHE_MAX_ENTRIES = 24
_THREAD_CACHE_MAX_ITEMS = 6000


def clear_thread_cache() -> None:
    """組み立て済み ThreadSummary のメモ化を捨てる（テスト・DB差し替え用）。"""
    with _THREAD_CACHE_LOCK:
        _THREAD_CACHE.clear()
    clear_hermes_page_cache()


def _cached_thread_summaries(key: Tuple[object, ...], db_path: str, build) -> List[ThreadSummary]:
    """全件列挙の ThreadSummary を DB 版つきでメモ化して返す（B130）。

    `build()` は `(summaries, refresh)` を返す。`refresh(summaries)` は現在時刻で
    時間依存フィールドを作り直した新しいリストを返す（変更が無ければ同じリスト）。
    呼び出し側には毎回リストのコピーを渡す（キャッシュ本体を呼び出し側の
    追加・並べ替えから守る）。
    """
    full_key = (key, db_path, _db_version(db_path))
    with _THREAD_CACHE_LOCK:
        entry = _THREAD_CACHE.get(full_key)
    if entry is not None:
        summaries, refresh = entry
        if refresh is not None:
            new_summaries = refresh(summaries)
            if new_summaries is not summaries:
                with _THREAD_CACHE_LOCK:
                    _THREAD_CACHE[full_key] = (new_summaries, refresh)
                summaries = new_summaries
        return list(summaries)

    summaries, refresh = build()
    if len(summaries) <= _THREAD_CACHE_MAX_ITEMS:
        with _THREAD_CACHE_LOCK:
            if len(_THREAD_CACHE) >= _THREAD_CACHE_MAX_ENTRIES:
                _THREAD_CACHE.clear()
            _THREAD_CACHE[full_key] = (summaries, refresh)
    return list(summaries)


def _hermes_thread_status(ended_at, last_activity_at, now: float) -> Literal["running", "idle"]:
    """hermes の status: 未終了かつ直近120秒に動きがあれば running（B130 で切り出し）。"""
    if ended_at is None and last_activity_at and (now - float(last_activity_at)) < 120:
        return "running"
    return "idle"


def _build_hermes_threads(rows) -> tuple:
    """全件列挙ぶんの ThreadSummary と「時間依存フィールドの作り直し関数」（B130）。

    status だけが now 依存なので、キャッシュヒット時は行由来の入力
    （ended_at, last_activity_at）から status を計算し直す。DB が変わらない間は
    この入力も変わらないため、120秒のしきい値を跨いだ時だけ model_copy が走る。
    """
    now = time.time()
    summaries = [_hermes_thread_from_row(row, now) for row in rows]
    inputs = [(row["ended_at"], row["last_activity_at"]) for row in rows]

    def refresh(cached: List[ThreadSummary]) -> List[ThreadSummary]:
        current = time.time()
        updated = None
        for i, (ended_at, last_activity_at) in enumerate(inputs):
            status = _hermes_thread_status(ended_at, last_activity_at, current)
            if cached[i].status != status:
                if updated is None:
                    updated = list(cached)
                updated[i] = cached[i].model_copy(update={"status": status})
        return updated if updated is not None else cached

    return summaries, refresh


def _hermes_thread_from_row(row, now: float) -> ThreadSummary:
    """1行（sessions + 本文抜粋）を ThreadSummary に変換する。"""
    sid = str(row["id"])
    title = (
        row["display_name"]
        or row["title"]
        or _clean_line(row["first_user_msg"] or "", 60)
        or f"Hermes {sid[:12]}"
    )
    snippet = _clean_line(row["last_activity_description"] or row["last_msg"] or "", 120)
    last_act = row["last_activity_at"]
    status = _hermes_thread_status(row["ended_at"], last_act, now)
    msg_count = int(row["visible_message_count"] or 0)
    unread = (row["last_read_at"] is None) and (msg_count > 0)
    return ThreadSummary(
        id=f"hermes:{sid}",
        agent="hermes",
        external_id=sid,
        title=title,
        snippet=snippet,
        status=status,
        workspace=row["cwd"] or "",
        updated_at=to_iso_utc(last_act or row["started_at"]),
        unread=unread,
        starred=bool(row["pinned"]),
        archived=bool(row["archived"]),
        labels=[],
        message_count=msg_count,
    )


# --- B148: 一覧1ページ分の hermes ThreadSummary を「セッション単位の版」で使い回す ----
#
# アプリの20秒リフレッシュ `GET /threads?limit=150&include_archived=true` は、hermes DB の
# 版が変わる（＝他セッションへの1行の書き込みでも変わる）たびに、ページ分の行を
# `_HERMES_THREAD_SELECT` で読み直していた。この SQL は top150 セッションの
# `visible_message_count`（active=1 かつ content 非空白の COUNT）のために active 約17k行の
# content を読み、実DBコピー実測で1回 17〜21ms かかる。エージェント実行中は書き込みが
# 続くので、20秒ポーリングがほぼ毎回このコストを払っていた
# （ライブ実測: 版が同じ warm 3.3ms / DB が変わった回 25〜47ms、20サンプル中2回）。
#
# 各セッションの ThreadSummary は「sessions 行の値」と「メッセージ由来の値
# （visible_message_count / first_user_msg / last_msg）」だけで決まる。メッセージ由来の値は
#   - active=1 のメッセージ id 集合（group_concat）: INSERT/DELETE/active 切替を検出
#   - sessions.transcript_revision: hermes の `messages_transcript_revision_update` トリガが
#     content/role などの書き換えで +1 する（UPDATE のみ・INSERT は上の id 集合が拾う）
# の組で完全に決まるため、ページ内で変わったセッションだけ expensive な SELECT を回し、
# 残りは前回組み立てた ThreadSummary を再利用する。旧スキーマ（列/トリガが無い）は
# 従来どおり全件 SELECT にフォールバックする。
_HERMES_PAGE_CACHE_LOCK = threading.Lock()
_HERMES_PAGE_CACHE_MAX = 4000
# (db_path, session_id) -> (sig, summary, ended_at, last_activity_at)
_HERMES_PAGE_CACHE: Dict[Tuple[str, str], tuple] = {}
_HERMES_PAGE_SESSION_COLS = (
    "display_name",
    "title",
    "cwd",
    "last_activity_at",
    "started_at",
    "last_read_at",
    "message_count",
    "ended_at",
    "archived",
    "pinned",
    "last_activity_description",
)
_HERMES_PAGE_SESSION_SELECT = (
    "SELECT s.id, s.display_name, s.title, s.cwd, s.last_activity_at, s.started_at,"
    " s.last_read_at, s.message_count, s.ended_at, s.archived, s.pinned,"
    " s.last_activity_description, s.transcript_revision"
    " FROM sessions s"
)


def clear_hermes_page_cache() -> None:
    """ページ分 ThreadSummary のセッション単位キャッシュを捨てる（テスト・DB差し替え用）。"""
    with _HERMES_PAGE_CACHE_LOCK:
        _HERMES_PAGE_CACHE.clear()


def _hermes_page_has_revision(db_path: str) -> bool:
    """`transcript_revision` 列とそれを進めるトリガがあるか（無ければ従来経路へ）。"""
    try:
        conn = _read_only_connection(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
        if "transcript_revision" not in cols:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='trigger'"
                " AND name='messages_transcript_revision_update'"
            ).fetchone()
            is not None
        )
    except Exception:
        return False


def _hermes_page_cache_put(db_path: str, sid: str, entry: tuple) -> None:
    with _HERMES_PAGE_CACHE_LOCK:
        if len(_HERMES_PAGE_CACHE) >= _HERMES_PAGE_CACHE_MAX and (db_path, sid) not in _HERMES_PAGE_CACHE:
            # 最も古い1件を落とす（dict は挿入順）
            oldest = next(iter(_HERMES_PAGE_CACHE))
            _HERMES_PAGE_CACHE.pop(oldest, None)
        _HERMES_PAGE_CACHE[(db_path, sid)] = entry


def _hermes_page_build(db_path: str, id_list: List[str]) -> Tuple[list, Callable]:
    """ids 経路（一覧1ページ分）の ThreadSummary をセッション単位の版つきで組み立てる。

    返り値は `_build_hermes_threads()` と同じ `(summaries, refresh)` の形。
    """
    if not _hermes_page_has_revision(db_path):
        placeholders = ",".join("?" for _ in id_list)
        sql = (
            _HERMES_THREAD_SELECT
            + f" WHERE s.id IN ({placeholders}) AND COALESCE(s.hidden, 0) = 0"
        )
        rows = _cached_rows(
            ("hermes:get_threads:ids", tuple(id_list)), db_path, sql, tuple(id_list)
        )
        return _build_hermes_threads(rows)

    placeholders = ",".join("?" for _ in id_list)
    session_rows = _cached_rows(
        ("hermes:page_sessions", tuple(id_list)),
        db_path,
        _HERMES_PAGE_SESSION_SELECT
        + f" WHERE s.id IN ({placeholders}) AND COALESCE(s.hidden, 0) = 0",
        tuple(id_list),
    )
    sig_rows = _cached_rows(
        ("hermes:page_active_ids", tuple(id_list)),
        db_path,
        "SELECT session_id, group_concat(id) AS ids FROM messages"
        f" WHERE session_id IN ({placeholders}) AND active = 1 GROUP BY session_id",
        tuple(id_list),
    )
    active_by_sid = {row["session_id"]: (row["ids"] or "") for row in sig_rows}
    session_by_sid = {str(row["id"]): row for row in session_rows}
    ordered_ids = [sid for sid in dict.fromkeys(id_list) if sid in session_by_sid]

    sigs: Dict[str, tuple] = {}
    for sid in ordered_ids:
        row = session_by_sid[sid]
        sigs[sid] = (
            tuple(row[col] for col in _HERMES_PAGE_SESSION_COLS),
            row["transcript_revision"],
            active_by_sid.get(sid, ""),
        )

    entries: Dict[str, ThreadSummary] = {}
    missing: List[str] = []
    with _HERMES_PAGE_CACHE_LOCK:
        for sid in ordered_ids:
            hit = _HERMES_PAGE_CACHE.get((db_path, sid))
            if hit is not None and hit[0] == sigs[sid]:
                entries[sid] = hit[1]
            else:
                missing.append(sid)

    if missing:
        mph = ",".join("?" for _ in missing)
        sql = (
            _HERMES_THREAD_SELECT
            + f" WHERE s.id IN ({mph}) AND COALESCE(s.hidden, 0) = 0"
        )
        rows = _cached_rows(
            ("hermes:page_thread_rows", tuple(missing)), db_path, sql, tuple(missing)
        )
        now = time.time()
        for row in rows:
            sid = str(row["id"])
            if sid not in sigs:
                continue
            summary = _hermes_thread_from_row(row, now)
            entries[sid] = summary
            _hermes_page_cache_put(
                db_path,
                sid,
                (sigs[sid], summary, row["ended_at"], row["last_activity_at"]),
            )

    kept_ids = [sid for sid in ordered_ids if sid in entries]
    summaries = [entries[sid] for sid in kept_ids]
    inputs = [
        (session_by_sid[sid]["ended_at"], session_by_sid[sid]["last_activity_at"])
        for sid in kept_ids
    ]

    def refresh(cached: List[ThreadSummary]) -> List[ThreadSummary]:
        current = time.time()
        updated = None
        for i, (ended_at, last_activity_at) in enumerate(inputs):
            status = _hermes_thread_status(ended_at, last_activity_at, current)
            if cached[i].status != status:
                if updated is None:
                    updated = list(cached)
                updated[i] = cached[i].model_copy(update={"status": status})
        return updated if updated is not None else cached

    return summaries, refresh


class HermesAdapter:
    @staticmethod
    def list_page_meta(limit: int) -> List[dict]:
        """一覧の上位 `limit` 件の (id, updated_at) だけを返す軽量経路（B127）。

        `get_threads()` は1行ごとに相関サブクエリ3本（本文抜粋）を回すので、
        「全体のページに残るのはどのスレッドか」を決めるだけの用途には重すぎる。
        ORDER BY は `get_threads()` と同じにして、返す id の並びが
        `get_threads(limit)` の先頭と一致することをテストで固定する。
        """
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return []
        rows = _cached_rows(
            ("hermes:list_page_meta", int(limit)),
            db_path,
            """
            SELECT s.id, s.last_activity_at, s.started_at
            FROM sessions s
            WHERE COALESCE(s.hidden, 0) = 0
            ORDER BY COALESCE(s.last_activity_at, s.started_at) DESC
            LIMIT ?
            """,
            (int(limit),),
        )
        # updated_at は get_threads() と同じ式（`last_act or started_at`）で作り、
        # 並び順の比較に使う値が経路でズレないようにする。
        return [
            {
                "id": f"hermes:{row['id']}",
                "external_id": str(row["id"]),
                "agent": "hermes",
                "updated_at": to_iso_utc(row["last_activity_at"] or row["started_at"]),
            }
            for row in rows
        ]

    @staticmethod
    def get_threads(
        limit: Optional[int] = None, ids: Optional[List[str]] = None
    ) -> List[ThreadSummary]:
        """一覧用の全セッション（`limit` 指定時は更新の新しい順にその件数だけ）。

        `ids`（external_id の列）を渡すと、その主キーだけを引く（B127 のページ組み立て用）。
        """
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return []
        if ids is not None:
            if not ids:
                return []
            id_list = [str(i) for i in ids]
            # B148: DB 版が変わっても変わっていないセッションは再構築しない
            return _cached_thread_summaries(
                ("hermes:threads:ids", tuple(id_list)),
                db_path,
                lambda: _hermes_page_build(db_path, id_list),
            )
        else:
            sql = _HERMES_THREAD_SELECT + """
                WHERE COALESCE(s.hidden, 0) = 0
                ORDER BY COALESCE(s.last_activity_at, s.started_at) DESC
                """
            params: tuple = ()
            if limit is not None:
                sql += " LIMIT ?"
                params = (int(limit),)
            rows = _cached_rows(
                ("hermes:get_threads", None if limit is None else int(limit)),
                db_path,
                sql,
                params,
            )

        now = time.time()
        if ids is None and limit is None:
            # B130: 全件列挙は DB 版が同じ間、組み立て済みモデルを使い回す
            # （検索 `?q=` 等の全列挙経路が毎回 1356 件ぶんの変換を払っていた）。
            return _cached_thread_summaries(
                ("hermes:threads",),
                db_path,
                lambda: _build_hermes_threads(rows),
            )
        if ids is not None:
            # B132: ページ組み立て（`_load_page_threads`）は `get_threads(ids=...)` で
            # 上位150件ぶんの ThreadSummary を毎回作り直していた。DB 版が同じ間は
            # 組み立て済みモデルを使い回す（全件列挙 B130 と同じ仕組み・同じ refresh）。
            return _cached_thread_summaries(
                ("hermes:threads:ids", tuple(str(i) for i in ids)),
                db_path,
                lambda: _build_hermes_threads(rows),
            )
        return [_hermes_thread_from_row(row, now) for row in rows]

    @staticmethod
    def count_threads() -> int:
        """一覧と同じ条件のスレッド数だけを返す（件数専用・本文は読まない）。

        `GET /api/v1/health` は認証不要の公開エンドポイントで、以前は件数のために
        `get_threads()` を3エージェント分呼んでいた。実DB（hermes 1327セッション・
        69kメッセージ・state.db 935MB）では1リクエスト 217ms かかり、うち52msが
        `visible_message_count` の相関サブクエリ（メッセージ行の読み出し）だった。
        認証なしで 217ms の重い処理を叩ける＝スレッドプールを埋めて N1通知/N2キューの
        応答を遅らせられるため、件数だけを数える軽量経路を用意する。
        """
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return 0
        row = _cached_rows(
            ("hermes:count_threads",),
            db_path,
            "SELECT COUNT(*) FROM sessions s WHERE COALESCE(s.hidden, 0) = 0",
        )[0]
        return int(row[0] or 0)

    @staticmethod
    def list_thread_flags() -> List[dict]:
        """件数集計用の軽量一覧（id と状態フラグだけ・本文やタイトルは読まない）。

        `GET /api/v1/stats` と `GET /api/v1/labels` は件数しか要らないのに
        `get_threads()` を回していたため、一覧と同じコストを毎回払っていた
        （実DB 2742スレッドで hermes 97ms / opencode 52ms / 合計 約170ms）。
        アプリは一覧更新のたびに /threads + /stats + /labels を叩くので、
        同じ全走査を3回していた（実測 2026-12-14: /stats p50 325ms / /labels 197ms）。

        ここでは `visible_message_count` の COUNT を EXISTS に置き換える
        （実測 56ms → 4ms。件数が要るのは一覧だけなので、集計では「1件以上ある」で足りる）。
        返すフラグは `get_threads()` が ThreadSummary に載せる値と同じ意味にする:
        - archived: bool(sessions.archived)
        - unread: last_read_at IS NULL かつ本文のあるメッセージが1件以上
        - starred: bool(sessions.pinned)（hermes の `pinned` フィールドは常に False）
        - status: 未終了かつ直近120秒に動きがあれば "running"
        """
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return []
        # B138: 版はクエリの前に読む（後で読むと、クエリ後に書き込みが入った時に
        # 古い行を新しい版のキャッシュへ固定してしまう）。
        version = _db_version(db_path)
        rows = _cached_rows(
            ("hermes:list_thread_flags",),
            db_path,
            f"""
            SELECT
                s.id, s.archived, s.pinned, s.last_read_at, s.ended_at, s.last_activity_at,
                (SELECT 1 FROM messages m
                 WHERE m.session_id = s.id AND {_HERMES_VISIBLE_SQL}
                 LIMIT 1) AS has_visible
            FROM sessions s
            WHERE COALESCE(s.hidden, 0) = 0
            """,
        )

        full_key = (("hermes:list_thread_flags:built",), db_path, version)
        with _FLAG_CACHE_LOCK:
            hit = _FLAG_CACHE.get(full_key)
        if hit is not None:
            flags, running = hit
            now = time.time()
            expired = [idx for idx, last_act in running if (now - float(last_act)) >= 120]
            if not expired:
                return list(flags)
            # 120秒窓を外れた行だけ status を idle に落とす（共有 dict は書き換えない）
            expired_set = set(expired)
            updated = [
                ({**f, "status": "idle"} if i in expired_set else f)
                for i, f in enumerate(flags)
            ]
            still_running = [(i, la) for i, la in running if i not in expired_set]
            _put_flag_cache(full_key, updated, still_running)
            return list(updated)

        now = time.time()
        flags = []
        running = []
        for row in rows:
            last_act = row["last_activity_at"]
            is_running = (
                row["ended_at"] is None
                and last_act is not None
                and (now - float(last_act)) < 120
            )
            if is_running:
                running.append((len(flags), last_act))
            flags.append({
                "id": f"hermes:{row['id']}",
                "agent": "hermes",
                "archived": bool(row["archived"]),
                "unread": row["last_read_at"] is None and row["has_visible"] is not None,
                "starred": bool(row["pinned"]),
                "status": "running" if is_running else "idle",
            })
        _put_flag_cache(full_key, flags, running)
        return list(flags)

    @staticmethod
    def get_thread(session_id: str) -> Optional[ThreadSummary]:
        """1スレッドだけを主キー検索で返す（_find_thread の高速経路）。

        一覧用の SELECT は全セッションに対して相関サブクエリ3本を回すため、
        `GET /threads/{id}` や `/messages` のような単票取得でも一覧相当のコスト
        （実DB 1310セッションで実測 SQL 64ms・モデル構築込み約95ms）を払っていた。
        WHERE を主キーに絞れば INDEX 1本で終わる（実測 0.1ms 未満）。
        返す内容は get_threads() の該当行と一致させる（同じ SELECT と変換関数）。
        """
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return None
        # B139: 新規接続を毎回張ると SQLite のスキーマ読込だけで約0.7ms かかる。
        conn = _read_only_connection(db_path)
        row = conn.execute(
            _HERMES_THREAD_SELECT + " WHERE s.id = ? AND COALESCE(s.hidden, 0) = 0",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        return _hermes_thread_from_row(row, time.time())

    @staticmethod
    def get_messages(session_id: str) -> List[ThreadMessage]:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return []
        # B143: DB版が変わらない間は組み立て済みメッセージを使い回す
        # （詳細・/messages・実行中2.5秒ポーリング・ページングが毎回全件を読み直していた）。
        return _cached_messages(
            ("hermes:messages", db_path, session_id),
            _db_version(db_path),
            lambda: HermesAdapter._get_messages_uncached(db_path, session_id),
        )

    @staticmethod
    def _get_messages_uncached(db_path: str, session_id: str) -> List[ThreadMessage]:
        # B139: 接続の再利用（上の get_thread と同じ理由）。
        conn = _read_only_connection(db_path)
        rows = conn.execute(
            """
            SELECT id, role, content, tool_name, timestamp
            FROM messages
            WHERE session_id = ? AND active = 1
            ORDER BY id ASC
            """,
            (session_id,),
        ).fetchall()

        # context compaction のハンドオフは内部状態なので会話には返さない
        # （_HERMES_THREAD_SELECT の可視件数・タイトルからも同じ基準で除外している）。
        return [
            ThreadMessage(
                id=str(row["id"]),
                role=normalize_role(row["role"] or "system"),
                content=row["content"] or "",
                tool_name=row["tool_name"],
                timestamp=to_iso_utc(row["timestamp"]),
            )
            for row in rows
            if not is_compaction_handoff(row["content"])
        ]

    @staticmethod
    def mark_idle(session_id: str) -> None:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            return
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            conn.execute(
                "UPDATE sessions SET ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                (time.time(), session_id),
            )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def rewind_to_message(session_id: str, message_id: str, inclusive: bool = False) -> int:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
        if not os.path.exists(db_path):
            raise FileNotFoundError("Hermes state database not found")
        try:
            target_id = int(message_id)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid message_id for Hermes rewind: {message_id}")

        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            cur = conn.execute(
                "SELECT id FROM messages WHERE session_id = ? AND id = ? AND active = 1",
                (session_id, target_id),
            )
            if cur.fetchone() is None:
                raise LookupError(f"Active message {message_id} not found in session {session_id}")

            op = ">=" if inclusive else ">"
            res = conn.execute(
                f"UPDATE messages SET active = 0 WHERE session_id = ? AND active = 1 AND id {op} ?",
                (session_id, target_id),
            )
            removed = res.rowcount if res.rowcount is not None and res.rowcount >= 0 else 0
            cnt_row = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ? AND active = 1",
                (session_id,),
            ).fetchone()
            new_count = int(cnt_row[0]) if cnt_row else 0
            now = time.time()
            conn.execute(
                """
                UPDATE sessions
                SET message_count = ?,
                    rewind_count = COALESCE(rewind_count, 0) + 1,
                    last_activity_at = ?,
                    ended_at = COALESCE(ended_at, ?)
                WHERE id = ?
                """,
                (new_count, now, now, session_id),
            )
            conn.commit()
            return removed
        finally:
            conn.close()


class AgyAdapter:
    @staticmethod
    def _summaries_db_path() -> str:
        return os.path.expanduser(
            os.environ.get("AGY_SUMMARIES_DB", "~/.gemini/antigravity-cli/conversation_summaries.db")
        )

    @staticmethod
    def list_page_meta(limit: int) -> List[dict]:
        """一覧の上位 `limit` 件の (id, updated_at) だけを返す軽量経路（B127）。

        詳細は HermesAdapter.list_page_meta のコメント参照。ORDER BY は
        `get_threads()` と同じにして、並びが一致することをテストで固定する。
        """
        db_path = AgyAdapter._summaries_db_path()
        if not os.path.exists(db_path):
            return []
        rows = _cached_rows(
            ("agy:list_page_meta", int(limit)),
            db_path,
            """
            SELECT conversation_id, last_modified_time
            FROM conversation_summaries
            WHERE COALESCE(parent_conversation_id, '') = ''
            ORDER BY last_modified_time DESC
            LIMIT ?
            """,
            (int(limit),),
        )
        return [
            {
                "id": f"agy:{row['conversation_id']}",
                "external_id": str(row["conversation_id"]),
                "agent": "agy",
                "updated_at": to_iso_utc(row["last_modified_time"]),
            }
            for row in rows
        ]

    @staticmethod
    def get_threads(
        limit: Optional[int] = None, ids: Optional[List[str]] = None
    ) -> List[ThreadSummary]:
        """一覧用の会話（`limit` 指定時は更新の新しい順にその件数だけ）。

        `ids`（conversation_id の列）を渡すと、その会話だけを引く（B127 のページ組み立て用）。
        """
        db_path = AgyAdapter._summaries_db_path()
        if not os.path.exists(db_path):
            return []
        if ids is None and limit is None:
            # B130: 全件列挙は DB 版が同じ間、組み立て済みモデルを使い回す
            # （agy の status は行の status 列から決まり now に依存しない）。
            return _cached_thread_summaries(
                ("agy:threads",),
                db_path,
                lambda: (AgyAdapter._get_threads_uncached(db_path, None, None), None),
            )
        if ids is not None:
            # B132: ページ組み立て用の ids 検索も DB 版が同じ間はモデルを使い回す。
            return _cached_thread_summaries(
                ("agy:threads:ids", tuple(str(i) for i in ids)),
                db_path,
                lambda: (AgyAdapter._get_threads_uncached(db_path, None, ids), None),
            )
        return AgyAdapter._get_threads_uncached(db_path, limit, ids)

    @staticmethod
    def _thread_from_row(row) -> ThreadSummary:
        """1行（conversation_summaries）を ThreadSummary に変換する（一覧/単票で共用）。"""
        cid = str(row["conversation_id"])
        preview = row["preview"] or ""
        title = row["title"] or _clean_line(preview, 60) or f"agy {cid[:8]}"
        snippet = _clean_line(preview, 120)
        raw_status = (row["status"] or "").upper()
        if "ERROR" in raw_status:
            mapped_status = "error"
        elif raw_status == "CASCADE_RUN_STATUS_RUNNING" or row["not_fully_idle"] == 1:
            mapped_status = "running"
        else:
            mapped_status = "idle"

        workspace = ""
        raw_ws = row["workspace_uris"] or ""
        if raw_ws:
            try:
                parsed = json.loads(raw_ws)
                if isinstance(parsed, list) and parsed:
                    first = parsed[0]
                    uri = first.get("uri", "") if isinstance(first, dict) else str(first)
                    workspace = uri.replace("file://", "")
            except Exception:
                workspace = raw_ws

        return ThreadSummary(
            id=f"agy:{cid}",
            agent="agy",
            external_id=cid,
            title=title,
            snippet=snippet,
            status=mapped_status,
            workspace=workspace,
            updated_at=to_iso_utc(row["last_modified_time"]),
            unread=False,
            starred=False,
            archived=False,
            labels=[],
            message_count=int(row["step_count"] or 0),
        )

    @staticmethod
    def get_thread(conversation_id: str) -> Optional[ThreadSummary]:
        """単票を conversation_id 検索で引く（B172）。

        一覧（`get_threads()`）は 1204 件の JSON パース・モデル構築をやり直すため、
        DB 版が変わると実DBコピー実測で cold median 8.9ms / max 50.5ms かかる。
        単票は同じ SELECT・同じ変換のまま 1 行だけ引く（一覧と同じ可視性:
        子会話・存在しない ID は None）。
        """
        db_path = AgyAdapter._summaries_db_path()
        if not os.path.exists(db_path):
            return None
        cid = str(conversation_id)

        def _build():
            rows = _cached_rows(
                ("agy:thread", cid),
                db_path,
                """
                SELECT conversation_id, title, preview, step_count,
                       last_modified_time, status, not_fully_idle, workspace_uris
                FROM conversation_summaries
                WHERE COALESCE(parent_conversation_id, '') = ''
                  AND conversation_id = ?
                LIMIT 1
                """,
                (cid,),
            )
            return ([AgyAdapter._thread_from_row(rows[0])] if rows else [], None)

        found = _cached_thread_summaries(("agy:thread", cid), db_path, _build)
        return found[0] if found else None

    @staticmethod
    def _get_threads_uncached(
        db_path: str, limit: Optional[int], ids: Optional[List[str]]
    ) -> List[ThreadSummary]:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            select = """
                SELECT conversation_id, title, preview, step_count,
                       last_modified_time, status, not_fully_idle, workspace_uris
                FROM conversation_summaries
                """
            if ids is not None:
                if not ids:
                    return []
                placeholders = ",".join("?" for _ in ids)
                sql = (
                    select
                    + f" WHERE COALESCE(parent_conversation_id, '') = ''"
                    + f" AND conversation_id IN ({placeholders})"
                )
                params: tuple = tuple(str(i) for i in ids)
            else:
                sql = select + """
                WHERE COALESCE(parent_conversation_id, '') = ''
                ORDER BY last_modified_time DESC
                """
                params = ()
                if limit is not None:
                    sql += " LIMIT ?"
                    params = (int(limit),)
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()

        return [AgyAdapter._thread_from_row(row) for row in rows]
    @staticmethod
    def count_threads() -> int:
        """会話一覧の件数だけを数える（`get_threads()` と同じ WHERE・同じ行数）。

        詳細は HermesAdapter.count_threads() のコメント参照（health の重さ対策）。
        """
        db_path = os.path.expanduser(
            os.environ.get("AGY_SUMMARIES_DB", "~/.gemini/antigravity-cli/conversation_summaries.db")
        )
        if not os.path.exists(db_path):
            return 0
        row = _cached_rows(
            ("agy:count_threads",),
            db_path,
            "SELECT COUNT(*) FROM conversation_summaries "
            "WHERE COALESCE(parent_conversation_id, '') = ''",
        )[0]
        return int(row[0] or 0)

    @staticmethod
    def list_thread_flags() -> List[dict]:
        """件数集計用の軽量一覧（id と status だけ。詳細は HermesAdapter.list_thread_flags 参照）。

        agy は一覧でも unread/starred/archived を常に False にする（状態は
        `thread_states` のオーバーレイだけが持つ）ので、status の解決だけを行う。
        """
        db_path = os.path.expanduser(
            os.environ.get("AGY_SUMMARIES_DB", "~/.gemini/antigravity-cli/conversation_summaries.db")
        )
        if not os.path.exists(db_path):
            return []
        version = _db_version(db_path)
        rows = _cached_rows(
            ("agy:list_thread_flags",),
            db_path,
            """
            SELECT conversation_id, status, not_fully_idle
            FROM conversation_summaries
            WHERE COALESCE(parent_conversation_id, '') = ''
            """,
        )

        def _build() -> List[dict]:
            flags: List[dict] = []
            for row in rows:
                raw_status = (row["status"] or "").upper()
                if "ERROR" in raw_status:
                    mapped_status = "error"
                elif raw_status == "CASCADE_RUN_STATUS_RUNNING" or row["not_fully_idle"] == 1:
                    mapped_status = "running"
                else:
                    mapped_status = "idle"
                flags.append({
                    "id": f"agy:{row['conversation_id']}",
                    "agent": "agy",
                    "archived": False,
                    "unread": False,
                    "starred": False,
                    "status": mapped_status,
                })
            return flags

        return _cached_flag_dicts(("agy:list_thread_flags:built",), db_path, version, _build)

    @staticmethod
    def get_messages(conversation_id: str) -> List[ThreadMessage]:
        brain_dir = os.path.expanduser(os.environ.get("AGY_BRAIN_DIR", "~/.gemini/antigravity-cli/brain"))
        transcript_path = os.path.join(
            brain_dir, conversation_id, ".system_generated", "logs", "transcript.jsonl"
        )
        if not os.path.exists(transcript_path):
            return []
        # B143: transcript.jsonl の版（stat）が変わらない間は再パースしない。
        # 実DB（1430メッセージ・2.9MB）で詳細取得が21.7msかかっていた。
        return _cached_messages(
            ("agy:messages", transcript_path),
            _file_version(transcript_path),
            lambda: AgyAdapter._get_messages_uncached(transcript_path),
        )

    @staticmethod
    def _get_messages_uncached(transcript_path: str) -> List[ThreadMessage]:
        messages: List[ThreadMessage] = []
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
            for idx, line in enumerate(f):
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                step_id = str(d.get("step_index", idx))
                ts = to_iso_utc(d.get("created_at"))
                msg_type = d.get("type")
                if msg_type == "USER_INPUT":
                    raw_content = d.get("content") or ""
                    m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw_content, re.DOTALL)
                    extracted = m.group(1).strip() if m else raw_content.strip()
                    messages.append(
                        ThreadMessage(
                            id=f"{idx}-{step_id}-user",
                            role="user",
                            content=extracted,
                            tool_name=None,
                            timestamp=ts,
                        )
                    )
                elif msg_type == "PLANNER_RESPONSE":
                    thinking_text = d.get("thinking") or ""
                    if thinking_text:
                        messages.append(
                            ThreadMessage(
                                id=f"{idx}-{step_id}-thinking",
                                role="thinking",
                                content=str(thinking_text),
                                tool_name="Thinking",
                                timestamp=ts,
                            )
                        )
                    tool_calls = d.get("tool_calls") or []
                    if isinstance(tool_calls, list) and tool_calls:
                        names = [
                            tc.get("name", "tool") if isinstance(tc, dict) else str(tc)
                            for tc in tool_calls
                        ]
                        messages.append(
                            ThreadMessage(
                                id=f"{idx}-{step_id}-tool",
                                role="tool",
                                content=", ".join(names),
                                tool_name=names[0],
                                timestamp=ts,
                            )
                        )
                    text = d.get("response") or d.get("content") or ""
                    if text:
                        messages.append(
                            ThreadMessage(
                                id=f"{idx}-{step_id}-assistant",
                                role="assistant",
                                content=text,
                                tool_name=None,
                                timestamp=ts,
                            )
                        )
        return messages


class OpenCodeAdapter:
    """OpenCode CLI (opencode run) のセッション/メッセージを読むアダプタ。"""

    DEFAULT_DB = "~/.local/share/opencode/opencode.db"
    MAX_SESSIONS = 200

    @staticmethod
    def _db_path() -> str:
        return os.path.expanduser(os.environ.get("OPENCODE_DB", OpenCodeAdapter.DEFAULT_DB))

    @staticmethod
    def _parse_json(raw) -> dict:
        try:
            parsed = json.loads(raw or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _extract_text(data: dict) -> str:
        text = data.get("text")
        if isinstance(text, str):
            return text
        return ""

    @staticmethod
    def _threads_from_rows(conn, rows) -> List[ThreadSummary]:
        """session 行（一覧 or 単票）から ThreadSummary を組み立てる（B98）。

        一覧・単票で同じ SELECT と同じ変換を使うため、ここに集約する。
        """
        if not rows:
            return []
        ids = [str(r["id"]) for r in rows]
        placeholders = ",".join("?" for _ in ids)

        # 全メッセージ/全パーツの JSON を Python で解析すると O(メッセージ数+パーツ数) の
        # コストになるため、role/type/text の判定は SQLite の JSON1 に任せ、
        # 必要な行（スレッドごとに最新の assistant テキスト・最古の user テキスト）だけを
        # 取り出してからパースする。
        role_expr = "json_extract(m.data, '$.role')"
        msg_counts: Dict[str, int] = {
            str(r["session_id"]): int(r["c"])
            for r in conn.execute(
                f"SELECT session_id, COUNT(*) AS c FROM message WHERE session_id IN ({placeholders}) GROUP BY session_id",
                ids,
            )
        }

        last_text: Dict[str, str] = {}
        first_user: Dict[str, str] = {}
        for p in conn.execute(
            f"""
            WITH ranked AS (
                SELECT
                    p.session_id AS sid,
                    p.data AS part_data,
                    {role_expr} AS role,
                    ROW_NUMBER() OVER (
                        PARTITION BY p.session_id, {role_expr}
                        ORDER BY
                            CASE WHEN {role_expr} = 'user' THEN p.time_created END ASC,
                            CASE WHEN {role_expr} = 'assistant' THEN p.time_created END DESC
                    ) AS rn
                FROM part p
                JOIN message m ON m.id = p.message_id
                WHERE p.session_id IN ({placeholders})
                  AND json_valid(p.data)
                  AND json_valid(m.data)
                  AND json_extract(p.data, '$.type') = 'text'
                  AND {role_expr} IN ('user', 'assistant')
                  AND typeof(json_extract(p.data, '$.text')) = 'text'
                  AND TRIM(json_extract(p.data, '$.text')) <> ''
            )
            SELECT sid, role, part_data FROM ranked WHERE rn = 1
            """,
            ids,
        ):
            sid = str(p["sid"])
            text = OpenCodeAdapter._extract_text(OpenCodeAdapter._parse_json(p["part_data"]))
            if not text.strip():
                continue
            if p["role"] == "assistant":
                # 最新の assistant テキスト（スニペット用）
                last_text[sid] = text
            else:
                # 最古の user テキスト（タイトル未設定時のタイトル用）
                first_user[sid] = text

        threads: List[ThreadSummary] = []
        for row in rows:
            sid = str(row["id"])
            title = (
                (row["title"] or "").strip()
                or _clean_line(first_user.get(sid, ""), 60)
                or f"OpenCode {sid[-8:]}"
            )
            count = msg_counts.get(sid, 0)
            threads.append(
                ThreadSummary(
                    id=f"opencode:{sid}",
                    agent="opencode",
                    external_id=sid,
                    title=title,
                    snippet=_clean_line(last_text.get(sid, ""), 120),
                    status="idle",
                    workspace=row["directory"] or "",
                    updated_at=to_iso_utc(float(row["time_updated"]) / 1000.0),
                    unread=False,
                    starred=False,
                    archived=False,
                    labels=[],
                    message_count=count,
                )
            )
        return threads

    @staticmethod
    def list_page_meta(limit: int) -> List[dict]:
        """一覧の上位 `limit` 件の (id, updated_at) だけを返す軽量経路（B127）。

        `get_threads()` は選んだセッションの `part` を全部 JSON パースするため
        （150セッションで実測 31ms）、ページに残るかどうかを決めるだけなら
        session テーブルの1列タイムスタンプだけで足りる（実測 0.3ms）。
        ORDER BY は `get_threads()` と同じ。
        """
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return []
        rows = _cached_rows(
            ("opencode:list_page_meta", int(limit)),
            db_path,
            """
            SELECT id, time_updated
            FROM session
            WHERE parent_id IS NULL AND time_archived IS NULL
            ORDER BY time_updated DESC
            LIMIT ?
            """,
            (min(int(limit), OpenCodeAdapter.MAX_SESSIONS),),
            timeout=5.0,
        )
        return [
            {
                "id": f"opencode:{row['id']}",
                "external_id": str(row["id"]),
                "agent": "opencode",
                "updated_at": to_iso_utc(float(row["time_updated"]) / 1000.0),
            }
            for row in rows
        ]

    @staticmethod
    def get_threads(
        limit: Optional[int] = None, ids: Optional[List[str]] = None
    ) -> List[ThreadSummary]:
        """一覧用のセッション（`limit` 指定時はその範囲内で更新の新しい順に）。

        `ids`（session id の列）を渡すと、そのセッションだけを引く（B127 のページ組み立て用）。
        """
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return []
        if ids is None and limit is None:
            # B130: 全件列挙は DB 版が同じ間、組み立て済みモデルを使い回す。
            # opencode は `_threads_from_rows` が `message` の GROUP BY と
            # `part` の JSON 集計 SQL を毎回投げるため 1 回 51ms かかっていた（実測）。
            return _cached_thread_summaries(
                ("opencode:threads",),
                db_path,
                lambda: (OpenCodeAdapter._get_threads_uncached(db_path, None, None), None),
            )
        if ids is not None:
            # B132: ページ組み立て用の ids 検索も DB 版が同じ間はモデルを使い回す
            # （`part` の ROW_NUMBER + JSON 集計 SQL と JSON パースを毎回払っていた）。
            return _cached_thread_summaries(
                ("opencode:threads:ids", tuple(str(i) for i in ids)),
                db_path,
                lambda: (OpenCodeAdapter._get_threads_uncached(db_path, None, ids), None),
            )
        return OpenCodeAdapter._get_threads_uncached(db_path, limit, ids)

    @staticmethod
    def _get_threads_uncached(
        db_path: str, limit: Optional[int], ids: Optional[List[str]]
    ) -> List[ThreadSummary]:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            select = """
                SELECT id, title, directory, time_created, time_updated
                FROM session
                WHERE parent_id IS NULL AND time_archived IS NULL
                """
            if ids is not None:
                if not ids:
                    return []
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    select + f" AND id IN ({placeholders})",
                    tuple(str(i) for i in ids),
                ).fetchall()
            else:
                # 上限は MAX_SESSIONS。`limit` 指定時はその範囲内でさらに絞る。
                effective = (
                    OpenCodeAdapter.MAX_SESSIONS
                    if limit is None
                    else min(int(limit), OpenCodeAdapter.MAX_SESSIONS)
                )
                rows = conn.execute(
                    select + " ORDER BY time_updated DESC LIMIT ?",
                    (effective,),
                ).fetchall()
            return OpenCodeAdapter._threads_from_rows(conn, rows)
        finally:
            conn.close()

    @staticmethod
    def count_threads() -> int:
        """一覧の件数だけを数える（`get_threads()` と同じ WHERE と LIMIT 上限）。

        詳細は HermesAdapter.count_threads() のコメント参照（health の重さ対策）。
        """
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return 0
        row = _cached_rows(
            ("opencode:count_threads",),
            db_path,
            "SELECT COUNT(*) FROM ("
            "SELECT 1 FROM session "
            "WHERE parent_id IS NULL AND time_archived IS NULL "
            "LIMIT ?)",
            (OpenCodeAdapter.MAX_SESSIONS,),
            timeout=5.0,
        )[0]
        return int(row[0] or 0)

    @staticmethod
    def list_thread_flags() -> List[dict]:
        """件数集計用の軽量一覧（id だけ。詳細は HermesAdapter.list_thread_flags 参照）。

        opencode は一覧でも status="idle", unread/starred/archived=False 固定
        （状態は `thread_states` のオーバーレイだけが持つ）ので、id と件数だけで足りる。
        """
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return []
        version = _db_version(db_path)
        rows = _cached_rows(
            ("opencode:list_thread_flags",),
            db_path,
            """
            SELECT id FROM session
            WHERE parent_id IS NULL AND time_archived IS NULL
            ORDER BY time_updated DESC
            LIMIT ?
            """,
            (OpenCodeAdapter.MAX_SESSIONS,),
            timeout=5.0,
        )

        def _build() -> List[dict]:
            return [
                {
                    "id": f"opencode:{row[0]}",
                    "agent": "opencode",
                    "archived": False,
                    "unread": False,
                    "starred": False,
                    "status": "idle",
                }
                for row in rows
            ]

        return _cached_flag_dicts(("opencode:list_thread_flags:built",), db_path, version, _build)

    @staticmethod
    def get_thread(session_id: str) -> Optional[ThreadSummary]:
        """1セッションだけを主キーで読む（一覧と同じ SELECT・同じ変換。B98）。

        B98: `_find_thread` の単票検索は hermes だけだったため、opencode の
        詳細/メッセージ/返信/キュー/state PATCH/cancel/rewind が毎回
        「最大200セッション×part 集計」の一覧相当コストを払っていた
        （実DBコピー・隔離 :8766 実測 p50 56.5ms）。さらに一覧の LIMIT 200 から
        外れたセッションは DB に実在しても 404 になり、cancel もできなかった。
        """
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return None
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                """
                SELECT id, title, directory, time_created, time_updated
                FROM session
                WHERE id = ? AND parent_id IS NULL AND time_archived IS NULL
                """,
                (session_id,),
            ).fetchone()
            threads = OpenCodeAdapter._threads_from_rows(conn, [row] if row else [])
        finally:
            conn.close()
        return threads[0] if threads else None

    @staticmethod
    def get_messages(session_id: str) -> List[ThreadMessage]:
        db_path = OpenCodeAdapter._db_path()
        if not os.path.exists(db_path):
            return []
        # B143: DB版が変わらない間は part.data の JSON をパースし直さない。
        # 実DB（36メッセージ・part 1.1MB）で詳細取得が12.1msかかっていた。
        return _cached_messages(
            ("opencode:messages", db_path, session_id),
            _db_version(db_path),
            lambda: OpenCodeAdapter._get_messages_uncached(db_path, session_id),
        )

    @staticmethod
    def _get_messages_uncached(db_path: str, session_id: str) -> List[ThreadMessage]:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT p.id, p.message_id, p.time_created, p.data, m.data AS message_data
                FROM part p
                JOIN message m ON m.id = p.message_id
                WHERE p.session_id = ?
                ORDER BY m.time_created ASC, p.time_created ASC
                """,
                (session_id,),
            ).fetchall()
        finally:
            conn.close()

        messages: List[ThreadMessage] = []
        for row in rows:
            part = OpenCodeAdapter._parse_json(row["data"])
            role = str(OpenCodeAdapter._parse_json(row["message_data"]).get("role") or "system")
            ptype = part.get("type")
            ts = to_iso_utc(float(row["time_created"]) / 1000.0)
            if ptype == "text":
                content = OpenCodeAdapter._extract_text(part)
                if not content.strip():
                    continue
                messages.append(
                    ThreadMessage(
                        id=str(row["id"]),
                        role="assistant" if role == "assistant" else "user",
                        content=content,
                        tool_name=None,
                        timestamp=ts,
                    )
                )
            elif ptype == "reasoning":
                content = OpenCodeAdapter._extract_text(part)
                if content.strip():
                    messages.append(
                        ThreadMessage(
                            id=str(row["id"]),
                            role="thinking",
                            content=content,
                            tool_name="Thinking",
                            timestamp=ts,
                        )
                    )
            elif ptype == "tool":
                tool_name = str(part.get("tool") or "tool")
                status = str(part.get("state", {}).get("status") or "") if isinstance(part.get("state"), dict) else ""
                messages.append(
                    ThreadMessage(
                        id=str(row["id"]),
                        role="tool",
                        content=f"{tool_name} {status}".strip(),
                        tool_name=tool_name,
                        timestamp=ts,
                    )
                )
        return messages


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_TAIL_READ_BYTES = 16 * 1024


def read_log_tail(log_path: str, max_lines: int = 8) -> List[str]:
    """実行ログの末尾を読み、進捗表示用の行リストを返す（ANSI制御文字は除去）。"""
    if max_lines <= 0 or not log_path or not os.path.isfile(log_path):
        return []
    try:
        size = os.path.getsize(log_path)
        with open(log_path, "rb") as fp:
            if size > _TAIL_READ_BYTES:
                fp.seek(size - _TAIL_READ_BYTES)
                fp.readline()  # 先頭の途中で切れた行は捨てる
            raw = fp.read()
    except OSError:
        return []
    text = _ANSI_ESCAPE_RE.sub("", raw.decode("utf-8", errors="replace").replace("\r", ""))
    lines = [ln.rstrip() for ln in text.split("\n")]
    # dispatch 区切りのヘッダ行は進捗として意味がないので落とす
    lines = [ln for ln in lines if ln.strip() and not ln.startswith("--- [")]
    return [ln[:400] for ln in lines[-max_lines:]]


VALID_EXEC_POLICIES = ("yolo", "standard", "readonly")

# hermes の読み取り専用ツールセット（terminal / file / skills を含めない）。
# 実機で `-t` が有効ツールセットの明示リストになることを確認済み
# （`-t web,search` では terminal ツールが存在しない）。
# B122: `vision` を入れてはいけない。hermes は起動時に「要求されたツールセットが
# そのモデル/サーフェスで使えるか」を検証し、1つでも不可なら
# `invalid_params (toolsets: not available on this surface: vision_analyze)` で
# **run ごと起動失敗**する（本文はモデルに1文字も届かない）。画像対応でないモデル
# （クラウドのテキストモデル・ローカル vLLM 等）では常にこれに当たるため、
# readonly スレッドの返信/初回プロンプトが全滅していた。画像を読ませたい時は
# yolo/standard を使う。
HERMES_READONLY_TOOLSETS = "web,search,session_search,todo"
# agy / opencode は破壊的コマンドだけを除く CLI フラグを持たないため、
# standard は読み取り専用モードへフォールバックする（プランの規定どおり）。
_AGY_READONLY_FLAGS = ["--mode", "plan"]
_OPENCODE_READONLY_FLAGS = ["--agent", "plan"]


def normalize_exec_policy(policy: Optional[str]) -> str:
    """未指定・空値は既定の yolo、解釈できない未知値は fail-closed で readonly。

    B204: 同じ意味の正規化が state_store._normalize_exec_policy（B191）と2つあり、
    こちらは未知値を yolo に丸めていた。resolve_exec_flags() はこの関数の結果から
    実 argv を組むので、未知値（タイポ `read_only` 等）で `--yolo` /
    `--dangerously-skip-permissions` / `--auto`＝全権限になっていた
    （実測: resolve_exec_flags("hermes", "read_only") → ("yolo", "", ["--yolo"])）。
    """
    if policy is None:
        return "yolo"
    if isinstance(policy, str):
        value = policy.strip().lower()
        if not value:
            return "yolo"
        if value in VALID_EXEC_POLICIES:
            return value
    # 解釈できない値は最小権限へ（B191 と同じ方針）
    return "readonly"


def hermes_session_persisted_yolo(session_id: Optional[str]) -> bool:
    """hermes の sessions.model_config に永続化された /yolo があるか。

    hermes は `--resume` 時に session row の `model_config.yolo_mode: true` を読み、
    `_restore_session_yolo()` で承認ゲートの bypass を再武装する（実測: single-query
    モードでも `git push --force` / `rm -rf` が approved=True）。bridge の standard は
    `--yolo` を外すだけなので、この永続フラグがあるスレッドでは standard が fail-open
    になる（N3）。CLI に永続フラグを消すフラグは無いため、呼び出し側で readonly へ
    降格する。hermes と同じ解釈で、壊れた model_config は False（hermes も bypass を
    有効にしない）。DB の読み取り失敗だけは fail-closed で True を返す。
    """
    sid = (session_id or "").strip()
    if not sid:
        return False
    db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
    if not os.path.exists(db_path):
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        try:
            row = conn.execute(
                "SELECT model_config FROM sessions WHERE id = ?", (sid,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "no such column" in msg or "no such table" in msg:
            # 旧スキーマ（永続 yolo の概念が無い）は bypass できないので False
            return False
        print(
            f"[policy] hermes state lookup failed for {sid}: {exc}; "
            "treating as persisted yolo (fail-closed)",
            flush=True,
        )
        return True
    except Exception as exc:
        print(
            f"[policy] hermes state lookup failed for {sid}: {exc}; "
            "treating as persisted yolo (fail-closed)",
            flush=True,
        )
        return True
    if not row or not row[0]:
        return False
    raw = row[0]
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return False
    return isinstance(cfg, dict) and bool(cfg.get("yolo_mode"))


def resolve_exec_flags(agent: str, policy: Optional[str]) -> Tuple[str, str, List[str]]:
    """(effective_policy, note, extra_argv) を返す。

    - yolo: 現行フラグそのまま
    - standard: 危険操作を抑止。hermes は single-query 承認ゲート（既定 deny）に任せるため
      `--yolo` を外すだけ。agy/opencode に個別 deny 手段が無いので readonly へ降格する。
    - readonly: 書き込み系ツール/編集を無効化
    """
    requested = normalize_exec_policy(policy)
    if agent == "hermes":
        if requested == "readonly":
            return "readonly", "", ["-t", HERMES_READONLY_TOOLSETS]
        if requested == "standard":
            # --yolo を付けない = 危険コマンドは承認ゲートで BLOCKED（既定 single_query_mode: deny）
            return "standard", "", []
        return "yolo", "", ["--yolo"]
    if agent == "agy":
        if requested == "yolo":
            return "yolo", "", ["--dangerously-skip-permissions"]
        note = ""
        if requested == "standard":
            note = "agy has no destructive-command deny flag; standard downgraded to readonly (--mode plan)"
        return "readonly", note, list(_AGY_READONLY_FLAGS)
    if agent == "opencode":
        if requested == "yolo":
            return "yolo", "", ["--auto"]
        note = ""
        if requested == "standard":
            note = "opencode has no destructive-command deny flag; standard downgraded to readonly (--agent plan)"
        return "readonly", note, list(_OPENCODE_READONLY_FLAGS)
    return "yolo", "", []


# B210: opencode の `--agent plan`（readonly / standard の降格先）は **edit を拒否するが
# bash は拒否しない**。実測（opencode 1.19.6・2026-12-16）: `opencode run --agent plan` に
# bash ツールで `touch /tmp/oc_plan_probe.txt` を実行させるとファイルが作られた
# （plan の permission は `*` allow + edit deny のみで、bash は allow のまま）。
# つまり readonly のつもりのスレッドでもシェル経由で何でも書き換え・削除できていた
# （N3 fail-open）。CLI に deny 用フラグは無いが、`OPENCODE_CONFIG_CONTENT` で
# permission を上書きできることは実測で確認済み（同じコマンドが bash を拒否した）。
# yolo には渡さない（現行動作を変えない）。
_OPENCODE_READONLY_PERMISSION = {"bash": "deny", "edit": "deny"}


def opencode_policy_env(effective_policy: str) -> Optional[dict]:
    """opencode の非 yolo 実行に渡す環境（permission で bash/edit を deny する）。

    既存の OPENCODE_CONFIG_CONTENT がある場合は JSON を保ったまま permission だけ
    マージする（provider/model 設定を消さない）。解釈できない値は捨てて ours を書く。
    """
    if effective_policy == "yolo":
        return None
    env = dict(os.environ)
    config: dict = {}
    raw = env.get("OPENCODE_CONFIG_CONTENT")
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                config = loaded
        except Exception:
            config = {}
    perm = config.get("permission")
    perm = dict(perm) if isinstance(perm, dict) else {}
    perm.update(_OPENCODE_READONLY_PERMISSION)
    config["permission"] = perm
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config, ensure_ascii=False)
    return env


class RunRecord:
    """1回のディスパッチ（エージェント実行）の実行情報。"""

    __slots__ = (
        "thread_id",
        "agent",
        "pid",
        "started_at",
        "log_path",
        "cwd",
        "proc",
        "finished_at",
        "exit_code",
        "adopted_pid",
    )

    def __init__(
        self,
        thread_id: str,
        agent: str,
        pid: int,
        started_at: float,
        log_path: str,
        cwd: str,
        proc,
        adopted_pid: Optional[int] = None,
    ):
        self.thread_id = thread_id
        self.agent = agent
        self.pid = pid
        self.started_at = started_at
        self.log_path = log_path
        self.cwd = cwd
        self.proc = proc
        self.finished_at: Optional[float] = None
        self.exit_code: Optional[int] = None
        # B78: 再起動で引き継いだ(adopted) run は Popen を持たないので pid で生存判定する
        self.adopted_pid = adopted_pid

    def is_alive(self) -> bool:
        if self.finished_at is not None:
            return False
        if self.proc is None:
            return self.adopted_pid is not None and _pid_alive(self.adopted_pid)
        return self.proc.poll() is None

    @classmethod
    def restore(cls, row: dict) -> "RunRecord":
        """sqlite の finished_runs 行から終了済み run を復元する（proc は持たない）。

        B209: finished_at が非有限・範囲外なら例外にして行をスキップさせる。
        started_at は壊れていても finished_at へフォールバックして返す。
        """
        finished_at = _parse_finished_at(row.get("finished_at"))
        if finished_at is None:
            raise ValueError(f"invalid finished_at: {row.get('finished_at')!r}")
        started_at = _parse_started_at(row.get("started_at"), finished_at)
        record = cls(
            thread_id=row["thread_id"],
            agent=row.get("agent") or "",
            pid=int(row["pid"]) if row.get("pid") is not None else 0,
            started_at=started_at,
            log_path=row.get("log_path") or "",
            cwd=row.get("cwd") or "",
            proc=None,
        )
        record.finished_at = finished_at
        record.exit_code = row.get("exit_code")
        return record

    def to_dict(self, tail_lines: int = 8) -> dict:
        end = self.finished_at if self.finished_at is not None else time.time()
        return {
            "thread_id": self.thread_id,
            "agent": self.agent,
            "running": self.is_alive(),
            "pid": self.pid,
            "started_at": datetime.fromtimestamp(self.started_at, timezone.utc).isoformat(),
            "finished_at": (
                datetime.fromtimestamp(self.finished_at, timezone.utc).isoformat()
                if self.finished_at is not None
                else None
            ),
            "elapsed_seconds": round(max(0.0, end - self.started_at), 1),
            "exit_code": self.exit_code,
            "tail": read_log_tail(self.log_path, tail_lines),
            "log_path": self.log_path,
            "workspace": self.cwd,
        }


class ReplyDispatcher:
    _lock = threading.Lock()
    _active_procs: Dict[str, subprocess.Popen] = {}
    # 実行中 / 直近終了した run（進捗表示用）
    _runs: Dict[str, RunRecord] = {}
    _last_runs: Dict[str, RunRecord] = {}
    # 直近 dispatch で実際に適用したポリシー（API レスポンス用）
    _policy_info: Dict[str, dict] = {}
    # B160: 新規作成（POST /threads）の初回プロンプトで適用した実効ポリシー。
    # 作成直後はスレッドIDが無いので thread_id ではなく pid をキーにする
    # （202 レスポンスで「要求通りか・降格したか」を返すため）。
    _create_policy_info: Dict[int, dict] = {}
    CREATE_POLICY_INFO_TTL = 3600.0
    # B55: 再起動前から生きている run の pid（thread_id -> pid）
    _adopted: Dict[str, int] = {}
    # B72: 引き継いだ run の終了監視スレッドを二重に立てないための記録（thread_id -> pid）
    _adopted_watchers: Dict[str, int] = {}
    # B74: watcher は1本だが、あとから渡された on_exit（キューの続行）を取りこぼさないための控え
    _adopted_on_exit: Dict[str, Callable[[], None]] = {}
    # B102: adopted run の終了記録には観測者が2つある（is_running と watcher）。
    # 冪等キーを `_last_runs` だけにすると、両者の間（最大1秒）に同じスレッドで
    # 次の run が終わって `_last_runs` が置き換わった時に同じ run をもう一度記録し、
    # 履歴が2行になって完了通知(N1)が二重に出る。記録済み (thread_id, pid) を持つ。
    _adopted_exit_recorded: Dict[Tuple[str, int], float] = {}
    ADOPTED_EXIT_RECORD_TTL = 3600.0
    # B70: 通知差分取得で返す終了 run 履歴の上限（DB 側はさらに pruning する）
    FINISHED_HISTORY_LIMIT = 500
    # B71: 実行中 run を cancel してから、実際にプロセスが終了するまでの間
    # （shutdown 中）を記録する。ここを空にすると is_running が即 False になり、
    # 同じセッションに対して2本目の run が spawn されてセッションDBを壊す。
    _cancelling: Dict[str, float] = {}
    # B100: 「中断中」の状態が *どの run のものか* を pid で持つ。スレッド単位だけで持つと、
    # 中断した run の終了直後に次の run が同じスレッドへ載った場合（B94 と同じ window）、
    # 次の run が「cancel の2回目」と誤判定され、最初の cancel が SIGTERM ではなく
    # SIGKILL になる（CLI がセッションDBを flush する機会を失う）。
    _cancelling_pid: Dict[str, int] = {}
    # SIGTERM を無視する CLI でも永久に詰まらないよう、この秒数後に SIGKILL へ escalate する
    CANCEL_KILL_GRACE = 5.0

    @classmethod
    def _clear_cancelling(cls, thread_id: str, pid: Optional[int]) -> None:
        """中断中フラグを、その run（pid）のものだけ消す（B100）。

        pid が一致しない時は触らない（別の run が今まさに中断中の可能性がある）。
        """
        if pid is not None and cls._cancelling_pid.get(thread_id) not in (None, int(pid)):
            return
        cls._cancelling.pop(thread_id, None)
        cls._cancelling_pid.pop(thread_id, None)
    # B90: `POST /threads` の初回プロンプト(create_session)は、その時点でスレッドIDが
    # 存在しないため run として追跡されていなかった（/runs に出ない・cancel 不可・
    # 完了通知が落ちる・実行中の /reply が同じセッションへ二重 spawn になる）。
    # 作成直前にスレッド一覧を控え、次の一覧で「新しく現れたスレッド」と1:1対応付けして
    # 通常の run と同じ構造（_active_procs / _runs / active_runs）に載せる。
    _created_runs: Dict[int, dict] = {}
    # 既に作成 run と結び付けたスレッドID（同じスレッドへ別 run を二重対応付けしない）
    _created_claimed: Dict[str, float] = {}
    # B93: 作成 run の pid → 対応付いたスレッドID。pending exec_policy（作成時に指定した
    # 権限ポリシー）を「その run のスレッド」へ確実に適用するために使う。
    # `_created_runs` は対応付け後に捨てるので、ここに残しておかないと後から引けない。
    _created_pid_thread: Dict[int, str] = {}
    _created_pid_thread_ts: Dict[int, float] = {}
    # B96: セッションを作らずに終了した作成 run の pid（猶予後に `_created_runs` から
    # 外した後も「失敗した作成」と判定できるように控える）。値は終了時刻。
    _created_failed: Dict[int, float] = {}
    CREATED_RUN_BIND_TTL = 900.0
    # B93: 作成 run が「セッションを作らずに」終了した時、pending を捨てるまでの猶予。
    # CLI によってはセッション行を終了直前/直後に書くため、即座に捨てると policy が
    # 正当なスレッドに付かなくなる（B66/B83 の逆方向の穴）。テストは env で 0 にする。
    CREATED_RUN_UNBOUND_GRACE = 30.0
    # B92: 作成時に控える「直近に動きのあった既存スレッド」の範囲（秒）。
    # pending exec_policy の候補から既存スレッドを確実に外すために使う。
    CREATED_SNAPSHOT_RECENT_SEC = 3600.0
    _store = None
    # B111: 対応付け前の作成 run を active_runs に置く時の仮 thread_id 接頭辞。
    CREATED_ROW_PREFIX = "created:"

    @classmethod
    def attach_store(cls, store) -> None:
        """実行中 run の pid と直近終了 run を永続化するストアを接続する。

        B68: 終了 run も復元する。再起動で `_last_runs` が空になると
        `/runs?finished_only=true` が何も返さず、再起動前に終わった run の
        完了通知が永久に落ちるため（Android は watermark 以降だけを見る）。
        """
        cls._store = store
        try:
            rows = store.list_finished_runs()
        except Exception:
            # 旧スキーマ等で読めなくても起動は止めない
            return
        with cls._lock:
            for row in rows:
                if row["thread_id"] in cls._last_runs:
                    continue
                try:
                    cls._last_runs[row["thread_id"]] = RunRecord.restore(row)
                except Exception:
                    continue

    @classmethod
    def adopt_persisted_runs(cls, store) -> List[dict]:
        """再起動前に dispatch された run を引き継ぐ。

        pid が生きていれば _adopted に登録して二重 dispatch を防ぎ、死んでいれば
        行を掃除する（＝消えた run は stale 扱い）。

        B82: 「死んでいた」run は黙って行を消すだけだと、完了通知(N1)の根拠がどこにも
        残らず永久に落ちる（実測: dead pid 行 → `/runs?finished_only=true&since=0` が 0 件）。
        終了時刻は観測時刻でしかないので exit_code=None のまま「終了 run」として記録する。
        さらに pid が再利用されている場合（starttime 不一致）も同じ扱いにする。
        そのまま adopt すると running=true の幻の run になり、無関係プロセスの終了時に
        偽の完了通知が出る（B80 と同じ pid 再利用クラスの不具合）。
        """
        adopted: List[dict] = []
        for row in store.list_active_runs():
            thread_id = row["thread_id"]
            pid = int(row["pid"])
            if str(thread_id).startswith(cls.CREATED_ROW_PREFIX):
                # B111: 対応付け前の作成 run（初回プロンプト）。仮IDのままなので
                # 通常の adopt（thread_id 前提）には載せず、専用に復元する。
                cls._adopt_created_row(row, store)
                continue
            stored_ticks = _parse_start_ticks(row.get("start_ticks"))
            current_ticks = _proc_start_ticks(pid)
            if not _pid_alive(pid):
                cls._record_vanished_run(thread_id, pid)
                store.delete_active_run(thread_id)
                continue
            if stored_ticks is not None and current_ticks is not None and int(stored_ticks) != current_ticks:
                print(
                    f"[adopt] skip pid {pid} on {thread_id}: pid was reused by another process",
                    flush=True,
                )
                cls._record_vanished_run(thread_id, pid)
                store.delete_active_run(thread_id)
                continue
            if stored_ticks is None and current_ticks is not None:
                # B82 以前に書かれた行: ここで起動時刻を補完し、次回の再起動から検証できるようにする
                try:
                    store.set_active_run_start_ticks(thread_id, pid, current_ticks)
                except Exception:
                    pass
            with cls._lock:
                cls._adopted[thread_id] = pid
            adopted.append(row)
        return adopted

    @classmethod
    def _adopt_created_row(cls, row: dict, store) -> None:
        """B111: 再起動前に開始した「対応付け前の作成 run」を復元する。

        従来は作成 run の追跡がメモリ（`_created_runs`）だけだったため、bridge が
        再起動すると初回プロンプトの run は存在ごと忘れられた。セッション行は CLI が
        起動直後に書くので一覧にはスレッドが現れ、`/run` は running=false を返し、
        実行中のスレッドへの `/reply` が 202 で通って同じセッションへ2本目が載る
        （実測: 1本目と2本目が 4.99 秒間同時に同じセッションを書いた）。
        """
        pid = int(row["pid"])
        stored_ticks = _parse_start_ticks(row.get("start_ticks"))
        current_ticks = _proc_start_ticks(pid)
        if not _pid_alive(pid) or (
            stored_ticks is not None and current_ticks is not None and stored_ticks != current_ticks
        ):
            # B117: 停止中に終わった（または pid が再利用された）作成 run。
            # 従来は行を捨てるだけで、セッションは残っているのに完了通知(N1)の根拠が
            # どこにも残らなかった（`GET /runs?finished_only=true` が 0 件）。
            # プロンプトでスレッドを1本に特定できた時だけ、終了 run として記録する。
            cls._recover_finished_created_run(row, store)
            return
        rec = {
            "pid": pid,
            "proc": None,
            "agent": row.get("agent") or "",
            "cwd": row.get("cwd") or os.path.expanduser("~"),
            "workspace": "",
            "explicit_workspace": False,
            "started_at": _parse_started_at(row.get("started_at"), time.time()),
            "log_path": row.get("log_path") or "",
            # 再起動前のスナップショットは失われているため候補は「開始以後に動いたスレッド」
            "known_ids": set(),
            "known_recent_ids": None,
            "query_file": row.get("query_file"),
            "thread_id": None,
            "exited_at": None,
            "exit_code": None,
            "recovered": True,
        }
        with cls._lock:
            cls._created_runs[pid] = rec
        threading.Thread(target=cls._watch_recovered_created_run, args=(rec,), daemon=True).start()

    @classmethod
    def _recover_finished_created_run(cls, row: dict, store) -> None:
        """停止中に終わった作成 run を、特定できた場合だけ終了 run として記録する（B117）。

        スレッドIDが分からないまま通知すると存在しない・別スレッドの完了を演出するので、
        残っている一時クエリファイルのプロンプトと初回ユーザーメッセージが完全一致する
        スレッドがちょうど1本ある時に限る。特定できなければ従来どおり行を捨てるだけ。
        """
        pid = int(row["pid"])
        agent = row.get("agent") or ""
        rec = {
            "pid": pid,
            "proc": None,
            "agent": agent,
            "cwd": row.get("cwd") or os.path.expanduser("~"),
            "workspace": "",
            "explicit_workspace": False,
            "started_at": _parse_started_at(row.get("started_at"), time.time()),
            "log_path": row.get("log_path") or "",
            "known_ids": set(),
            "known_recent_ids": None,
            "query_file": row.get("query_file"),
            "thread_id": None,
            # 実際の終了時刻は観測できない（停止中）。観測時刻を終了時刻として記録する。
            "exited_at": time.time(),
            "exit_code": None,
            "recovered": True,
        }
        thread = cls._match_recovered_created_thread(rec)
        if thread is not None:
            with cls._lock:
                cls._created_runs[pid] = rec
            # alive=False の経路: 完了を記録し、仮行を片付けてキューを流す
            cls._bind_created_run(rec, thread)
            return
        try:
            store.delete_active_run(row["thread_id"])
        except Exception:
            pass
        cls._remove_temp_query_file(row.get("query_file"))

    @classmethod
    def _match_recovered_created_thread(cls, rec: dict) -> Optional[ThreadSummary]:
        """復元した（終了済み）作成 run のスレッドをプロンプト完全一致で1本に絞る。"""
        prompt = cls._recovered_prompt(rec)
        agent = rec.get("agent") or ""
        if not prompt or not agent:
            return None
        threads = cls._agent_threads(agent)
        if not threads:
            return None
        lo = float(rec["started_at"]) - 5.0
        claimed = cls.created_run_claimed_thread_ids()
        matches = [
            t
            for t in threads
            if t.id not in claimed
            and (parse_epoch(t.updated_at) or 0.0) >= lo
            and cls._first_user_text(agent, t) == prompt
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    @classmethod
    def _watch_recovered_created_run(cls, rec: dict) -> None:
        """復元した作成 run が対応付く前に終わった場合の後始末。"""
        pid = int(rec["pid"])
        try:
            while rec.get("thread_id") is None and _pid_alive(pid):
                time.sleep(1.0)
            if rec.get("thread_id") is None and not _pid_alive(pid):
                latest = cls._agent_threads(rec["agent"]) if rec.get("agent") else None
                if latest:
                    try:
                        cls.bind_created_runs(latest)
                    except Exception:
                        pass
            if rec.get("thread_id") is None:
                # 対応付かなかった（セッションを作らなかった）: 仮行だけ片付ける
                cls._drop_created_row(pid)
                cls._remove_temp_query_file(rec.get("query_file"))
                cls._forget_created_run(rec)
        except Exception:
            pass

    @staticmethod
    def _remove_temp_query_file(path: Optional[str]) -> None:
        """一時クエリファイル（本文入り）を削除する（B202）。

        bridge 再起動で reaper が消えると、adopted run の一時ファイルが誰にも
        消されず /tmp に本文ごと残る（実測: 19 個・最大 1288 バイト）。
        active_runs.query_file は DB 由来なので、任意パスを消さないよう
        tempdir 直下の `agent_inbox_reply_*.txt` / `agent_inbox_new_*.txt` だけを対象にする。
        """
        if not path:
            return
        try:
            base = os.path.basename(path)
            if not base.endswith(".txt"):
                return
            if not (base.startswith("agent_inbox_reply_") or base.startswith("agent_inbox_new_")):
                return
            real = os.path.realpath(path)
            temp_root = os.path.realpath(tempfile.gettempdir())
            if os.path.dirname(real) != temp_root:
                return
            if os.path.isfile(real):
                os.unlink(real)
        except OSError:
            pass

    @classmethod
    def abort_created_run(cls, pid: int) -> None:
        """B162: 作成直後の run を止めて追跡・仮行から下ろす。

        作成後の exec_policy 永続化に失敗した時に呼ぶ。走らせたままにすると
        pending が無いので、ユーザーが指定した readonly/standard が消えて
        既定 yolo のスレッドが残る（fail-open）。
        """
        pid = int(pid)
        query_file = None
        if cls._store is not None:
            try:
                row = cls._store.get_active_run(f"{cls.CREATED_ROW_PREFIX}{pid}", pid)
                query_file = (row or {}).get("query_file")
            except Exception:
                query_file = None
        with cls._lock:
            cls._created_runs.pop(pid, None)
            cls._create_policy_info.pop(pid, None)
        cls._drop_created_row(pid)
        cls._remove_temp_query_file(query_file)
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass

    @classmethod
    def _drop_created_row(cls, pid: int) -> None:
        """作成 run の仮行（`created:<pid>`）を消す。本行へ移行した時に呼ぶ。"""
        if cls._store is None:
            return
        try:
            cls._store.delete_active_run(f"{cls.CREATED_ROW_PREFIX}{int(pid)}")
        except Exception:
            pass

    @classmethod
    def _record_vanished_run(cls, thread_id: str, pid: int) -> None:
        """bridge 停止中に終わった run を「終了 run」として記録する（通知の根拠を残す）。"""
        try:
            cls.record_adopted_exit(thread_id, pid)
        except Exception:
            pass


    @classmethod
    def adopted_pid(cls, thread_id: str) -> Optional[int]:
        with cls._lock:
            return cls._adopted.get(thread_id)

    @classmethod
    def adopted_runs(cls) -> List[dict]:
        """引き継いだ実行中 run の一覧（boot 時に終了監視を張るため）。"""
        with cls._lock:
            return [{"thread_id": tid, "pid": pid} for tid, pid in cls._adopted.items()]

    @classmethod
    def record_adopted_exit(
        cls, thread_id: str, pid: int, exit_code: Optional[int] = None
    ) -> Optional[RunRecord]:
        """再起動を跨いだ(adopted) run の終了を「終了 run」として記録する。

        B74: adopted run は reaper を持たないため、終了しても `_last_runs` /
        `finished_runs` / `finished_run_history` のどこにも残らず、
        `GET /runs?finished_only=true&since=` が 0 件になって完了通知(N1)が
        永久に落ちていた。watcher が pid の終了を観測した時点で記録する。
        exit_code は spawn していないので取れない（None のまま。推測しない）。

        B102: 記録は (thread_id, pid) で冪等。観測者（is_running / watcher）が2つあり、
        その間に同じスレッドの次の run が終わって `_last_runs` が置き換わっても
        二重記録しないよう、`_last_runs` とは別に記録済み pid を控える。
        """
        now = time.time()
        key = (thread_id, int(pid))
        cancelling = False
        with cls._lock:
            for old_key, ts in list(cls._adopted_exit_recorded.items()):
                if now - ts > cls.ADOPTED_EXIT_RECORD_TTL:
                    cls._adopted_exit_recorded.pop(old_key, None)
            if key in cls._adopted_exit_recorded:
                return None
            # B167: cancel 経由で止めた run は「誰がどう止めたか」を bridge が知っている。
            # exit_code=None のままにすると Android が「完了」と表示/通知する。
            cancelling = cls._cancelling_pid.get(thread_id) == int(pid)
        row: Optional[dict] = None
        if cls._store is not None:
            try:
                row = cls._store.get_active_run(thread_id, pid)
            except Exception:
                row = None
        # B202: 再起動前に書かれた本文入り一時ファイルを回収する（行からパスを読む）
        cls._remove_temp_query_file((row or {}).get("query_file"))
        started_at = _parse_started_at((row or {}).get("started_at"), now)
        log_path = (row or {}).get("log_path") or ""
        if not log_path:
            log_dir = os.environ.get("AGENT_INBOX_REPLY_LOG_DIR", "/tmp/agent-inbox-replies")
            safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", thread_id)
            log_path = os.path.join(log_dir, f"{safe_id}.log")
        record = RunRecord(
            thread_id=thread_id,
            agent=(row or {}).get("agent") or "",
            pid=pid,
            started_at=started_at,
            log_path=log_path,
            cwd=(row or {}).get("cwd") or "",
            proc=None,
        )
        record.finished_at = now
        if exit_code is None and cancelling:
            # cancel が送ったのは SIGTERM（escalation の SIGKILL も「中断」扱いの同値）。
            # spawn していない run の実際の終了コードは取れないが、cancel 起因なら
            # -SIGTERM で記録する（Android: isInterruptedExit → 「中断」通知/実行カード）。
            exit_code = -int(signal.SIGTERM)
        record.exit_code = exit_code
        with cls._lock:
            prev = cls._last_runs.get(thread_id)
            if prev is not None and prev.finished_at is not None:
                # 同じ run を二度記録しない／既により新しい終了 run がある場合は上書きしない
                if prev.pid == pid or prev.finished_at >= now:
                    return None
            cls._last_runs[thread_id] = record
            cls._adopted_exit_recorded[key] = now
        if cls._store is not None:
            try:
                cls._store.set_finished_run(
                    thread_id=record.thread_id,
                    agent=record.agent,
                    pid=record.pid,
                    started_at=record.started_at,
                    finished_at=record.finished_at,
                    exit_code=record.exit_code,
                    log_path=record.log_path,
                    cwd=record.cwd,
                )
                cls._store.set_finished_run_history(
                    thread_id=record.thread_id,
                    agent=record.agent,
                    pid=record.pid,
                    started_at=record.started_at,
                    finished_at=record.finished_at,
                    exit_code=record.exit_code,
                    log_path=record.log_path,
                    cwd=record.cwd,
                )
            except Exception:
                pass
            try:
                cls._store.delete_active_run_if_pid(thread_id, pid)
            except Exception:
                pass
        return record

    @classmethod
    def watch_adopted_run(cls, thread_id: str, pid: int, on_exit=None) -> None:
        """引き継いだ run の終了を監視し、終わったら on_exit を呼ぶ（キューの続行用）。

        B72: 同じ (thread_id, pid) に対して watcher は1本だけ立てる。pump は
        「adopted run が走っている」間ずっと呼ばれ得るので、毎回スレッドを
        作ると /queue を連投したぶんだけ無駄に増える。
        B74: 終了時は record_adopted_exit() で「終了 run」として記録する（通知の根拠）。
        また watcher より後に渡された on_exit は `_adopted_on_exit` に控えて
        watcher が拾う（boot 時に on_exit 無しで張り、後からキュー用の on_exit が
        来ても取りこぼさない）。
        """
        with cls._lock:
            if cls._adopted_watchers.get(thread_id) == pid:
                if on_exit is not None and thread_id not in cls._adopted_on_exit:
                    cls._adopted_on_exit[thread_id] = on_exit
                return
            cls._adopted_watchers[thread_id] = pid
            if on_exit is not None:
                cls._adopted_on_exit[thread_id] = on_exit

        def _watch():
            try:
                while True:
                    with cls._lock:
                        # B158: cancel が「別人の pid」と判定して adopted 行を捨てた時は
                        # watcher 登録も外す。登録が消えたら、この pid の終了をこの run の
                        # 完了として記録せず静かに終了する（無関係な pid が後日終了した
                        # タイミングで偽の完了通知 N1 が出るのを防ぐ）。
                        if cls._adopted_watchers.get(thread_id) != pid:
                            return
                    if not _pid_alive(pid):
                        break
                    time.sleep(1.0)
                with cls._lock:
                    if cls._adopted_watchers.get(thread_id) != pid:
                        return
                    if cls._adopted.get(thread_id) == pid:
                        cls._adopted.pop(thread_id, None)
                try:
                    cls.record_adopted_exit(thread_id, pid)
                except Exception:
                    pass
                # B168: record_adopted_exit は `_cancelling_pid` を見て「cancel で止めた run」を
                # 判定する（B167）。clear はその後に（is_running 経路と同じ順序）。watcher は
                # 通常の終了観測経路なので、ここで消さないと cancel した adopted run の
                # 「中断中」フラグがスレッドに残り続けていた（is_running 経路だけが clear する非対称）。
                with cls._lock:
                    cls._clear_cancelling(thread_id, pid)
                if cls._store is not None:
                    try:
                        cls._store.delete_active_run_if_pid(thread_id, pid)
                    except Exception:
                        pass
                with cls._lock:
                    callback = cls._adopted_on_exit.pop(thread_id, None)
                if callback is not None:
                    try:
                        callback()
                    except Exception:
                        pass
            finally:
                with cls._lock:
                    if cls._adopted_watchers.get(thread_id) == pid:
                        cls._adopted_watchers.pop(thread_id, None)
                        cls._adopted_on_exit.pop(thread_id, None)

        threading.Thread(target=_watch, daemon=True).start()

    @classmethod
    def last_policy_info(cls, thread_id: str) -> dict:
        with cls._lock:
            return dict(cls._policy_info.get(thread_id) or {})

    @classmethod
    def last_create_policy_info(cls, pid: int) -> dict:
        """新規作成（create_session）で適用した実効ポリシー（pid キー・B160）。"""
        key = int(pid)
        now = time.time()
        with cls._lock:
            for old_pid, entry in list(cls._create_policy_info.items()):
                if now - float(entry.get("_ts", 0.0)) > cls.CREATE_POLICY_INFO_TTL:
                    cls._create_policy_info.pop(old_pid, None)
            entry = cls._create_policy_info.get(key)
            if not entry:
                return {}
            return {k: v for k, v in entry.items() if k != "_ts"}

    @classmethod
    def _adopted_record(cls, thread_id: str, pid: int) -> RunRecord:
        """adopted run（再起動で引き継いだ実行中 run）を RunRecord に組み立てる。

        B78: adopted run は `_runs` に居ないため、そのままだと `/runs` と
        `/threads/{id}/run` から見えず「実行中なのに idle」と誤表示していた。
        実行中 pid の永続行（active_runs）から agent/started_at/log_path を復元する。
        """
        row: Optional[dict] = None
        store = cls._store
        if store is not None:
            try:
                row = store.get_active_run(thread_id, pid)
            except Exception:
                row = None
        started_at = _parse_started_at((row or {}).get("started_at"), time.time())
        log_path = (row or {}).get("log_path") or ""
        if not log_path:
            log_dir = os.environ.get("AGENT_INBOX_REPLY_LOG_DIR", "/tmp/agent-inbox-replies")
            safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", thread_id)
            log_path = os.path.join(log_dir, f"{safe_id}.log")
        return RunRecord(
            thread_id=thread_id,
            agent=(row or {}).get("agent") or "",
            pid=pid,
            started_at=started_at,
            log_path=log_path,
            cwd=(row or {}).get("cwd") or "",
            proc=None,
            adopted_pid=pid,
        )

    @classmethod
    def run_status(cls, thread_id: str, tail_lines: int = 8) -> Optional[dict]:
        """スレッドの実行状態を返す。未実行なら None。"""
        with cls._lock:
            record = cls._runs.get(thread_id) or cls._last_runs.get(thread_id)
            adopted = cls._adopted.get(thread_id)
        # B78: 再起動を跨いで走っている run は _runs に無い。さらに `_last_runs` には
        # 再起動前の「終了済み run」が復元されているため、それを優先すると
        # running=false（＝終わった）と誤表示する。生きている adopted run を先に見る。
        if record is None or not record.is_alive():
            if adopted is not None and _pid_alive(adopted):
                record = cls._adopted_record(thread_id, adopted)
        if record is None:
            return None
        return record.to_dict(tail_lines)

    @classmethod
    def active_runs(cls, tail_lines: int = 1, since: Optional[float] = None) -> List[dict]:
        """現在走っている全 run（別スレッド含む）を新しい順で返す。

        since (epoch 秒) を渡すと、その時刻より後に開始した run だけに絞る。
        B78: 再起動で引き継いだ adopted run も含める（含めないと `/runs` が空になり、
        Android は「実行中」を検知できず追いかけポーリング＝完了通知が止まる）。
        """
        with cls._lock:
            records = list(cls._runs.values())
            adopted = dict(cls._adopted)
        alive = [
            r for r in records
            if r.is_alive() and (since is None or r.started_at > since)
        ]
        seen = {r.thread_id for r in alive}
        for tid, pid in adopted.items():
            if tid in seen or not _pid_alive(pid):
                continue
            record = cls._adopted_record(tid, pid)
            if since is not None and record.started_at <= since:
                continue
            alive.append(record)
        alive.sort(key=lambda r: r.started_at, reverse=True)
        return [r.to_dict(tail_lines) for r in alive]

    @classmethod
    def finished_runs(cls, since: Optional[float] = None, tail_lines: int = 1) -> List[dict]:
        """直近終了した run を新しい順で返す（通知の差分取得用）。

        B70: 通知対象は「スレッドごとの最新1件（メモリ `_last_runs`）」だけでは足りない。
        キューで同じスレッドを連続実行すると中間の完了が通知から落ちるため、
        終了 run の履歴（sqlite `finished_run_history`）も合わせて返す。
        `_last_runs` は `/threads/{id}/run` の「最新状態」用としてそのまま残す。
        since (epoch 秒) を渡すと finished_at > since のものだけに絞る。
        """
        with cls._lock:
            memory = list(cls._last_runs.values())
        picked: List[RunRecord] = []
        seen = set()
        for record in memory:
            if record.finished_at is None:
                continue
            key = (record.thread_id, round(record.finished_at, 6))
            seen.add(key)
            picked.append(record)

        store = cls._store
        if store is not None:
            try:
                rows = store.list_finished_run_history(limit=cls.FINISHED_HISTORY_LIMIT)
            except Exception:
                # 旧スキーマ等で履歴が読めなくても、メモリ分だけで応答する
                rows = []
            for row in rows:
                try:
                    key = (row["thread_id"], round(float(row["finished_at"]), 6))
                except Exception:
                    continue
                if key in seen:
                    continue
                seen.add(key)
                try:
                    picked.append(RunRecord.restore(row))
                except Exception:
                    continue

        picked = [
            r for r in picked
            if r.finished_at is not None and (since is None or r.finished_at > since)
        ]
        picked.sort(key=lambda r: r.finished_at or 0.0, reverse=True)
        return [r.to_dict(tail_lines) for r in picked]

    @classmethod
    def is_running(cls, thread_id: str) -> bool:
        with cls._lock:
            proc = cls._active_procs.get(thread_id)
            if proc is not None and proc.poll() is None:
                return True
            if proc is not None:
                cls._active_procs.pop(thread_id, None)
            adopted = cls._adopted.get(thread_id)
        if adopted is not None:
            if _pid_alive(adopted):
                return True
            # 引き継いだ run も終わっている（cancel 後など）。ここで掃除する。
            # B101: active_runs 行を捨てる前に record_adopted_exit() を通す。行を先に
            # 消すと agent / started_at / log_path / cwd を復元できず、watcher(1秒間隔)
            # より先に状態確認（GET /queue の running・/reply・キュー pump）が終了を
            # 観測した時点で、完了記録が agent="" / 実行時間0秒 の壊れた行になる
            # （＝完了通知 N1 の中身が失われる）。記録は (thread_id, pid) で冪等なので
            # 後から watcher が同じ run を記録しても二重にはならない。
            with cls._lock:
                if cls._adopted.get(thread_id) == adopted:
                    cls._adopted.pop(thread_id, None)
            try:
                cls.record_adopted_exit(thread_id, adopted)
            except Exception:
                pass
            # B167: `_cancelling_pid` は record_adopted_exit が「cancel で止めた run」を
            # 見分けるのに使う。ここで先に消すと is_running 経由の記録が cancel を見失い、
            # exit_code が None（＝Android で「完了」通知）に戻る。
            with cls._lock:
                cls._clear_cancelling(thread_id, adopted)
            if cls._store is not None:
                try:
                    cls._store.delete_active_run_if_pid(thread_id, adopted)
                except Exception:
                    pass
        return False

    @classmethod
    def running_thread_ids(cls) -> set:
        """実行中スレッドの集合（`is_running()` を全スレッド分呼ばずに済ませる）。

        B134: `GET /stats` は 2763 スレッドを1行ずつ `is_running(thread_id)` で
        確認していた（1リクエストで 2763 回のロック取得＋dict 参照。実測
        in-process /stats 4.28ms のうち約 0.9ms）。実際に run を持ち得るのは
        `_active_procs` / `_adopted` に載っているスレッドだけなので、その
        キー集合（通常 0〜数件）に対してだけ `is_running()` を呼ぶ。
        終了済み proc の掃除・adopted run の終了記録といった副作用も
        `is_running()` 側にそのまま残る（レース時の契約を変えない）。
        """
        with cls._lock:
            candidates = set(cls._active_procs) | set(cls._adopted)
        return {tid for tid in candidates if cls.is_running(tid)}

    @classmethod
    def wait_until_stopped(cls, thread_id: str, timeout: Optional[float] = None) -> bool:
        """スレッドの run が実際に終了するまで待つ（終了したら True）。

        B79: `cancel()` は B71 以降「シグナルを送るだけ」なので、シグナル直後に
        セッションDBを書き換える操作（rewind）を行うと、まだ生きている CLI が
        切り詰めた後でターン末尾のメッセージを書き戻す（実測: rewind が
        200 removed_count=1 を返した直後に assistant メッセージが復活）。
        shutdown 中のプロセスが DB を触らないことを保証するため、
        `is_running()` が False になる（＝reaper/watcher が終了を観測した）まで
        0.1s 間隔でポーリングする。

        SIGTERM を無視する CLI は cancel 側の escalation（`CANCEL_KILL_GRACE`）が
        猶予後に SIGKILL するので、既定 timeout（猶予+3秒）内に終わる。
        タイムアウトしても False を返すだけで何も殺さない（呼び出し側が拒否判断する）。
        """
        limit = timeout if timeout is not None else cls.CANCEL_KILL_GRACE + 3.0
        deadline = time.time() + max(0.0, limit)
        while time.time() < deadline:
            if not cls.is_running(thread_id):
                return True
            time.sleep(0.1)
        return not cls.is_running(thread_id)

    @classmethod
    def _schedule_kill_escalation(cls, thread_id: str, proc) -> None:
        """SIGTERM を無視する run を一定時間後に SIGKILL する（スレッドの詰まり防止）。"""
        grace = cls.CANCEL_KILL_GRACE

        def _escalate():
            try:
                proc.wait(timeout=grace)
                return  # 自力で終了した
            except Exception:
                pass
            if proc.poll() is not None:
                return
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        threading.Thread(target=_escalate, daemon=True).start()

    @classmethod
    def _schedule_adopted_kill(
        cls, thread_id: str, pid: int, agent: str, external_id: str
    ) -> None:
        """B77: 再起動で引き継いだ(adopted) run が SIGTERM を無視してもスレッドが詰まらないよう SIGKILL へ escalate。

        B109: cancel の pgrep フォールバックで SIGTERM を送った pid にも同じ猶予/SIGKILL を
        適用する（追跡外の run は in-memory の proc を持たないため `_schedule_kill_escalation`
        が使えない）。

        再起動で引き継いだ run は `subprocess.Popen` を持たないため `proc.wait()` で
        待てない。`_pid_alive` で猶予時間ポーリングし、生き残っていたら SIGKILL する。
        B75 と同じく、pid 再利用で無関係なプロセスを殺さないよう SIGKILL 前に
        cmdline がその agent の run らしいことを再確認する（不一致なら殺さない）。
        """
        grace = cls.CANCEL_KILL_GRACE

        def _escalate():
            end = time.time() + grace
            while time.time() < end:
                if not _pid_alive(pid):
                    return  # 自力で終了した
                time.sleep(0.2)
            if not _pid_alive(pid):
                return
            if not cls._adopted_process_is_run(thread_id, pid, agent, external_id):
                print(
                    f"[cancel] skip pid {pid}: cmdline is not a {agent} process",
                    flush=True,
                )
                return
            try:
                # dispatch は start_new_session=True なので通常はセッションリーダー。
                # 念のため非リーダーの pid では killpg しない（bridge 自身のグループを撃たない）。
                if os.getsid(pid) == pid:
                    os.killpg(pid, signal.SIGKILL)
                else:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass

        threading.Thread(target=_escalate, daemon=True).start()

    @classmethod
    def cancel(cls, thread: ThreadSummary) -> bool:
        cancelled = False
        # B185: /reply(dispatch_now) もキューの pump も、スレッドロックを保持したまま
        # ReplyDispatcher.dispatch() の中で Popen してから _active_procs へ登録する。
        # ロックを取らずに _active_procs を読むと、spawn 中（proc 未登録）の窓に入った
        # cancel が「実行中なし」と判定して False を返し、直後に始まった run がそのまま
        # 走り続ける（＝停止ボタンが効かない）。同じロックを取って登録済みの proc を
        # 見ることで、dispatch と直列化して必ず新しい proc にシグナルを送る。
        # pgrep フォールバック（最大3秒）はロックの外に置き、dispatch を待たせ続けない。
        lock = RunQueue._thread_lock(thread.id)
        lock.acquire()
        try:
            # B71: ここで _active_procs から外さない。プロセスが実際に終了するまでは
            # 実行中として扱い、reaper が pop する（cancel 直後の二重 dispatch 防止）。
            with cls._lock:
                proc = cls._active_procs.get(thread.id)
                # B155: 「中断中」かどうかは *その run の pid* で判定する。スレッド単位の
                # `thread.id in cls._cancelling` だと、前の run A の中断中フラグが reaper に
                # クリアされる前の窓（is_running は proc.poll() で先に False になる）に
                # dispatch された次の run B の初回 cancel まで SIGKILL になり、CLI の
                # graceful shutdown（セッションDBのフラッシュ）を飛ばしていた
                # （実測: A の reaper をロック前で止め、B を dispatch → cancel で SIGKILL）。
                cancelling_pid = cls._cancelling_pid.get(thread.id)
            # 実行中（poll() is None）のときだけシグナルを送る。既に終了していれば送る相手はいない。
            if proc is not None and proc.poll() is None:
                # 2回目の cancel は即 SIGKILL（1回目は SIGTERM）
                already = cancelling_pid == proc.pid
                sig = signal.SIGKILL if already else signal.SIGTERM
                try:
                    os.killpg(os.getpgid(proc.pid), sig)
                    cancelled = True
                except ProcessLookupError:
                    pass
                except Exception:
                    try:
                        if sig == signal.SIGKILL:
                            proc.kill()
                        else:
                            proc.terminate()
                        cancelled = True
                    except Exception:
                        pass
                if cancelled and not already:
                    with cls._lock:
                        cls._cancelling[thread.id] = time.time()
                        cls._cancelling_pid[thread.id] = proc.pid
                    cls._schedule_kill_escalation(thread.id, proc)

            # B55: 再起動を跨いで生きている run は _active_procs に居ないので別途止める。
            # B71: ここでも _adopted を即座に消さない（消すと cancel 直後に二重 dispatch される）。
            # 生存確認は is_running() / watcher が行い、死んだら掃除する。
            adopted = cls.adopted_pid(thread.id)
            if adopted is not None and _pid_alive(adopted):
                # B80: active_runs の行は残るが pid が再利用されていることがある（bridge が
                # SIGKILL され、run も同時に死んだ後の再起動など）。cmdline を確かめずに
                # killpg すると無関係なプロセス（別セッションのシェル等）を殺す。B75 と同じ基準で
                # 「external_id を持ち、argv に agent バイナリ名がある」ことを要求する。
                cmdline = cls._process_cmdline(adopted)
                if cmdline is None:
                    # /proc が読めない: 誤殺しない側に倒し、追跡は残す（二重 dispatch 防止は維持）
                    print(
                        f"[cancel] skip pid {adopted}: cmdline unreadable",
                        flush=True,
                    )
                elif not cls._adopted_process_is_run(
                    thread.id,
                    adopted,
                    thread.agent,
                    thread.external_id or "",
                    args=cmdline,
                ):
                    # 別人の pid: 殺さず、この行は stale として捨てる（thread が永久に running で
                    # 詰まるのを防ぐ。reply 409 / キューの停止もこの行が原因）。
                    print(
                        f"[cancel] skip pid {adopted}: cmdline is not a {thread.agent} process",
                        flush=True,
                    )
                    with cls._lock:
                        if cls._adopted.get(thread.id) == adopted:
                            cls._adopted.pop(thread.id, None)
                        # B158: この pid は「別プロセス」として捨てた。対応する watcher 登録も
                        # 外しておかないと、pid が後日終了した時に record_adopted_exit() が
                        # 走り、agent="" の偽の完了 run が履歴/通知(N1)に載ってしまう。
                        if cls._adopted_watchers.get(thread.id) == adopted:
                            cls._adopted_watchers.pop(thread.id, None)
                            cls._adopted_on_exit.pop(thread.id, None)
                        cls._clear_cancelling(thread.id, adopted)
                    if cls._store is not None:
                        try:
                            cls._store.delete_active_run_if_pid(thread.id, adopted)
                        except Exception:
                            pass
                else:
                    # B155: adopted も同じく pid 単位で「同じ run の2回目か」を判定する
                    already_adopted = cancelling_pid == adopted
                    sig = signal.SIGKILL if already_adopted else signal.SIGTERM
                    adopted_termed = False
                    try:
                        # dispatch は start_new_session=True なので通常はセッションリーダー。
                        # 非リーダーの pid で killpg すると bridge 自身のグループを撃ちうるので、
                        # B77 の escalation と同じくリーダーの時だけ killpg する。
                        if os.getsid(adopted) == adopted:
                            os.killpg(adopted, sig)
                        else:
                            os.kill(adopted, sig)
                        cancelled = True
                        adopted_termed = True
                    except ProcessLookupError:
                        pass
                    except Exception:
                        try:
                            os.kill(adopted, sig)
                            cancelled = True
                            adopted_termed = True
                        except Exception:
                            pass
                    if adopted_termed and not already_adopted:
                        with cls._lock:
                            cls._cancelling[thread.id] = time.time()
                            cls._cancelling_pid[thread.id] = adopted
                        # B77: adopted run は reaper が無いので、SIGTERM を無視されると
                        # スレッドが永久に running のまま（reply 409・キュー停止）。猶予後に SIGKILL。
                        cls._schedule_adopted_kill(
                            thread.id, adopted, thread.agent, thread.external_id or ""
                        )
        finally:
            lock.release()

        if not cancelled and thread.external_id:
            try:
                res = subprocess.run(
                    ["pgrep", "-f", thread.external_id],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                matched: list[int] = []
                if res.returncode == 0:
                    my_pid = os.getpid()
                    for line in res.stdout.splitlines():
                        line = line.strip()
                        if not line.isdigit():
                            continue
                        pid = int(line)
                        if pid == my_pid:
                            continue
                        # B75: pgrep -f は「cmdline にセッションIDを含むだけ」の無関係な
                        # プロセス（検証用シェル・`opencode session delete <id>` 等）も拾い、
                        # 2026-12-12 に実作業シェルを殺した。agent バイナリらしい argv を
                        # 持つプロセスだけを対象にする（取りこぼしより誤殺を避ける）。
                        if not cls._looks_like_agent_process(pid, thread.agent, thread.external_id):
                            print(
                                f"[cancel] skip pid {pid}: cmdline is not a {thread.agent} process",
                                flush=True,
                            )
                            continue
                        matched.append(pid)
                if matched:
                    # B196: pgrep は最大3秒かかるためスレッドロックの外で走らせる（B185）が、
                    # その間に同じスレッドへ新しい run が dispatch されると、この cancel は
                    # 「以前の状態」に対する古いタブ/誤タップなのに、pgrep が拾った新 run へ
                    # SIGTERM を送ってしまう（実測: cancel が idle で lock を離れた直後に
                    # /reply が spawn され、新 run が exit_code=-15 で殺された）。
                    # 送信直前に同じスレッドロックを取り、追跡中の生きた run が居れば
                    # （＝この cancel の後に始まった run）何もせず False を返す。
                    lock.acquire()
                    try:
                        proc_now = cls._active_procs.get(thread.id)
                        adopted_now = cls.adopted_pid(thread.id)
                        new_run_running = (
                            proc_now is not None and proc_now.poll() is None
                        ) or (adopted_now is not None and _pid_alive(adopted_now))
                        if new_run_running:
                            print(
                                f"[cancel] skip pgrep matches {matched} on {thread.id}: "
                                "a new run was dispatched while pgrep was in flight",
                                flush=True,
                            )
                            matched = []
                        signaled: list[int] = []
                        for pid in matched:
                            try:
                                os.kill(pid, signal.SIGTERM)
                                cancelled = True
                                signaled.append(pid)
                            except ProcessLookupError:
                                pass
                        # B109: pgrep で見つけた run は in-memory の proc も active_runs 行も無いため、
                        # 従来は SIGTERM を1回送るだけで escalation が無かった。TERM を無視する CLI
                        # はそのまま走り続け、cancelled=true を返しつつ実体は生きている（実測: 9秒後も
                        # 生存）。次に同じスレッドへ /reply すると同一セッションに2本目が載る＝
                        # B67/B71 が防いでいる事故そのもの。B77 と同じ猶予後 SIGKILL
                        # （直前に cmdline 再確認・非セッションリーダーには killpg しない）を張る。
                        for pid in signaled:
                            # B169: 追跡を失った run でも、SIGTERM を送った pid を adopted run と
                            # 同じ扱いにして _adopted / _cancelling_pid に登録する。登録しないと
                            # 猶予中に is_running() が False のまま（次の /reply が 202 で同じ
                            # セッションへ二重 spawn）・2回目の cancel も SIGKILL にならない・
                            # watcher が居ないので終了記録（N1 の中断通知）が残らない。
                            with cls._lock:
                                cls._adopted[thread.id] = pid
                                cls._cancelling[thread.id] = time.time()
                                cls._cancelling_pid[thread.id] = pid
                            cls._schedule_adopted_kill(
                                thread.id, pid, thread.agent, thread.external_id
                            )
                            cls.watch_adopted_run(
                                thread.id,
                                pid,
                                on_exit=lambda t=thread: RunQueue.pump(t),
                            )
                    finally:
                        lock.release()
            except Exception:
                pass

        # B103: mark_idle は「実際に中断した run がある」時だけ行う。従来は無条件だったため、
        # 止める相手が居ない cancel（誤タップ・既に終了した run・追跡を失った run）でも
        # 共有の hermes state.db の sessions.ended_at に *タップ時刻* が刻まれていた。
        # ended_at は COALESCE で書くので、後から本当に実行中 run を cancel しても値は
        # 更新されず（誤った終了時刻が固定）、しかもその行は hermes 側で「終了済み」扱いに
        # なり sessions archive/prune の対象（ended_at IS NOT NULL）へ繰り上がる
        # （実測: 隔離 :8766 で cancelled=false の cancel が ended_at を書き、直後の実 cancel で
        # も同じ値のまま）。シグナルを送った時（proc / adopted / pgrep のいずれか）だけ書く。
        if cancelled and thread.agent == "hermes":
            try:
                HermesAdapter.mark_idle(thread.external_id)
            except Exception:
                pass
        return cancelled

    @classmethod
    def _agent_binary_names(cls, agent: str) -> set:
        """cancel の pgrep フォールバックで「その agent のプロセス」と見なす basename。"""
        names = {agent}
        env_key = {
            "hermes": "HERMES_BIN",
            "agy": "AGY_BIN",
            "opencode": "OPENCODE_BIN",
        }.get(agent)
        if env_key:
            override = (os.environ.get(env_key) or "").strip()
            if override:
                names.add(os.path.basename(override))
        return {n for n in names if n}

    @classmethod
    def _process_cmdline(cls, pid: int) -> Optional[List[str]]:
        """pid の argv を読む（読めなければ None = 判定不能）。"""
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
        except Exception:
            return None
        args = [a.decode("utf-8", "replace") for a in raw.split(b"\x00") if a]
        return args or None

    @classmethod
    def _cmdline_has_run_shape(cls, args: List[str], agent: str) -> bool:
        """argv が「その agent の run を起動する形」かを判定する（B205・純関数）。

        B75 は agent バイナリ名と external_id の包含だけを見たため、同じバイナリの
        保守サブコマンド（例: `opencode session delete <id>`）も「実行中の run」に
        見えた。cancel の pgrep フォールバックがそれを SIGTERM し、adopted として
        追跡して偽の完了 run（N1 通知・中断扱い）まで記録していた（実測: 直接起動した
        `opencode session delete <sid>` が exit_code=-15 / cancel()=true）。
        dispatch()/作成 run が実際に起動する形だけを許可し、未知の agent は拒否する
        （fail closed: 取りこぼしより誤殺を避ける）。
        """
        tail = args[1:]
        if agent == "hermes":
            return "chat" in tail
        if agent == "opencode":
            return "run" in tail
        if agent == "agy":
            return any(a == "--conversation" or a.startswith("--print") for a in tail)
        return False

    @classmethod
    def _cmdline_matches_agent(cls, args: List[str], agent: str, external_id: str) -> bool:
        """argv が「external_id を持つ agent の実行」に見えるか判定する（純関数）。

        B75: `pgrep -f <external_id>` は ID 文字列を含むだけの無関係なプロセスも返す。
        argv のどれかの basename が agent バイナリ名（`hermes` / `hermes-inbox-shim` /
        `agy` / `opencode` 等）であることを要求し、取りこぼしより誤殺を避ける。
        external_id が空の時は ID 一致を要求しない（バイナリ名だけで判定）。
        B205: さらに run の起動形（サブコマンド/フラグ）まで要求する。
        """
        if not args:
            return False
        if external_id and external_id not in " ".join(args):
            return False
        if not cls._cmdline_has_run_shape(args, agent):
            return False
        names = cls._agent_binary_names(agent)
        for arg in args:
            base = os.path.basename(arg.strip())
            if not base:
                continue
            if base in names:
                return True
            # hermes.sh / hermes-inbox-shim / agy.js のような派生名も許容する
            for name in names:
                if base.startswith(name + "-") or base.startswith(name + ".") or base.startswith(name + "_"):
                    return True
        return False

    @classmethod
    def _looks_like_agent_process(cls, pid: int, agent: str, external_id: str) -> bool:
        """pid の cmdline が「external_id を持つ agent の実行」に見えるか判定する。

        判定できない（/proc が読めない）場合は False（殺さない）。
        """
        args = cls._process_cmdline(pid)
        if args is None:
            return False
        return cls._cmdline_matches_agent(args, agent, external_id)

    @classmethod
    def _adopted_process_is_run(
        cls,
        thread_id: str,
        pid: int,
        agent: str,
        external_id: str,
        args: Optional[List[str]] = None,
    ) -> bool:
        """adopted pid が「そのスレッドの run」かを判定する（誤殺防止の最終ゲート）。

        B75/B80 は argv に external_id があることを要求した。しかし `POST /threads` の
        初回プロンプト（作成 run）は起動時点でセッションIDが存在せず、argv は
        `hermes chat --query-file <tmp> --oneshot` で external_id を含まない。
        そのため再起動後に引き継いだ作成 run を「別プロセス」と誤判定し、cancel が
        シグナルを送らずに追跡だけ捨てていた（実測: `cancelled=false` / プロセス生存 /
        `running=false` / 直後の `/reply` が 202 で同一セッションへ二重 spawn）。
        作成 run だけは、起動時に永続化した一時クエリファイルのパス（`active_runs.query_file`、
        mkstemp で一意）が argv に現れ、かつ starttime が一致する場合に同一 run とみなす
        （別セッションの agent プロセスや pid 再利用は一致しないので殺さない）。
        """
        argv = args if args is not None else cls._process_cmdline(pid)
        if argv is None:
            return False
        if cls._cmdline_matches_agent(argv, agent, external_id or ""):
            return True
        if not cls._cmdline_matches_agent(argv, agent, ""):
            return False
        # ここからは「argv にセッションIDが無い run」＝作成 run だけを対象にする。
        # 同一性の根拠は起動時に永続化した一時クエリファイルのパス（mkstemp で一意）と
        # starttime。どちらも一致しなければ無関係プロセスとみなして殺さない。
        store = cls._store
        if store is None:
            return False
        try:
            row = store.get_active_run(thread_id, pid)
        except Exception:
            return False
        if not row:
            return False
        query_file = row.get("query_file")
        if not query_file or query_file not in " ".join(argv):
            return False
        stored = _parse_start_ticks(row.get("start_ticks"))
        current = _proc_start_ticks(pid)
        if stored is not None and current is not None and stored != int(current):
            return False
        return True

    @classmethod
    def _resolve_bin(cls, env_key: str, default_name: str, fallback_path: str) -> Optional[str]:
        override = os.environ.get(env_key)
        if override:
            return override
        found = shutil.which(default_name)
        if found:
            return found
        expanded = os.path.expanduser(fallback_path)
        return expanded if os.path.isfile(expanded) else None

    @classmethod
    def dispatch(cls, thread: ThreadSummary, message: str) -> int:
        text = (message or "").strip()
        if not text:
            raise ValueError("Reply message must not be empty")

        cwd = thread.workspace if (thread.workspace and os.path.isdir(thread.workspace)) else os.path.expanduser("~")
        log_dir = os.environ.get("AGENT_INBOX_REPLY_LOG_DIR", "/tmp/agent-inbox-replies")
        os.makedirs(log_dir, exist_ok=True)
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", thread.id)
        log_path = os.path.join(log_dir, f"{safe_id}.log")

        temp_query_file: Optional[str] = None
        stdin_source = subprocess.DEVNULL
        extra_fp = None
        log_fp = None

        def _cleanup_pre_spawn() -> None:
            # B190: Popen に至る前のどの失敗でも一時クエリファイルと開いたハンドルを回収する。
            # 従来はログの open/write が try の外にあり、そこでの例外ごとに
            # メッセージ本文入りの agent_inbox_reply_*.txt が /tmp に残り
            # （opencode では開いた FD も漏れていた）。
            if log_fp is not None:
                try:
                    log_fp.close()
                except Exception:
                    pass
            if extra_fp is not None:
                try:
                    extra_fp.close()
                except Exception:
                    pass
            if temp_query_file and os.path.exists(temp_query_file):
                try:
                    os.unlink(temp_query_file)
                except OSError:
                    pass

        try:
            if thread.agent == "hermes":
                bin_path = cls._resolve_bin("HERMES_BIN", "hermes", "~/.local/bin/hermes")
                if not bin_path:
                    raise FileNotFoundError("hermes binary not found")
                fd, temp_query_file = tempfile.mkstemp(prefix="agent_inbox_reply_", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(text)
                cmd = [
                    bin_path,
                    "chat",
                    "--resume",
                    thread.external_id,
                    "--query-file",
                    temp_query_file,
                    "--oneshot",
                ]
            elif thread.agent == "opencode":
                bin_path = cls._resolve_bin("OPENCODE_BIN", "opencode", "~/.local/bin/opencode")
                if not bin_path:
                    raise FileNotFoundError("opencode binary not found")
                fd, temp_query_file = tempfile.mkstemp(prefix="agent_inbox_reply_", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(text)
                # argv 渡しだと CLI 側で引用符が付いたまま保存されるため stdin 経由で渡す
                extra_fp = open(temp_query_file, "rb")
                stdin_source = extra_fp
                cmd = [bin_path, "run", "--session", thread.external_id]
            elif thread.agent == "agy":
                bin_path = cls._resolve_bin("AGY_BIN", "agy", "~/.local/bin/agy")
                if not bin_path:
                    raise FileNotFoundError("agy binary not found")
                cmd = [
                    bin_path,
                    "--conversation",
                    thread.external_id,
                ]
            else:
                raise NotImplementedError(f"Reply is not supported for agent: {thread.agent}")

            # スレッドの exec_policy を実 argv へ解決する（未指定は yolo = 現行動作）
            effective_policy, policy_note, policy_flags = resolve_exec_flags(
                thread.agent, getattr(thread, "exec_policy", None)
            )
            # B211: hermes の standard は --yolo を外すだけだが、過去に /yolo を
            # 永続化したセッション（model_config.yolo_mode=true）を --resume すると
            # hermes が承認 bypass を再武装し、危険コマンドが素通りする（実測:
            # git push --force / rm -rf が approved）。消すフラグが無いので readonly へ降格。
            if (
                thread.agent == "hermes"
                and effective_policy == "standard"
                and hermes_session_persisted_yolo(thread.external_id)
            ):
                effective_policy, _, policy_flags = resolve_exec_flags("hermes", "readonly")
                policy_note = (
                    "hermes session has a persisted /yolo flag (yolo_mode=true); "
                    "standard downgraded to readonly (no CLI flag to clear it)"
                )
            if thread.agent == "agy":
                cmd.extend(policy_flags)
                cmd.append(f"--print={text}")
            else:
                cmd.extend(policy_flags)
            # B210: opencode は非 yolo の時だけ permission で bash/edit を deny する
            popen_env = (
                opencode_policy_env(effective_policy)
                if thread.agent == "opencode" else None
            )

            log_fp = open(log_path, "a", encoding="utf-8")
            log_fp.write(
                f"\n--- [{datetime.now(timezone.utc).isoformat()}] dispatch {thread.id} "
                f"policy={effective_policy}"
                f"{' note=' + policy_note if policy_note else ''} ---\n"
            )
            log_fp.flush()

            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdin=stdin_source,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=popen_env,
            )
        except Exception:
            _cleanup_pre_spawn()
            raise

        with cls._lock:
            cls._active_procs[thread.id] = proc
            cls._policy_info[thread.id] = {
                "requested_exec_policy": normalize_exec_policy(getattr(thread, "exec_policy", None)),
                "exec_policy": effective_policy,
                "policy_note": policy_note or None,
            }
            cls._runs[thread.id] = RunRecord(
                thread_id=thread.id,
                agent=thread.agent,
                pid=proc.pid,
                started_at=time.time(),
                log_path=log_path,
                cwd=cwd,
                proc=proc,
            )
            record = cls._runs[thread.id]
        # B55: 実行中 pid を永続化（bridge 再起動時の二重 dispatch 防止）
        if cls._store is not None:
            try:
                cls._store.set_active_run(
                    thread.id,
                    proc.pid,
                    record.started_at,
                    agent=thread.agent,
                    log_path=log_path,
                    cwd=cwd,
                    # B82: 再起動後の pid 再利用を検出できるよう、起動時刻も残す
                    start_ticks=_proc_start_ticks(proc.pid),
                    # B202: 再起動後に reaper が居なくなっても一時ファイルを回収できるよう残す
                    query_file=temp_query_file,
                )
            except Exception:
                pass

        def _reap():
            try:
                proc.wait()
            finally:
                log_fp.close()
                if extra_fp is not None:
                    try:
                        extra_fp.close()
                    except Exception:
                        pass
                if temp_query_file and os.path.exists(temp_query_file):
                    try:
                        os.unlink(temp_query_file)
                    except OSError:
                        pass
                # B94: 終了記録は「この dispatch の record」で行う。従来はここで
                # `_runs[thread.id]` を引き直していたが、`is_running()` は終了済み proc を
                # `_active_procs` から即座に外すため、終了直後〜本 reaper がロックを取るまでの
                # 間（unlink 等はロックの前）に /reply が入ると新しい run が同じキーへ載り、
                # 古い run の完了が finished_runs / finished_run_history に残らなかった
                # （＝完了通知(N1)が永久に落ちる）。record は dispatch 時点で確定している。
                finished_run: Optional[RunRecord] = None
                if record.finished_at is None:
                    with cls._lock:
                        if cls._active_procs.get(thread.id) is proc:
                            cls._active_procs.pop(thread.id, None)
                        record.finished_at = time.time()
                        record.exit_code = proc.returncode
                        if cls._runs.get(thread.id) is record:
                            # 通常経路: このスレッドの最新 run はこの run
                            cls._last_runs[thread.id] = record
                            cls._runs.pop(thread.id, None)
                            cls._clear_cancelling(thread.id, proc.pid)
                        else:
                            # 後から別の run が載っている。最新状態はそちらに任せ、
                            # この run は「終了 run」として履歴にだけ記録する。
                            # 直近1件（_last_runs）を古い run で巻き戻さない。
                            # B100: 中断中フラグもこの run のものだけ消す。消し忘れると
                            # 次の run の最初の cancel が即 SIGKILL になる。
                            cls._clear_cancelling(thread.id, proc.pid)
                            if cls._last_runs.get(thread.id) is None:
                                cls._last_runs[thread.id] = record
                    finished_run = record
                # B68: 直近終了 run を sqlite にも残す（再起動後の完了通知を落とさない）
                if finished_run is not None and cls._store is not None:
                    try:
                        # 履歴は常に残す。スレッドごと1行の最新行は、自分が最新の時だけ書く
                        # （B94: より新しい終了 run の行を古い run で上書きしない）。
                        if cls._last_runs.get(thread.id) is record:
                            cls._store.set_finished_run(
                                thread_id=record.thread_id,
                                agent=record.agent,
                                pid=record.pid,
                                started_at=record.started_at,
                                finished_at=record.finished_at,
                                exit_code=record.exit_code,
                                log_path=record.log_path,
                                cwd=record.cwd,
                            )
                        # B70: 通知の差分取得用に履歴（同一スレッドで複数）も残す
                        cls._store.set_finished_run_history(
                            thread_id=record.thread_id,
                            agent=record.agent,
                            pid=record.pid,
                            started_at=record.started_at,
                            finished_at=record.finished_at,
                            exit_code=record.exit_code,
                            log_path=record.log_path,
                            cwd=record.cwd,
                        )
                    except Exception:
                        pass
                # B55: 実行中 pid の永続行を掃除（新しい run の行は消さない）
                if cls._store is not None:
                    try:
                        cls._store.delete_active_run_if_pid(thread.id, proc.pid)
                    except Exception:
                        pass
                # 実行中キュー(B52): この run が終わったので次の指示があれば自動で dispatch する
                try:
                    RunQueue.pump(thread)
                except Exception:
                    # 次の1件が起動できなくても reaper を壊さない（失敗項目は pump 側で捨てる）
                    pass

        threading.Thread(target=_reap, daemon=True).start()
        return proc.pid

    # ---- B90: 新規セッション作成の初回プロンプトを run として追跡する ----

    @staticmethod
    def _agent_threads(agent: str) -> Optional[List[ThreadSummary]]:
        """エージェントのスレッド一覧（失敗したら None）。"""
        try:
            if agent == "hermes":
                return HermesAdapter.get_threads()
            if agent == "agy":
                return AgyAdapter.get_threads()
            if agent == "opencode":
                return OpenCodeAdapter.get_threads()
        except Exception:
            return None
        return None

    @classmethod
    def _agent_messages(cls, agent: str, external_id: str) -> List[ThreadMessage]:
        """エージェントのスレッドのメッセージ一覧（失敗したら空）。"""
        try:
            if agent == "hermes":
                return HermesAdapter.get_messages(external_id)
            if agent == "agy":
                return AgyAdapter.get_messages(external_id)
            if agent == "opencode":
                return OpenCodeAdapter.get_messages(external_id)
        except Exception:
            return []
        return []

    @classmethod
    def _first_user_text(cls, agent: str, thread: ThreadSummary) -> Optional[str]:
        for msg in cls._agent_messages(agent, thread.external_id):
            if msg.role == "user":
                return (msg.content or "").strip()
        return None

    @classmethod
    def _recovered_prompt(cls, rec: dict) -> Optional[str]:
        """B111: 復元した作成 run が CLI へ渡したプロンプト（一時ファイルが残っていれば）。"""
        path = rec.get("query_file")
        if not path:
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read().strip()
        except Exception:
            return None
        return text or None

    @classmethod
    def _forget_created_run(cls, rec: dict) -> None:
        pid = int(rec["pid"])
        with cls._lock:
            if cls._created_runs.get(pid) is rec:
                cls._created_runs.pop(pid, None)
        # B111: 追跡をやめた作成 run の仮行を残さない（再起動時の幽霊 adopt を防ぐ）
        if rec.get("thread_id") is None:
            cls._drop_created_row(pid)

    @staticmethod
    def _proc_exit_code(proc) -> Optional[int]:
        """Popen 互換オブジェクトの終了コード（テスト用スタブでも壊れないように）。"""
        return getattr(proc, "returncode", None)

    @classmethod
    def _store_finished_run(cls, run: RunRecord, latest: bool = True) -> None:
        """終了した run を sqlite に残す（再起動後の完了通知の根拠）。

        latest=False は「より新しい run が既に最新行を持っている」場合で、
        履歴（通知の差分取得用）だけを残し、スレッドごと1行の最新行は触らない。
        """
        if cls._store is None or run.finished_at is None:
            return
        try:
            if latest:
                cls._store.set_finished_run(
                    thread_id=run.thread_id,
                    agent=run.agent,
                    pid=run.pid,
                    started_at=run.started_at,
                    finished_at=run.finished_at,
                    exit_code=run.exit_code,
                    log_path=run.log_path,
                    cwd=run.cwd,
                )
            cls._store.set_finished_run_history(
                thread_id=run.thread_id,
                agent=run.agent,
                pid=run.pid,
                started_at=run.started_at,
                finished_at=run.finished_at,
                exit_code=run.exit_code,
                log_path=run.log_path,
                cwd=run.cwd,
            )
        except Exception:
            pass

    @classmethod
    def _finalize_created_run(cls, rec: dict) -> None:
        """作成 run が終了した時に、dispatch の reaper と同じ後始末をする。"""
        thread_id = rec.get("thread_id")
        proc = rec["proc"]
        if not thread_id:
            return
        with cls._lock:
            if cls._active_procs.get(thread_id) is proc:
                cls._active_procs.pop(thread_id, None)
            run = cls._runs.get(thread_id)
            finished_run: Optional[RunRecord] = None
            record_latest = True
            if run is not None and run.proc is proc:
                cls._clear_cancelling(thread_id, proc.pid)
                run.finished_at = rec.get("exited_at") or time.time()
                run.exit_code = rec.get("exit_code")
                cls._last_runs[thread_id] = run
                cls._runs.pop(thread_id, None)
                finished_run = run
                record_latest = True
            elif run is None or run.proc is not proc:
                # B105: 終了直後に同じスレッドへ次の run が載った。`is_running()` は
                # poll() 済みの proc を `_active_procs` から即座に外すので、この reaper が
                # ロックを取る前に `/reply` が入ると `_runs[thread_id]` は新しい run に
                # 置き換わる（新しい run が既に終わって `_runs` から消えていることもある）。
                # 従来はここで何もしなかったため、作成 run の完了が
                # finished_runs / finished_run_history のどちらにも残らず、完了通知(N1)が
                # 落ち、active_runs 行も残って再起動時に偽の完了が1件増えていた
                # （dispatch 側の同型バグ B94 と同じ穴）。
                latest_rec = cls._last_runs.get(thread_id)
                if latest_rec is not None and latest_rec.pid == int(proc.pid):
                    # 既にこの run が記録済み（一覧に現れる前の終了を _bind_created_run が
                    # 記録した場合）。履歴を二重に積まない＝通知も重複させない。
                    finished_run = None
                    record_latest = False
                else:
                    orphan = RunRecord(
                        thread_id=thread_id,
                        agent=rec.get("agent") or (run.agent if run is not None else ""),
                        pid=int(proc.pid),
                        started_at=rec["started_at"],
                        log_path=rec.get("log_path") or (run.log_path if run is not None else ""),
                        cwd=rec.get("cwd") or (run.cwd if run is not None else ""),
                        proc=proc,
                    )
                    orphan.finished_at = rec.get("exited_at") or time.time()
                    orphan.exit_code = (
                        rec.get("exit_code")
                        if rec.get("exit_code") is not None
                        else cls._proc_exit_code(proc)
                    )
                    cls._clear_cancelling(thread_id, proc.pid)
                    if latest_rec is None:
                        # まだ誰も終了記録を持っていない時だけ最新行にする
                        cls._last_runs[thread_id] = orphan
                    finished_run = orphan
                    record_latest = cls._last_runs.get(thread_id) is orphan
        if finished_run is not None:
            cls._store_finished_run(finished_run, latest=record_latest)
            if cls._store is not None:
                try:
                    cls._store.delete_active_run_if_pid(thread_id, proc.pid)
                except Exception:
                    pass
            thread = rec.get("thread")
            if thread is not None:
                # 実行中に積まれたキュー(N2)を流す（この run には reaper 以外の pump 呼び手が無い）
                try:
                    RunQueue.pump(thread)
                except Exception:
                    pass
        cls._forget_created_run(rec)

    @classmethod
    def _bind_created_run(cls, rec: dict, thread: ThreadSummary) -> None:
        """作成 run とスレッドを対応付けて、通常の run と同じ構造に載せる。"""
        proc = rec.get("proc")
        pid = int(rec["pid"])
        if proc is None:
            # B111: 再起動後に復元した rec は Popen を持たない（pid 監視のみ）
            alive = _pid_alive(pid)
        else:
            poll = getattr(proc, "poll", None)
            alive = bool(poll is not None and poll() is None)
        with cls._lock:
            if rec.get("thread_id") is not None:
                return
            rec["thread_id"] = thread.id
            rec["thread"] = thread
            cls._created_claimed[thread.id] = time.time()
            # B93: pending exec_policy をこのスレッドへ直接適用できるよう pid → thread を残す
            cls._created_pid_thread[int(pid)] = thread.id
            cls._created_pid_thread_ts[int(pid)] = time.time()
            run = RunRecord(
                thread_id=thread.id,
                agent=thread.agent,
                pid=pid,
                started_at=rec["started_at"],
                log_path=rec["log_path"],
                cwd=rec["cwd"],
                proc=proc,
            )
            if alive:
                if proc is not None:
                    cls._active_procs[thread.id] = proc
                    cls._runs[thread.id] = run
                else:
                    cls._adopted[thread.id] = pid
            else:
                run.finished_at = rec.get("exited_at") or time.time()
                run.exit_code = (
                    rec.get("exit_code")
                    if rec.get("exit_code") is not None
                    else cls._proc_exit_code(proc)
                )
                cls._last_runs[thread.id] = run
        if alive:
            if cls._store is not None:
                try:
                    cls._store.set_active_run(
                        thread.id,
                        pid,
                        rec["started_at"],
                        agent=thread.agent,
                        log_path=rec["log_path"],
                        cwd=rec["cwd"],
                        start_ticks=_proc_start_ticks(pid),
                        # 作成 run は argv にセッションIDが無いため、再起動後の
                        # cancel が同一 run を判定できるよう query_file を保持する
                        query_file=rec.get("query_file"),
                    )
                except Exception:
                    pass
                # 仮行（created:<pid>）は本行へ移行済み。二重に残さない。
                cls._drop_created_row(pid)
            if proc is None:
                # B111: 復元した run は reaper が無いので、終了記録は watcher に任せる
                cls.watch_adopted_run(thread.id, pid)
            return
        # 一覧に現れる前に終わっていた run: 完了通知の根拠を残して片付ける
        cls._store_finished_run(run)
        cls._drop_created_row(pid)
        cls._remove_temp_query_file(rec.get("query_file"))
        try:
            RunQueue.pump(thread)
        except Exception:
            pass
        cls._forget_created_run(rec)

    @classmethod
    def created_run_known_recent_ids(cls, pid: int) -> Optional[List[str]]:
        """作成 run が控えた「既存の直近スレッドID」を返す（B92）。

        POST /threads は pending exec_policy を保存する時点で「どのスレッドが
        既に存在していたか」を知らないため、作成 run のスナップショットを借りる。
        一覧を取れず追跡できなかった場合は None（呼び出し側は従来のヒューリスティック）。
        """
        with cls._lock:
            rec = cls._created_runs.get(int(pid))
            if rec is None:
                return None
            ids = rec.get("known_recent_ids")
            return list(ids) if ids is not None else None

    @classmethod
    def _created_unbound_grace(cls) -> float:
        raw = (os.environ.get("AGENT_INBOX_CREATED_UNBOUND_GRACE") or "").strip()
        if raw:
            try:
                return max(0.0, float(raw))
            except ValueError:
                pass
        return cls.CREATED_RUN_UNBOUND_GRACE

    @classmethod
    def created_run_claimed_thread_ids(cls) -> set:
        """作成 run が既に確保したスレッドIDの集合。

        pending exec_policy のヒューリスティック束縛で、他の作成 run のスレッドを
        横取りしないために使う（B93）。
        """
        with cls._lock:
            now = time.time()
            for tid, ts in list(cls._created_claimed.items()):
                if now - ts > 3600:
                    cls._created_claimed.pop(tid, None)
            return set(cls._created_claimed)

    @classmethod
    def created_run_thread_id(cls, pid: int) -> Optional[str]:
        """作成 run が対応付いたスレッドID（未対応付け・不明なら None）。"""
        pid = int(pid)
        now = time.time()
        with cls._lock:
            # 増え続けないよう TTL で掃除する（対応付けは1時間も要らない）
            for key, ts in list(cls._created_pid_thread_ts.items()):
                if now - ts > cls.CREATED_RUN_BIND_TTL:
                    cls._created_pid_thread_ts.pop(key, None)
                    cls._created_pid_thread.pop(key, None)
            return cls._created_pid_thread.get(pid)

    @classmethod
    def created_run_pid_alive(cls, pid: int) -> bool:
        """作成 run の pid がまだ生きているか（追跡が失われた後の保留判定用）。"""
        try:
            return _pid_alive(int(pid))
        except Exception:
            return True

    @classmethod
    def _created_rec_alive(cls, rec: dict) -> bool:
        """未対応付けの作成 run のプロセスがまだ生きているか（B192）。"""
        proc = rec.get("proc")
        if proc is not None:
            poll = getattr(proc, "poll", None)
            return bool(poll is not None and poll() is None)
        try:
            return _pid_alive(int(rec["pid"]))
        except Exception:
            return False

    @classmethod
    def created_run_tracked(cls, pid: int) -> bool:
        """作成 run をまだ追跡しているか（対応付け待ちの一覧に居るか）。"""
        with cls._lock:
            return int(pid) in cls._created_runs

    @classmethod
    def _forget_failed_created_run(cls, rec: dict) -> None:
        """猶予を過ぎてもセッションを作らなかった作成 run を追跡から外す（B96）。

        外した pid は `_created_failed` に「終了時刻」で控える。単に
        `_forget_created_run()` で消すと `created_run_finished_without_thread()` が
        False に戻り、B93 の pending exec_policy 破棄判定が効かなくなる
        （＝失敗した作成の readonly/standard が TTL まで残り、後続の無関係な
        スレッドへ漏れる経路が復活する）。
        """
        pid = int(rec["pid"])
        exited_at = rec.get("exited_at")
        stamp = float(exited_at) if exited_at is not None else time.time()
        now = time.time()
        with cls._lock:
            cls._created_failed[pid] = stamp
            for key, ts in list(cls._created_failed.items()):
                if now - ts > cls.CREATED_RUN_BIND_TTL:
                    cls._created_failed.pop(key, None)
        cls._forget_created_run(rec)

    @classmethod
    def created_run_finished_without_thread(cls, pid: int) -> bool:
        """作成 run が「セッションを作らずに」終了したか（pending を捨てる判定）。

        猶予（`CREATED_RUN_UNBOUND_GRACE`）を置くのは、CLI によってはセッション行を
        終了直前/直後に書くため。即座に捨てると、正当なスレッドに policy が付かなくなる。
        B96: 猶予を過ぎて追跡から外した pid も「失敗した作成」として True を返す。
        """
        pid = int(pid)
        with cls._lock:
            rec = cls._created_runs.get(pid)
            if rec is not None:
                if rec.get("thread_id") is not None:
                    return False
                stamp = rec.get("exited_at")
            else:
                stamp = cls._created_failed.get(pid)
        if stamp is None:
            return False
        return (time.time() - float(stamp)) >= cls._created_unbound_grace()

    @classmethod
    def has_unbound_created_runs(cls) -> bool:
        """スレッドIDが未確定の作成 run が残っているか（単票取得の高速経路の判定用）。

        未対応付けの run がある時は、一覧を列挙しないと対応付け（B90）が進まない。
        呼び出し側は True の時だけ従来の全列挙経路へ落とす。
        """
        with cls._lock:
            recs = list(cls._created_runs.values())
        if not recs:
            return False
        for rec in recs:
            if rec.get("thread_id") is not None:
                continue
            try:
                finished_without_thread = cls.created_run_finished_without_thread(rec["pid"])
            except Exception:
                return True
            if not finished_without_thread:
                return True
        return False

    @classmethod
    def _exited_without_thread_in_window(
        cls, rec: dict, cands: List[ThreadSummary]
    ) -> bool:
        """終了済み rec が自分の稼働窓に新規スレッドを1本も生んでいないか（B96）。

        `bind_created_runs` の 1:1 対応付けの母数から「セッションを作らなかった run」を
        外すための判定。失敗した作成 run が未対応付けのまま残ると、次の成功した作成で
        「rec 2 / 新規スレッド 1」になり束縛が起きない（`/runs` 0件・cancel 不可・
        完了通知(N1)が落ちる・実行中の /reply が二重 spawn）。猶予(30s)を待たずに
        即時のリトライでも束縛できるよう、開始-5秒〜終了+1秒の窓で候補を探す。
        生きている rec は対象外（セッション行がまだ書かれていないだけかもしれない）。
        """
        exited_at = rec.get("exited_at")
        if exited_at is None:
            return False
        lo = float(rec["started_at"]) - 5.0
        # B157: 窓の上限は「終了時刻まで」。以前は +1.0 秒の余裕を取っていたが、
        # 失敗した作成が終了した直後（1秒未満）に次の作成が成功すると、その新規スレッドの
        # updated_at が失敗 rec の窓に収まってしまい、失敗 rec が母数から外れなくなっていた。
        # すると bind_created_runs は「rec 2 / 新規スレッド 1」で束縛を見送り、
        # (1) 成功した作成 run が未追跡になる（/runs 非表示・/reply が二重 spawn・完了通知が落ちる）
        # (2) 失敗作成の pending readonly/standard がその新規スレッドへ吸い取られる（N3）
        # という複合障害が猶予(30s)の間続いていた。セッション行はプロセス終了前に書かれる
        # ので、上限を exited_at にすれば自分のスレッドだけを数えられる。
        hi = float(exited_at)
        for thread in cands:
            ts = parse_epoch(thread.updated_at)
            if lo <= ts <= hi:
                return False
        return True

    @classmethod
    def bind_created_runs(cls, threads: List[ThreadSummary]) -> None:
        """新しく現れたスレッドを作成 run に対応付ける（一覧/詳細のたびに呼ぶ）。

        誤対応を避けるため、次の両方を満たす時だけ結び付ける:
          - その run の作成直前スナップショットに無いスレッドIDである
          - 新規スレッド数と未対応付け run 数が一致する（1:1 で並べられる）
        一致しない（曖昧な）時は何もしない＝従来どおり未追跡のまま。
        """
        if not threads:
            return
        now = time.time()
        with cls._lock:
            pending = [r for r in cls._created_runs.values() if r.get("thread_id") is None]
        if not pending:
            return
        # B96: セッションを作らずに終了し猶予を過ぎた rec は母数から外して捨てる。
        # 残すと「失敗1 + 成功1 = rec 2 / 新規スレッド 1」で数が合わず、成功した run が
        # 未追跡のまま残る（/runs 0件・cancel 不可・完了通知(N1)が落ちる・
        # 実行中の /reply が二重 spawn）。従来は TTL 900s まで残っていた。
        for rec in list(pending):
            if cls.created_run_finished_without_thread(rec["pid"]):
                cls._forget_failed_created_run(rec)
                pending.remove(rec)
        if not pending:
            return
        by_agent: Dict[str, List[dict]] = {}
        for rec in pending:
            if now - rec["started_at"] > cls.CREATED_RUN_BIND_TTL:
                # B192: 生きている作成 run は TTL で追跡を捨てない。長い初回プロンプト中に
                # 一覧取得が来ないと、そのスレッドは未追跡のまま（/runs 非表示・/reply 二重
                # spawn・完了通知なし）になり、pending の exec_policy も適用されない（yolo）。
                if not cls._created_rec_alive(rec):
                    cls._forget_created_run(rec)
                    continue
            by_agent.setdefault(rec["agent"], []).append(rec)
        for agent, recs in by_agent.items():
            recs.sort(key=lambda r: r["started_at"])
            with cls._lock:
                # 古い結び付け記録は捨てる（増え続けない）
                for tid, ts in list(cls._created_claimed.items()):
                    if now - ts > 3600:
                        cls._created_claimed.pop(tid, None)
                claimed = set(cls._created_claimed)
            known = set()
            for rec in recs:
                known.update(rec["known_ids"])
            cands = [
                t for t in threads
                if t.agent == agent and t.id not in claimed and t.id not in known
            ]
            # 作成より前に作られたスレッド（スナップショット後に他経路で見えただけ）は候補にしない
            cands = [
                t for t in cands
                if parse_epoch(t.updated_at) >= recs[0]["started_at"] - 5.0
            ]
            # B181: 作成直前の一覧が取れなかった run（snapshot_missing）は「作成前に
            # 存在したID」で候補を絞れない。数合わせに任せると、直近に動いた無関係な
            # 既存スレッドを「実行中」にして /reply を 409 にしたり、そのスレッドへ
            # 実行中表示を付ける。プロンプト完全一致の1本だけに束縛し、0本/複数なら
            # 束縛しない（次の一覧で再試行）。
            # B184: snapshot_missing は先にプロンプト完全一致の1本だけで解決し、
            # 候補から外してから正常 rec を 1:1 照合で束縛する。混在時に
            # 「len(recs) != 1」でエージェント全体を見送ると、正常な rec まで
            # TTL(900s) の間 未束縛（/runs 非表示・二重 spawn・cancel不可・通知なし）
            # になっていた。解決できない時だけ従来どおり全体を保留する。
            missing_recs = [r for r in recs if r.get("snapshot_missing")]
            if missing_recs:
                if len(missing_recs) != 1:
                    continue
                miss = missing_recs[0]
                want = miss.get("prompt") or ""
                exact = [
                    t for t in cands
                    if want and cls._first_user_text(agent, t) == want
                ]
                bindable = []
                for t in exact:
                    if miss.get("explicit_workspace") and t.workspace:
                        if os.path.expanduser(miss["cwd"]) != os.path.expanduser(t.workspace):
                            continue
                    bindable.append(t)
                if len(bindable) != 1:
                    continue
                cls._bind_created_run(miss, bindable[0])
                cands = [t for t in cands if t.id != bindable[0].id]
                recs = [r for r in recs if r is not miss]
                if not recs:
                    continue
                known = set()
                for rec in recs:
                    known.update(rec["known_ids"])
                with cls._lock:
                    claimed = set(cls._created_claimed)
                cands = [t for t in cands if t.id not in known and t.id not in claimed]
            # B111: 再起動後に復元した rec はスナップショットが無く候補が多い。候補が
            # 複数ある時は、CLIへ渡した一時クエリファイルのプロンプトと初回ユーザー
            # メッセージが完全一致するスレッドだけに絞る（別スレッドを「実行中」にして
            # /reply を誤って 409 にしないため）。一致が無ければ従来の数合わせに任せる。
            if len(cands) > 1 and len(recs) == 1 and recs[0].get("recovered"):
                prompt = cls._recovered_prompt(recs[0])
                if prompt:
                    exact = [t for t in cands if cls._first_user_text(agent, t) == prompt]
                    if len(exact) == 1:
                        cands = exact
            # B96: 終了済みで自分の稼働窓に新規スレッドが1本も現れていない rec
            # （＝セッションを作らなかった run）は母数から外す。猶予(30s)を待たずに
            # 即時リトライでも数が合うようにする。生きている rec は対象外。
            effective = [
                r for r in recs if not cls._exited_without_thread_in_window(r, cands)
            ]
            if not effective:
                continue
            if len(cands) != len(effective):
                continue
            cands.sort(key=lambda t: parse_epoch(t.updated_at))
            for rec, thread in zip(effective, cands):
                if rec.get("explicit_workspace") and thread.workspace:
                    if os.path.expanduser(rec["cwd"]) != os.path.expanduser(thread.workspace):
                        continue
                cls._bind_created_run(rec, thread)

    @classmethod
    def create_session(
        cls,
        agent: str,
        prompt: str,
        workspace: Optional[str] = None,
        model: Optional[str] = None,
        context_length: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        exec_policy: Optional[str] = None,
    ) -> int:
        text = (prompt or "").strip()
        if not text:
            raise ValueError("Prompt must not be empty")

        # 初回プロンプトにも reply と同じ exec_policy 解決を適用する（未指定は yolo）
        effective_policy, policy_note, policy_flags = resolve_exec_flags(agent, exec_policy)


        model_clean = (model or "").strip()
        reasoning_clean = (reasoning_effort or "").strip().lower() if reasoning_effort is not None else ""
        if agent == "hermes":
            if reasoning_clean and reasoning_clean not in VALID_REASONING_EFFORTS:
                raise ValueError(f"Invalid reasoning_effort: {reasoning_clean}")
            if context_length is not None:
                if not isinstance(context_length, int) or isinstance(context_length, bool) or context_length < 4096 or context_length > 2097152:
                    raise ValueError(f"Invalid context_length: {context_length}")

        expanded_ws = os.path.expanduser(workspace.strip()) if (workspace and workspace.strip()) else ""
        cwd = expanded_ws if (expanded_ws and os.path.isdir(expanded_ws)) else os.path.expanduser("~")
        log_dir = os.environ.get("AGENT_INBOX_REPLY_LOG_DIR", "/tmp/agent-inbox-replies")
        os.makedirs(log_dir, exist_ok=True)
        # B194: ログ名の時刻は秒精度しか無く、同じ秒に2件作成すると別スレッドの
        # 初回プロンプトが同じログファイルへ混ざり、`/threads/{id}/run` の tail や
        # 終了 run の記録(N1)が他スレッドの出力を指していた。一意な接尾辞を付ける。
        log_path = os.path.join(
            log_dir, f"new_{agent}_{int(time.time())}_{uuid.uuid4().hex[:8]}.log"
        )

        # B90: 初回プロンプトの run を後からスレッドへ対応付けるため、作成直前の
        # スレッドID集合を控える（この後に現れたIDだけを候補にする）。
        created_known_ids: Optional[set] = None
        # B92: 作成時に指定された exec_policy を「新しく現れたスレッド」へ確実に紐付けるため、
        # 直近1時間に動きのあった既存スレッドIDも控える（pending 側の誤対応防止）。
        created_recent_ids: Optional[set] = None
        snapshot = cls._agent_threads(agent)
        if snapshot is not None:
            created_known_ids = {t.id for t in snapshot}
            cutoff = time.time() - cls.CREATED_SNAPSHOT_RECENT_SEC
            created_recent_ids = {
                t.id for t in snapshot
                if parse_epoch(t.updated_at) >= cutoff
            }

        temp_query_file: Optional[str] = None
        stdin_source = subprocess.DEVNULL
        extra_fp = None
        log_fp = None

        def _cleanup_pre_spawn() -> None:
            # B190: dispatch と同じく、Popen 前の失敗で一時クエリファイル/FD を残さない。
            if log_fp is not None:
                try:
                    log_fp.close()
                except Exception:
                    pass
            if extra_fp is not None:
                try:
                    extra_fp.close()
                except Exception:
                    pass
            if temp_query_file and os.path.exists(temp_query_file):
                try:
                    os.unlink(temp_query_file)
                except OSError:
                    pass

        try:
            if agent == "hermes":
                bin_path = cls._resolve_bin("HERMES_BIN", "hermes", "~/.local/bin/hermes")
                if not bin_path:
                    raise FileNotFoundError("hermes binary not found")
                if context_length is not None:
                    apply_hermes_context_length(bin_path, model_clean, context_length)
                fd, temp_query_file = tempfile.mkstemp(prefix="agent_inbox_new_", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(text)
                cmd = [
                    bin_path,
                    "chat",
                    "--query-file",
                    temp_query_file,
                    "--oneshot",
                ]
                if model_clean:
                    if model_clean.startswith("gemini/") or model_clean.startswith("google/"):
                        actual_model = model_clean.split("/", 1)[1]
                        cmd.extend(["--provider", "gemini", "-m", actual_model])
                    elif model_clean.startswith("openrouter/"):
                        actual_model = model_clean.split("/", 1)[1]
                        cmd.extend(["--provider", "openrouter", "-m", actual_model])
                    elif model_clean.startswith("opencode-go/"):
                        actual_model = model_clean.split("/", 1)[1]
                        cmd.extend(["--provider", "opencode-go", "-m", actual_model])
                    elif model_clean.startswith("vllm/") or model_clean.startswith("vllm-solo/"):
                        actual_model = _resolve_vllm_served_model(model_clean)
                        cmd.extend(["--provider", "custom", "-m", actual_model])
                    else:
                        cmd.extend(["-m", model_clean])
                if reasoning_clean:
                    cmd.extend(["--reasoning", reasoning_clean])
            elif agent == "opencode":
                bin_path = cls._resolve_bin("OPENCODE_BIN", "opencode", "~/.local/bin/opencode")
                if not bin_path:
                    raise FileNotFoundError("opencode binary not found")
                fd, temp_query_file = tempfile.mkstemp(prefix="agent_inbox_new_", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write(text)
                extra_fp = open(temp_query_file, "rb")
                stdin_source = extra_fp
                cmd = [bin_path, "run"]
                if model_clean:
                    cmd.extend(["-m", model_clean])
            elif agent == "agy":
                bin_path = cls._resolve_bin("AGY_BIN", "agy", "~/.local/bin/agy")
                if not bin_path:
                    raise FileNotFoundError("agy binary not found")
                cmd = [
                    bin_path,
                ]
                if model_clean:
                    cmd.extend(["--model", model_clean])
                cmd.extend(policy_flags)
                cmd.append(f"--print={text}")
            else:
                raise NotImplementedError(f"New session is not supported for agent: {agent}")

            # hermes/opencode はここで policy フラグを足す（agy は --print の前に追加済み）
            if agent != "agy":
                cmd.extend(policy_flags)
            # B210: opencode は非 yolo の時だけ permission で bash/edit を deny する
            popen_env = (
                opencode_policy_env(effective_policy) if agent == "opencode" else None
            )

            log_fp = open(log_path, "a", encoding="utf-8")
            log_fp.write(
                f"\n--- [{datetime.now(timezone.utc).isoformat()}] create_session {agent} "
                f"cwd={cwd} policy={effective_policy}"
                f"{' note=' + policy_note if policy_note else ''} ---\n"
            )
            log_fp.flush()

            started_at = time.time()
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdin=stdin_source,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=popen_env,
            )
        except Exception:
            _cleanup_pre_spawn()
            raise

        # B90: 初回プロンプトも run として追跡する（スレッドIDは次の一覧で対応付ける）。
        # B181: 作成直前の一覧取得が一時失敗すると `created_known_ids` が None になり、
        # 従来はここで追跡自体を諦めていた（fail-open）。一覧が取れなくても run は
        # 走っているので、`snapshot_missing` として追跡し、束縛は ID 差分ではなく
        # プロンプト完全一致の1本だけで行う（bind_created_runs 側）。
        created_rec: Optional[dict] = None
        created_rec = {
            "pid": proc.pid,
            "proc": proc,
            "agent": agent,
            "cwd": cwd,
            "workspace": expanded_ws,
            "explicit_workspace": bool(expanded_ws),
            "started_at": started_at,
            "log_path": log_path,
            "known_ids": created_known_ids if created_known_ids is not None else set(),
            "snapshot_missing": created_known_ids is None,
            "prompt": text,
            "known_recent_ids": created_recent_ids,
            "thread_id": None,
            "exited_at": None,
            "exit_code": None,
            # 再起動後の cancel が同一 run を判定するための一意な手がかり
            # （argv に残る一時クエリファイルのパス）
            "query_file": temp_query_file,
        }
        with cls._lock:
            cls._created_runs[proc.pid] = created_rec
            # B96: pid 再利用時に「過去の失敗」判定を引き継がない
            cls._created_failed.pop(int(proc.pid), None)
        # B111: 追跡がメモリだけだと bridge 再起動で初回プロンプトの run が
        # 丸ごと忘れられる（実行中なのに /run は idle、/reply が同じセッションへ
        # 二重 spawn）。対応付け前は仮ID（created:<pid>）で永続化しておく。
        if cls._store is not None:
            try:
                cls._store.set_active_run(
                    f"{cls.CREATED_ROW_PREFIX}{proc.pid}",
                    proc.pid,
                    started_at,
                    agent=agent,
                    log_path=log_path,
                    cwd=cwd,
                    start_ticks=_proc_start_ticks(proc.pid),
                    query_file=temp_query_file,
                )
            except Exception:
                pass

        def _reap():
            try:
                proc.wait()
            finally:
                log_fp.close()
                if extra_fp is not None:
                    try:
                        extra_fp.close()
                    except Exception:
                        pass
                if temp_query_file and os.path.exists(temp_query_file):
                    try:
                        os.unlink(temp_query_file)
                    except OSError:
                        pass
                if created_rec is not None:
                    created_rec["exited_at"] = time.time()
                    created_rec["exit_code"] = cls._proc_exit_code(proc)
                    if created_rec.get("thread_id") is None:
                        # 一覧がまだ来ていなくても、終了時点で1回だけ対応付けを試す
                        latest = cls._agent_threads(agent)
                        if latest:
                            try:
                                cls.bind_created_runs(latest)
                            except Exception:
                                pass
                    if created_rec.get("thread_id") is not None:
                        try:
                            cls._finalize_created_run(created_rec)
                        except Exception:
                            pass

        # B160: 初回プロンプトに実際に適用したポリシーを 202 レスポンス用に残す。
        # agy/opencode の standard は readonly へ降格するので、要求値と実効値を
        # 両方返さないと「標準のつもりが全権限で走った/OFFで走った」が判別できない。
        with cls._lock:
            cls._create_policy_info[proc.pid] = {
                "requested_exec_policy": normalize_exec_policy(exec_policy),
                "exec_policy": effective_policy,
                "policy_note": policy_note or None,
                "_ts": time.time(),
            }

        threading.Thread(target=_reap, daemon=True).start()
        return proc.pid


class QueueItem:
    """実行中キューに積まれた1件の指示。"""

    __slots__ = ("id", "thread_id", "message", "created_at", "thread")

    def __init__(
        self,
        thread: ThreadSummary,
        message: str,
        item_id: Optional[str] = None,
        created_at: Optional[float] = None,
    ):
        self.id = item_id or uuid.uuid4().hex
        self.thread_id = thread.id
        self.message = message
        self.created_at = created_at if created_at is not None else time.time()
        # enqueue 時点のスレッド情報（workspace / exec_policy / external_id）を保持する
        self.thread = thread

    def to_dict(self, position: int) -> dict:
        return {
            "id": self.id,
            "thread_id": self.thread_id,
            "message": self.message,
            "created_at": datetime.fromtimestamp(self.created_at, timezone.utc).isoformat(),
            "position": position,
        }


class ThreadAlreadyRunningError(Exception):
    """同じスレッドで既に run が走っている時に、二重 dispatch を拒否するための例外。

    1セッションに対して2プロセス走らせるとセッションDB/出力が壊れ、
    先に走っていた run が _active_procs から外れて cancel できなくなる。
    呼び出し側は 409 を返し、キュー投入(/queue)へ誘導する。
    """


class RunQueue:
    """スレッドごとの実行中キュー（sqlite 永続・bridge 再起動を跨いで残る）。

    - 実行中のスレッドに積まれた指示は run 終了時に1件ずつ自動 dispatch される
      （ReplyDispatcher の reaper から pump を呼ぶ）。
    - スレッド単位のロックで「同じスレッドを同時に2本 spawn する」事故を防ぐ。
    - persist 先の StateStore は attach() で注入する（テストでは未 attach ならメモリのみ）。
    """

    _lock = threading.Lock()
    _items: Dict[str, List[QueueItem]] = {}
    _thread_locks: Dict[str, threading.Lock] = {}
    # B120: rewind（cancel→実終了待ち→セッションDB切り詰め）の間、そのスレッドの
    # 新規 dispatch を保留する。ガードが無いと、待ちの窓に積まれた項目を reaper が
    # 自動 dispatch し、切り詰めがその run と競合する（＝ユーザーの指示のターンが消える）。
    _held: Dict[str, float] = {}
    _store = None

    @classmethod
    def hold_dispatch(cls, thread_id: str) -> None:
        """このスレッドの新規 dispatch を保留する（rewind 専用・プロセス内のみ）。"""
        with cls._lock:
            cls._held[thread_id] = time.time()

    @classmethod
    def hold_if_idle(cls, thread_id: str) -> bool:
        """キューが空であることを dispatch と同じスレッドロック内で確認し、空なら保留する。

        B154: rewind は従来 `count()` をロック外で見てから `hold_dispatch()` を呼んでいた。
        pump / dispatch_now は項目を pop（または実行中判定）してから Popen を登録するまで
        スレッドロックを保持するため、その窓に入った rewind は「キュー空・実行中 proc なし」
        と誤認し、hold も cancel も効かないまま切り詰めて 200 を返し、直後に始まった run が
        切り詰め後のセッションへ書き込んでいた（B79/B120 と同じ競合）。
        同じロックを取ることで in-flight の dispatch が proc を登録し終わるまで待ち、
        その run を cancel 対象にできる。キューが残っていれば保留は立てず False。

        B156: 既に hold 中のスレッド（＝先に rewind が走っている）では False を返す。
        ここを見ないと同時に入った2本目の rewind も hold を成立させ、cancel が2重に
        実行される（2本目は同じ run への2回目と判定され即 SIGKILL＝CLI の graceful
        shutdown を飛ばす）。さらに先に終わった方の finally が hold を解除して
        後続の rewind 処理中にキューを流し、切り詰めと競合する（B120/B154 の再発）。
        """
        lock = cls._thread_lock(thread_id)
        with lock:
            if cls.is_held(thread_id):
                return False
            if cls.count(thread_id) > 0:
                return False
            cls.hold_dispatch(thread_id)
            return True

    @classmethod
    def release_dispatch(cls, thread_id: str) -> None:
        with cls._lock:
            cls._held.pop(thread_id, None)

    @classmethod
    def is_held(cls, thread_id: str) -> bool:
        with cls._lock:
            return thread_id in cls._held

    @classmethod
    def attach(cls, store) -> int:
        """永続ストアを接続し、保存済みのキューをメモリへ復元する（再起動時）。"""
        loaded = 0
        with cls._lock:
            cls._store = store
            cls._items.clear()
            # B195: 前回の dispatch で永続行の削除に失敗した残骸（dispatched=1）を掃除する。
            # ただし掃除自体が失敗しても、list_run_queue_items() が既定で dispatched=0 を
            # 返すので、その項目を再実行することはない。
            try:
                store.purge_dispatched_run_queue_items()
            except Exception as exc:
                print(f"[run_queue] failed to purge dispatched rows: {exc}", flush=True)
            for row in store.list_run_queue_items():
                try:
                    if isinstance(row["created_at"], bool):
                        raise ValueError("created_at is bool")
                    float(row["created_at"])
                    thread = ThreadSummary.model_validate(json.loads(row["thread_json"]))
                except Exception:
                    # B199: 壊れた行は捨てる（復元不能な項目で起動を止めない）。
                    # 削除自体が失敗しても残りの行は復元する（従来は DB ロック等で
                    # ここが例外になり attach 全体が中断して全キューを失っていた）。
                    try:
                        store.delete_run_queue_item(row["id"])
                    except Exception as exc:
                        print(
                            f"[run_queue] failed to delete corrupt item {row['id']}: {exc}",
                            flush=True,
                        )
                    continue
                item = QueueItem(
                    thread=thread,
                    message=row["message"],
                    item_id=row["id"],
                    created_at=row["created_at"],
                )
                cls._items.setdefault(thread.id, []).append(item)
                loaded += 1
        return loaded

    @classmethod
    def recover_stale(cls) -> List[dict]:
        """bridge 再起動後、実行中 run が消えたスレッドのキュー先頭を再 dispatch する。

        再起動で ReplyDispatcher のメモリ状態も消えるため、キューに残っていて
        is_running が False のスレッドは stale とみなして先頭1件を起こす。
        """
        with cls._lock:
            tips = [(tid, entries[0].thread) for tid, entries in cls._items.items() if entries]
        started: List[dict] = []
        for thread_id, thread in tips:
            adopted_pid = ReplyDispatcher.adopted_pid(thread_id)
            if adopted_pid:
                # 再起動を跨いで生きている run: 二重 dispatch せず、終了後にキューを続行する
                ReplyDispatcher.watch_adopted_run(
                    thread_id, adopted_pid, on_exit=lambda t=thread: RunQueue.pump(t)
                )
                started.append({"thread_id": thread_id, "pid": None, "adopted": adopted_pid})
                continue
            if ReplyDispatcher.is_running(thread_id):
                continue
            try:
                pid = cls.pump(thread)
            except Exception as exc:  # 起動失敗項目は pump 側で捨てている
                started.append({"thread_id": thread_id, "pid": None, "error": str(exc)})
                continue
            if pid:
                started.append({"thread_id": thread_id, "pid": pid})
        return started

    @classmethod
    def _thread_lock(cls, thread_id: str) -> threading.Lock:
        with cls._lock:
            lock = cls._thread_locks.get(thread_id)
            if lock is None:
                lock = threading.Lock()
                cls._thread_locks[thread_id] = lock
            return lock

    @classmethod
    def _current_thread(cls, thread: ThreadSummary) -> ThreadSummary:
        """dispatch 直前に永続ストアの最新 exec_policy を反映する。

        キュー項目は enqueue 時点の ThreadSummary を保持するが、積んだ後に
        ポリシーを厳しく変更した場合は古い（緩い）ポリシーで走らせてはいけない。
        実行中 run 終了後の自動 dispatch も bridge 再起動後の recovery も
        ここを通るので、dispatch 時点の値を正とする。
        B198: 読み取れないときは fail-closed で readonly に倒す。従来は enqueue 時点の
        スナップショット（多くは緩い yolo）へフォールバックしており、DB ロック等の
        一時的な読み取り失敗で「readonly に変更済みなのに --yolo で dispatch」する
        fail-open になっていた（実測: sqlite OperationalError で policy=yolo）。
        """
        store = cls._store
        if store is None:
            return thread
        try:
            state = store.get_thread_state(thread.id)
        except Exception as exc:
            print(
                f"[run_queue] policy lookup failed on {thread.id}; fail-closed to readonly: {exc}",
                flush=True,
            )
            return cls._with_policy(thread, "readonly")
        if not state:
            return thread
        raw = state.get("exec_policy")
        value = str(raw).strip().lower() if raw is not None else ""
        # B204: 永続側の解釈不能な値（および空）は最小権限へ倒す
        # （normalize_exec_policy も B204 で同じ fail-closed に揃えた）。
        current = value if value in VALID_EXEC_POLICIES else "readonly"
        return cls._with_policy(thread, current)

    @classmethod
    def _with_policy(cls, thread: ThreadSummary, policy: str) -> ThreadSummary:
        if policy == thread.exec_policy:
            return thread
        return thread.model_copy(update={"exec_policy": policy})

    @classmethod
    def items(cls, thread_id: str) -> List[dict]:
        with cls._lock:
            entries = list(cls._items.get(thread_id) or [])
        return [e.to_dict(position=i + 1) for i, e in enumerate(entries)]

    @classmethod
    def count(cls, thread_id: str) -> int:
        with cls._lock:
            return len(cls._items.get(thread_id) or [])

    @classmethod
    def enqueue(cls, thread: ThreadSummary, message: str) -> QueueItem:
        text = (message or "").strip()
        if not text:
            raise ValueError("Queue message must not be empty")
        # B170: 項目の作成（created_at）・永続化・メモリ追加を1つのロックで直列化する。
        # ロック外で3つを行うと、先に作られた項目の DB 書き込みが遅れている間に
        # 後続がメモリへ並び、永続側（ORDER BY created_at ASC）と逆順になって
        # bridge 再起動で待機中の指示の実行順が入れ替わる（実測: memory
        # ['second','first'] / db ['first','second'] / 再起動後 ['first','second']）。
        # 先に永続化してからメモリに積む契約（DB 失敗時にメモリだけ残さない）は維持する。
        with cls._lock:
            item = QueueItem(thread=thread, message=text)
            if cls._store is not None:
                cls._store.add_run_queue_item(
                    item_id=item.id,
                    thread_id=thread.id,
                    message=item.message,
                    created_at=item.created_at,
                    thread_json=json.dumps(thread.model_dump(mode="json"), ensure_ascii=False),
                )
            cls._items.setdefault(thread.id, []).append(item)
        return item

    @classmethod
    def remove(cls, thread_id: str, item_id: str) -> bool:
        with cls._lock:
            entries = cls._items.get(thread_id)
            if not entries:
                return False
            for idx, entry in enumerate(entries):
                if entry.id == item_id:
                    # B163: 永続行の削除を先に確定してからメモリから外す。
                    # 逆順だと DB 削除が失敗（読み取り専用・ロック競合等）した時に
                    # メモリだけ消えて 500 を返し、再起動で取り消したはずの指示が
                    # キューに復活して実行される（実測: readonly DB で remove →
                    # memory 1件 / DB 2行 → 再起動後 2件）。
                    if cls._store is not None:
                        cls._store.delete_run_queue_item(item_id)
                    entries.pop(idx)
                    if not entries:
                        cls._items.pop(thread_id, None)
                    return True
        return False

    @classmethod
    def _drop(cls, thread_id: str, item_id: str) -> None:
        """dispatch 済み（または起動失敗）の項目を先頭から取り除く。"""
        with cls._lock:
            entries = cls._items.get(thread_id)
            if entries:
                for idx, entry in enumerate(entries):
                    if entry.id == item_id:
                        entries.pop(idx)
                        break
                if not entries:
                    cls._items.pop(thread_id, None)
        if cls._store is not None:
            try:
                cls._store.delete_run_queue_item(item_id)
            except Exception as exc:
                # B163: 項目はもうメモリから外れている。ここで例外を漏らすと
                # キュー処理が途中で止まり、DB にだけ行が残る。
                print(
                    f"[run_queue] failed to delete persisted item {item_id} on {thread_id}: {exc}",
                    flush=True,
                )

    @classmethod
    def pump(cls, thread: ThreadSummary) -> Optional[int]:
        """実行中でなければキューの先頭から1件 dispatch して pid を返す。

        スレッドロックの中で「実行中判定 → dispatch」を行うので、
        reply 経由の dispatch と競合しても二重起動しない。

        B73: 先頭項目の起動に失敗しても、その後ろの項目を試す。従来は失敗項目を
        捨てて例外を投げていたため、そのスレッドに走っている run が無い状態では
        誰も pump を呼び直さず、後続の項目が永久にキューに残っていた
        （ユーザーの指示が「静かに消えたまま」止まる）。1項目につき試行は1回だけ
        という従来方針は変えない（同じ失敗項目を reaper のたびに再試行しない）。
        """
        lock = cls._thread_lock(thread.id)
        with lock:
            # B120: rewind 中は次を dispatch しない（項目はキューに残し、rewind 側が
            # 終わったあとに pump する）。走らせると rewind がそのターンごと切り詰める。
            if cls.is_held(thread.id):
                return None
            if ReplyDispatcher.is_running(thread.id):
                # B72: 再起動で引き継いだ(adopted) run が走っている場合、boot 時にキューが
                # 空だったスレッドには watcher が居ない。そのまま return すると run が
                # 終わっても誰も pump せず、積んだ指示が永久にキューに残る。
                # ここで watcher の存在を保証する（重複登録は watch_adopted_run 側で防ぐ）。
                adopted = ReplyDispatcher.adopted_pid(thread.id)
                if adopted is not None:
                    ReplyDispatcher.watch_adopted_run(
                        thread.id, adopted, on_exit=lambda: RunQueue.pump(thread)
                    )
                return None
            last_error: Optional[Exception] = None
            while True:
                # B76: 先頭項目は dispatch の前に原子的に「確保」する。従来は _lock 内で
                # 先頭を読むだけだったため、dispatch 中（数百 ms）に DELETE /queue が
                # 入ると remove() が True を返しながら dispatch が続行し、
                # 「取り消したはずの指示が走る」競合があった。pop と永続削除を
                # 先に行えば、remove() は False（not_found）を返すだけで済む。
                with cls._lock:
                    entries = cls._items.get(thread.id) or []
                    if not entries:
                        # 全部試し終えた: 失敗が1件でもあれば呼び出し側へ伝える
                        if last_error is not None:
                            raise last_error
                        return None
                    item = entries.pop(0)
                    if not entries:
                        cls._items.pop(thread.id, None)
                if cls._store is not None:
                    # B195: dispatch の前に「実行済み」の目印を永続化する。行削除が失敗しても
                    # 再起動時の attach が dispatched=1 の行を無視するので、同じ指示を
                    # 二重実行しない（実測: 削除失敗→dispatch→再起動で先頭が復活し再実行）。
                    # 目印すら書けない時は実行せずキュー先頭へ戻す（fail closed）。
                    # 記憶だけ進めて DB に残すと、再起動で二重実行になるか、指示が消える。
                    try:
                        cls._store.mark_run_queue_item_dispatched(item.id)
                    except Exception as exc:
                        with cls._lock:
                            cls._items.setdefault(thread.id, []).insert(0, item)
                        print(
                            f"[run_queue] failed to claim persisted item {item.id} on {thread.id}: {exc}",
                            flush=True,
                        )
                        raise
                    try:
                        cls._store.delete_run_queue_item(item.id)
                    except Exception as exc:
                        # B163: 先頭は既にメモリから確保済み。ここで例外を投げると
                        # dispatch が走らず（指示が実行されない）、reaper 側は例外を
                        # 握るので後続項目も誰も pump せず止まり、DB には行だけ残る
                        # （実測: readonly DB で pump → OperationalError・dispatch 0 回・
                        # memory から1件消失）。永続削除の失敗で処理を止めない。
                        print(
                            f"[run_queue] failed to delete persisted item {item.id} on {thread.id}: {exc}",
                            flush=True,
                        )
                try:
                    return ReplyDispatcher.dispatch(cls._current_thread(item.thread), item.message)
                except Exception as exc:
                    # 起動できない項目は既にキューから外れている。後続は止めない（B73）。
                    last_error = exc
                    print(
                        f"[run_queue] dropped item {item.id} on {thread.id}: {exc}",
                        flush=True,
                    )
                    continue

    @classmethod
    def dispatch_now(cls, thread: ThreadSummary, message: str) -> int:
        """reply 用の即時 dispatch。pump と同じスレッドロックで直列化する。

        実行中 run があるスレッドへの /reply は二重起動になるので拒否する
        （呼び出し側でキュー投入へ誘導する）。
        """
        lock = cls._thread_lock(thread.id)
        with lock:
            if cls.is_held(thread.id):
                # rewind 中に spawn させない（終わったセッションへ新しい run が載ると
                # 切り詰めと競合する）。呼び出し側は 409 → アプリはキュー投入へ回す。
                raise ThreadAlreadyRunningError(
                    "Thread is being rewound; retry after rewind finishes"
                )
            if ReplyDispatcher.is_running(thread.id):
                raise ThreadAlreadyRunningError(
                    "Thread is already running; enqueue with POST /api/v1/threads/{id}/queue"
                )
            if cls.count(thread.id) > 0:
                # 実行中 run は無いが、先に積まれた未実行の指示が残っている時
                # （先行 run のプロセス終了〜reaper の pump までの窓、再起動直後など）。
                # ここで is_running だけを見て即時 dispatch すると、キューに積まれた指示を
                # 追い越して新しい返信が先に走り、FIFO(N2) が破れる。
                # 呼び出し側（アプリ）は 409 で /queue に積み直す契約なので、実行中と同じ
                # 扱いで拒否し、キュー順のまま流す。
                raise ThreadAlreadyRunningError(
                    "Thread has queued instructions; enqueue with POST /api/v1/threads/{id}/queue"
                )
            return ReplyDispatcher.dispatch(cls._current_thread(thread), message)

    @classmethod
    def reset(cls) -> None:
        """テスト用: 全キューとロックを破棄し、永続ストアとの接続も切る。"""
        with cls._lock:
            cls._items.clear()
            cls._thread_locks.clear()
            cls._held.clear()
            cls._store = None


def _parse_model_registry() -> Dict[str, List[str]]:
    path = os.environ.get(
        "MODEL_REGISTRY_FILE",
        os.path.expanduser("~/workspace/system-ops/model_registry.sh")
    )
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception:
        return {}

    result: Dict[str, List[str]] = {}
    gemini = re.findall(r'GEMINI_MODELS=\((.*?)\)', text, re.DOTALL)
    if gemini:
        result["gemini"] = [x.strip("\"' \t\r\n") for x in gemini[0].split() if x.strip("\"' \t\r\n")]

    openrouter = re.findall(r'OPENROUTER_MODELS=\((.*?)\)', text, re.DOTALL)
    if openrouter:
        result["openrouter"] = [x.strip("\"' \t\r\n") for x in openrouter[0].split() if x.strip("\"' \t\r\n")]

    opencode_go = re.findall(r'OPENCODE_GO_MODELS=\((.*?)\)', text, re.DOTALL)
    if opencode_go:
        result["opencode_go"] = [x.strip("\"' \t\r\n") for x in opencode_go[0].split() if x.strip("\"' \t\r\n")]

    result["vllm_cluster"] = re.findall(r'VLLM_CLUSTER_MODELS\[\"(.*?)\"\]', text)
    result["vllm_solo"] = re.findall(r'VLLM_SOLO_MODELS\[\"(.*?)\"\]', text)
    return result


def _parse_vllm_registry_meta() -> Tuple[Dict[str, str], Dict[str, str]]:
    """model_registry.sh から vLLM レシピ名マップと API Base マップを読み取る。"""
    path = os.environ.get(
        "MODEL_REGISTRY_FILE",
        os.path.expanduser("~/workspace/system-ops/model_registry.sh")
    )
    if not os.path.isfile(path):
        return {}, {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception:
        return {}, {}

    recipes: Dict[str, str] = {}
    for key, val in re.findall(r'VLLM_(?:CLUSTER|CLUSTER3|SOLO)_MODELS\[\"(.*?)\"\]=\"(.*?)\"', text):
        recipes[key] = val

    api_bases: Dict[str, str] = {}
    for key, val in re.findall(r'VLLM_API_BASE\[\"(.*?)\"\]=\"(.*?)\"', text):
        api_bases[key] = val

    return recipes, api_bases


def _resolve_vllm_served_model(model_key: str) -> str:
    """vllm/* または vllm-solo/* のレジストリキーをレシピ YAML の model: 値へ解決する。"""
    recipes, _ = _parse_vllm_registry_meta()
    recipe_name = recipes.get(model_key)
    if not recipe_name:
        return model_key
    recipe_dir = os.environ.get(
        "VLLM_RECIPE_DIR",
        os.path.expanduser("~/workspace/spark-vllm-docker/recipes")
    )
    recipe_path = os.path.join(recipe_dir, f"{recipe_name}.yaml")
    if not os.path.isfile(recipe_path):
        return model_key
    try:
        with open(recipe_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r'^model:\s*(.+?)\s*$', line)
                if m:
                    val = m.group(1).strip().strip("\"'")
                    if val:
                        return val
    except Exception:
        pass
    return model_key


class ModelCatalog:
    _cache: Dict[str, Tuple[float, List[ModelOption]]] = {}
    _ttl_seconds = 300.0
    _refreshing: set = set()
    _lock = threading.Lock()

    @classmethod
    def _fetch_and_store(cls, agent: str) -> List[ModelOption]:
        if agent == "agy":
            models = cls._load_agy_models()
        elif agent == "hermes":
            models = cls._load_hermes_models()
        elif agent == "opencode":
            models = cls._load_opencode_models()
        else:
            models = []
        if models:
            with cls._lock:
                cls._cache[agent] = (time.time(), models)
        return models

    @classmethod
    def _trigger_background_refresh(cls, agent: str) -> None:
        with cls._lock:
            if agent in cls._refreshing:
                return
            cls._refreshing.add(agent)

        def _worker() -> None:
            try:
                cls._fetch_and_store(agent)
            finally:
                with cls._lock:
                    cls._refreshing.discard(agent)

        threading.Thread(target=_worker, daemon=True, name=f"model-refresh-{agent}").start()

    @classmethod
    def prewarm(cls) -> None:
        for agent in get_enabled_agents():
            cls._trigger_background_refresh(agent)

    @classmethod
    def get_models(cls, agent: str, force_refresh: bool = False) -> List[ModelOption]:
        now = time.time()
        if not force_refresh:
            with cls._lock:
                cached = cls._cache.get(agent)
            if cached:
                if (now - cached[0]) >= cls._ttl_seconds:
                    cls._trigger_background_refresh(agent)
                return cached[1]

        return cls._fetch_and_store(agent)

    @classmethod
    def _load_agy_models(cls) -> List[ModelOption]:
        bin_path = ReplyDispatcher._resolve_bin("AGY_BIN", "agy", "~/.local/bin/agy")
        if not bin_path:
            return []
        try:
            res = subprocess.run(
                [bin_path, "models"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            output = res.stdout or ""
        except Exception:
            return []

        models: List[ModelOption] = []
        seen = set()
        for raw_line in output.splitlines():
            line = raw_line.split(chr(13))[-1].strip()
            if not line or line.startswith("Fetching"):
                continue
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0][0].isalnum():
                mid = parts[0].strip()
                label = parts[1].strip()
                if mid not in seen:
                    seen.add(mid)
                    models.append(ModelOption(id=mid, label=label))
        return models

    @classmethod
    def _load_hermes_models(cls) -> List[ModelOption]:
        models: List[ModelOption] = []
        seen = set()
        settings = read_hermes_settings()

        # 1. model_registry.sh から登録済みモデル (API & ローカル) をロード
        registry = _parse_model_registry()
        recipes_map, api_bases_map = _parse_vllm_registry_meta()
        registered_served_ids = set()
        for mkey in list(registry.get("vllm_cluster", [])) + list(registry.get("vllm_solo", [])):
            if mkey in recipes_map:
                resolved = _resolve_vllm_served_model(mkey)
                if resolved and resolved != mkey:
                    registered_served_ids.add(resolved)
        registered_api_bases = {u.rstrip("/") for u in api_bases_map.values() if u}
        for mid in registry.get("gemini", []):
            if mid and mid not in seen:
                seen.add(mid)
                models.append(build_hermes_model_option(mid, f"{mid.split('/')[-1]} (Google AI Studio)", settings))

        for mid in registry.get("openrouter", []):
            if mid and mid not in seen:
                seen.add(mid)
                sub_name = mid.replace("openrouter/", "")
                models.append(build_hermes_model_option(mid, f"{sub_name} (OpenRouter)", settings))

        for mid in registry.get("opencode_go", []):
            if mid and mid not in seen:
                seen.add(mid)
                sub_name = mid.replace("opencode-go/", "")
                models.append(build_hermes_model_option(mid, f"{sub_name} (OpenCode Go)", settings))

        for mid in registry.get("vllm_cluster", []):
            if mid and mid not in seen:
                seen.add(mid)
                models.append(build_hermes_model_option(mid, f"{mid.split('/')[-1]} (vLLM Cluster)", settings))

        for mid in registry.get("vllm_solo", []):
            if mid and mid not in seen:
                seen.add(mid)
                models.append(build_hermes_model_option(mid, f"{mid.split('/')[-1]} (vLLM Solo)", settings))

        base_urls: List[str] = settings.get("base_urls", [])  # type: ignore[assignment]
        default_model = str(settings.get("default_model") or "")

        for base_url in base_urls:
            normalized_base = base_url.rstrip("/")
            if normalized_base.endswith("/v1"):
                normalized_base = normalized_base[:-3]
            if normalized_base in registered_api_bases:
                continue
            try:
                req = urllib.request.Request(f"{base_url}/models", method="GET")
                with urllib.request.urlopen(req, timeout=2) as resp:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    for item in payload.get("data", []):
                        mid = str(item.get("id", "")).strip()
                        if mid and mid not in seen and mid not in registered_served_ids:
                            seen.add(mid)
                            models.append(build_hermes_model_option(mid, mid.split("/")[-1], settings))
            except Exception:
                continue

        if default_model and default_model not in seen and default_model not in registered_served_ids:
            seen.add(default_model)
            models.append(build_hermes_model_option(default_model, default_model.split("/")[-1], settings))

        return models

    @classmethod
    def _load_opencode_models(cls) -> List[ModelOption]:
        """`opencode models` の一覧（provider/model 形式）をそのまま選択肢にする。"""
        bin_path = ReplyDispatcher._resolve_bin("OPENCODE_BIN", "opencode", "~/.local/bin/opencode")
        if not bin_path:
            return []
        try:
            res = subprocess.run(
                [bin_path, "models"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception:
            return []
        models: List[ModelOption] = []
        seen = set()
        for raw_line in (res.stdout or "").splitlines():
            mid = raw_line.strip()
            if not mid or "/" not in mid or " " in mid:
                continue
            if mid in seen:
                continue
            seen.add(mid)
            provider, _, sub = mid.partition("/")
            models.append(ModelOption(id=mid, label=f"{sub} ({provider})"))
        return models


class WorkspaceCatalog:
    @classmethod
    def format_label(cls, path: str, home_dir: Optional[str] = None) -> str:
        home_real = os.path.realpath(home_dir or os.path.expanduser("~"))
        target_real = os.path.realpath(path)
        if target_real == home_real:
            return "~ (Home)"
        prefix = home_real.rstrip(os.sep) + os.sep
        if target_real.startswith(prefix):
            rel = os.path.relpath(target_real, home_real)
            return f"~/{rel}"
        return target_real

    @classmethod
    def list_workspaces(cls) -> List[WorkspaceOption]:
        home_dir = os.path.realpath(os.path.expanduser("~"))
        options: List[WorkspaceOption] = [
            WorkspaceOption(path=home_dir, label="~ (Home)")
        ]
        seen = {home_dir}
        ws_root_env = os.environ.get("AGENT_INBOX_WORKSPACE_ROOT", "").strip()
        ws_root = os.path.realpath(os.path.expanduser(ws_root_env)) if ws_root_env else ""
        if ws_root and os.path.isdir(ws_root):
            try:
                entries = sorted(os.listdir(ws_root), key=str.lower)
            except OSError:
                entries = []
            for name in entries:
                if name.startswith("."):
                    continue
                full = os.path.join(ws_root, name)
                if not os.path.isdir(full):
                    continue
                real = os.path.realpath(full)
                if real in seen:
                    continue
                seen.add(real)
                options.append(WorkspaceOption(path=real, label=cls.format_label(real, home_dir)))
        return options

    @classmethod
    def browse(cls, path: Optional[str] = None) -> WorkspaceBrowseResponse:
        home_dir = os.path.realpath(os.path.expanduser("~"))
        raw = (path or "").strip()
        if not raw:
            target = home_dir
        else:
            expanded = os.path.expanduser(raw)
            if not os.path.isabs(expanded):
                raise ValueError(f"Path must be absolute: {raw}")
            target = os.path.realpath(expanded)
        if not os.path.isdir(target):
            raise ValueError(f"Directory not found: {raw or target}")
        try:
            names = sorted(os.listdir(target), key=str.lower)
        except PermissionError as exc:
            raise PermissionError(f"Permission denied: {target}") from exc
        except OSError as exc:
            raise ValueError(f"Cannot read directory: {target}") from exc
        directories: List[WorkspaceBrowseEntry] = []
        for name in names:
            if name.startswith("."):
                continue
            full = os.path.join(target, name)
            try:
                if not os.path.isdir(full):
                    continue
            except OSError:
                continue
            directories.append(WorkspaceBrowseEntry(name=name, path=os.path.realpath(full)))
        parent = os.path.dirname(target)
        parent_path = parent if parent != target else None
        return WorkspaceBrowseResponse(
            current_path=target,
            current_label=cls.format_label(target, home_dir),
            parent_path=parent_path,
            home_path=home_dir,
            directories=directories,
        )
