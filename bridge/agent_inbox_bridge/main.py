from collections import OrderedDict
from contextlib import asynccontextmanager
import gzip
import hashlib
import json
import os
import re
import socket
import sqlite3
import ipaddress
import subprocess
import threading
import time
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.middleware.gzip import GZipMiddleware

from .body_limit import BodyLimitMiddleware
from .adapters import (
    AgyAdapter,
    HermesAdapter,
    ModelCatalog,
    OpenCodeAdapter,
    ReplyDispatcher,
    RunQueue,
    ThreadAlreadyRunningError,
    WorkspaceCatalog,
    normalize_exec_policy,
    parse_epoch,
)
from .models import (
    ActiveRunsResponse,
    AgentModelsResponse,
    BulkThreadStateRequest,
    BulkThreadStateResponse,
    ContextUsageResponse,
    LabelDeleteResponse,
    LabelListResponse,
    LabelRenameRequest,
    LabelRenameResponse,
    LabelStat,
    PairCreateResponse,
    PairExchangeRequest,
    PairExchangeResponse,
    PairTailscaleRequest,
    SearchIndexRebuildResponse,
    StaleThreadsResponse,
    ThreadCancelResponse,
    ThreadCreateRequest,
    ThreadCreateResponse,
    ThreadDetail,
    ThreadExportResponse,
    ThreadListResponse,
    ThreadMessagesResponse,
    ThreadReplyRequest,
    ThreadReplyResponse,
    ThreadRewindRequest,
    ThreadRewindResponse,
    ThreadQueueAddRequest,
    ThreadQueueAddResponse,
    ThreadQueueDeleteResponse,
    ThreadQueueItem,
    ThreadQueueResponse,
    ThreadRunStatus,
    ThreadStatePatch,
    ThreadStatsResponse,
    ThreadSummary,
    UserPreferences,
    UserPreferencesResponse,
    WorkspaceBrowseResponse,
    WorkspaceListResponse,
    UploadCleanupResponse,
    UploadDeleteResponse,
    UploadItem,
    UploadListResponse,
    UploadResponse,
    DeviceInfo,
    DeviceListResponse,
    DevicePruneResponse,
    DeviceRevokeResponse,
    StateBackupImportRequest,
    StateBackupImportResponse,
    StateBackupPayload,
    ThreadStateBackupItem,
)
from .detector import detect_agents, get_enabled_agents
from .context_usage import build_context_usage
from . import context_catalog
from .search_index import (
    apply_body_snippets,
    get_agy_search_index,
    normalize_text,
    normalized_thread_meta_fields,
    parse_query_terms,
    search_thread_matches,
)
from .state_store import DEFAULT_EXEC_POLICY, EXEC_POLICIES, StateStore
from .uploads import (
    cleanup_uploaded_files,
    delete_uploaded_file,
    list_uploaded_files,
    read_upload_body,
    resolve_uploaded_file,
    save_uploaded_bytes,
)

BRIDGE_STARTED_AT = time.time()
BRIDGE_STARTED_AT_ISO = datetime.fromtimestamp(BRIDGE_STARTED_AT, tz=timezone.utc).isoformat()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        ModelCatalog.prewarm()
        # 上限（context length）は provider の /v1/models 実測。起動時に温めておく
        context_catalog.refresh_async()
        # B145: 検索インデックスの初回移行（パディング FTS 再構築）を起動時に済ませ、
        # 初回検索リクエストが移行コストを払わないようにする
        try:
            get_agy_search_index()
        except Exception as exc:
            print(f"[search] agy index warmup failed: {exc}", flush=True)
    # B55: キューの永続化を接続し、再起動で取り残された実行中 run を拾い直す
    # B197: 復元の各段を独立させ、1段の失敗が残りを巻き込まないようにする
    # （adopt の例外で RunQueue.attach ごと止まると、再起動前のキュー項目がメモリへ
    #  戻らず、API からも見えないまま永久に dispatch されない）。
    _queue_store = None
    try:
        _queue_store = StateStore()
        ReplyDispatcher.attach_store(_queue_store)
    except Exception as exc:  # 復元失敗で bridge 自体を起動不能にしない
        print(f"[run_queue] persistence attach failed: {exc}", flush=True)
    adopted_ok = False
    if _queue_store is not None:
        try:
            ReplyDispatcher.adopt_persisted_runs(_queue_store)
            adopted_ok = True
        except Exception as exc:
            print(f"[run_queue] adopt persisted runs failed: {exc}", flush=True)
        try:
            RunQueue.attach(_queue_store)
        except Exception as exc:
            print(f"[run_queue] queue restore failed: {exc}", flush=True)
        if not os.environ.get("PYTEST_CURRENT_TEST") and adopted_ok:
            # B74: 引き継いだ run は reaper を持たないので、boot 時点で終了監視を張る。
            # これが無いと「bridge 再起動を跨いだ run」の完了が通知対象に一切残らない。
            # adopt が途中で失敗した時は recover_stale を走らせない（生きている run の
            # 二重 dispatch を避ける）。
            for _row in ReplyDispatcher.adopted_runs():
                try:
                    ReplyDispatcher.watch_adopted_run(_row["thread_id"], _row["pid"])
                except Exception as exc:
                    print(f"[run_queue] adopt watcher failed: {exc}", flush=True)
            try:
                RunQueue.recover_stale()
            except Exception as exc:
                print(f"[run_queue] recover stale failed: {exc}", flush=True)
    # B63: 起動時に未使用の古い端末（スモーク等の残骸）を失効させる
    try:
        pruned = StateStore().auto_prune_devices()
        if pruned["pruned_count"]:
            print(f"[devices] auto-pruned {pruned['pruned_count']} unused devices", flush=True)
    except Exception as exc:
        print(f"[devices] auto prune failed: {exc}", flush=True)
    # B179: 失効/使用済みの pair_token を起動時に掃除（実DBで 982 行まで溜まっていた）
    try:
        purged = StateStore().purge_pair_tokens()
        if purged:
            print(f"[pair] purged {purged} expired or used pair tokens", flush=True)
    except Exception as exc:
        print(f"[pair] pair token purge failed: {exc}", flush=True)
    yield


app = FastAPI(title="Agent Inbox Bridge API", version="0.1.0", lifespan=lifespan)

# Define the APK debug directory path
APK_DEBUG_DIR = Path(
    os.environ.get(
        "AGENT_INBOX_APK_DIR",
        str(
            Path(__file__).resolve().parent.parent.parent
            / "android"
            / "app"
            / "build"
            / "outputs"
            / "apk"
            / "debug"
        ),
    )
).expanduser()


@app.get("/api/v1/app/version")
def get_app_version():
    apk_path = APK_DEBUG_DIR / "app-debug.apk"
    if not apk_path.is_file():
        raise HTTPException(status_code=404, detail="APK not built yet")

    meta_path = APK_DEBUG_DIR / "latest.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta.setdefault("apk_url", "/api/v1/app/apk")
            return meta
        except Exception:
            pass

    sha256 = hashlib.sha256(apk_path.read_bytes()).hexdigest()
    return {
        "version_code": 1,
        "version_name": "0.1.0",
        "apk_url": "/api/v1/app/apk",
        "size_bytes": apk_path.stat().st_size,
        "sha256": sha256,
    }


@app.get("/api/v1/app/apk")
def download_app_apk():
    apk_path = APK_DEBUG_DIR / "app-debug.apk"
    if not apk_path.is_file():
        raise HTTPException(status_code=404, detail="APK not built yet")
    return FileResponse(
        path=str(apk_path),
        media_type="application/vnd.android.package-archive",
        filename="agent-inbox.apk",
    )

# B189: JSON 系エンドポイントの本文サイズ上限（DoS 対策）。形状は CORS が外側に
# なるよう CORSMiddleware より先に登録する（413 にも CORS ヘッダが付く）。
app.add_middleware(BodyLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- B131: JSON 応答を gzip で返す（一覧の転送量を削る） --------------------------
# アプリは20秒ごとに `GET /threads?limit=150&include_archived=true` を叩き、実DBでは
# 106,061 バイト（150件・日本語のタイトル/抜粋入り）を毎回受け取っていた。サーバ側の
# 処理は 13ms 程度まで落ちているので、体感を決めているのは「回線ごしの転送量」のほう
# （Tailscale 越しの 5Mbps で約170ms）。同じ本文を gzip にすると 28.7KB（3.7x）になり、
# gzip 化のコストは p50 1.71ms（level 6）。
# Android の OkHttp は既定で `Accept-Encoding: gzip` を送って透過的に解凍するので、
# `Accept-Encoding` を送らないクライアント（curl・既存テスト）には従来どおり無圧縮を返す
# ＝応答の意味は変わらない（解凍後の本文は sha256 一致をテストで固定）。
# 圧縮するのは JSON だけ。APK（zip 済み）・アップロード画像・/pair の HTML は除外する。
_JSON_GZIP_EXCLUDED_CONTENT_TYPES = (
    "text/*",  # /pair の HTML（小さい）
    "application/vnd.android.package-archive",  # /app/apk（既に zip）
    "application/zip",
    "application/gzip",
    "application/pdf",
    "application/octet-stream",
    "image/*",
    "video/*",
    "audio/*",
    "text/event-stream",
)

# B193: GZipMiddleware 自体は `"gzip" in Accept-Encoding` の部分文字列判定で
# `gzip;q=0` を拒否と見ないため、q 値を正規化するラッパーを後段の定義のあとで登録する。


# --- B152: JSON 応答の gzip 済み本文を内容ハッシュで使い回す ----------------------
# アプリは 20 秒ごとに同じ一覧（105KB）を、実行中は 2.5 秒ごとに詳細（135〜200KB）を
# 取得する。B131 で転送量は 1/4 になったが、サーバは毎回 compresslevel=6 で
# 同じ本文を圧縮し直していた（実測: 一覧 2.5ms / 詳細 200KB 6.7ms）。
# 本文（応答モデルの JSON）は従来どおり毎回組み立てる（DB版・状態・時刻依存の
# ステータスは既存キャッシュが解決する）ので、応答の意味は一切変わらない。
# 内容ハッシュが同じ時だけ gzip 済みバイト列を使い回し、解凍後は無圧縮とバイト一致。
_GZIP_BODY_CACHE: "OrderedDict[bytes, bytes]" = OrderedDict()
_GZIP_BODY_CACHE_LOCK = threading.Lock()
_GZIP_BODY_CACHE_MAX = 16


def clear_gzip_body_cache() -> None:
    with _GZIP_BODY_CACHE_LOCK:
        _GZIP_BODY_CACHE.clear()


def _accepts_gzip_header(header: str) -> bool:
    """Accept-Encoding ヘッダ値から gzip を受け入れるか判定する（B193）。

    旧実装は `"q=0" in params` の部分文字列判定だったため、
    `gzip;q=0.9` を拒否と誤判定して圧縮キャッシュ経路を素通りさせ、
    `gzip;q=0, *` を逆に受け入れていた。明示的な gzip の q を `*` より優先し、
    q は 0..1 の数値として扱う（不正値は 0＝拒否、省略時は 1）。
    """
    gzip_q: Optional[float] = None
    wildcard_q: Optional[float] = None

    def _parse_q(params: list[str]) -> float:
        for param in params:
            name, sep, value = param.partition("=")
            if name.strip().lower() != "q":
                continue
            if not sep:
                return 0.0
            try:
                q = float(value.strip().strip('"'))
            except ValueError:
                return 0.0
            if not (0.0 <= q <= 1.0):
                return 0.0
            return q
        return 1.0

    for part in (header or "").split(","):
        pieces = part.split(";")
        token = pieces[0].strip().lower()
        if token not in ("gzip", "*"):
            continue
        q = _parse_q(pieces[1:])
        if token == "gzip":
            if gzip_q is None or q > gzip_q:
                gzip_q = q
        else:
            if wildcard_q is None or q > wildcard_q:
                wildcard_q = q
    if gzip_q is not None:
        return gzip_q > 0.0
    return wildcard_q is not None and wildcard_q > 0.0


def _accepts_gzip(request: Optional[Request]) -> bool:
    if request is None:
        return False
    return _accepts_gzip_header(request.headers.get("accept-encoding", ""))


class _StrictGZipMiddleware:
    """Accept-Encoding の q 値と明示拒否を尊重する GZipMiddleware ラッパー（B193）。

    Starlette の GZipMiddleware は `"gzip" in Accept-Encoding` の部分文字列で
    判定するため、`Accept-Encoding: gzip;q=0` や `gzip;q=0, *` のように
    クライアントが gzip を明示的に拒否しても圧縮応答を返してしまう。
    ここで正規化したヘッダ（受け入れる時だけ `gzip`、拒否時は `identity`）に
    差し替えて内側の GZipMiddleware に渡す。
    """

    def __init__(self, app, **kwargs):
        self.app = app
        self._gzip = GZipMiddleware(app, **kwargs)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self._gzip(scope, receive, send)
            return
        raw_headers = list(scope.get("headers") or [])
        accept_values = [
            value.decode("latin-1")
            for key, value in raw_headers
            if key.lower() == b"accept-encoding"
        ]
        accepted = _accepts_gzip_header(",".join(accept_values))
        rewritten = [
            (key, value)
            for key, value in raw_headers
            if key.lower() != b"accept-encoding"
        ]
        rewritten.append(
            (b"accept-encoding", b"gzip" if accepted else b"identity")
        )
        new_scope = dict(scope)
        new_scope["headers"] = rewritten
        await self._gzip(new_scope, receive, send)


app.add_middleware(
    _StrictGZipMiddleware,
    minimum_size=1024,
    compresslevel=6,
    # 128KiB 未満はイベントループ上で圧縮される（この一覧は 106KB）。
    thread_minimum_size=64 * 1024,
    exclude_content_types=_JSON_GZIP_EXCLUDED_CONTENT_TYPES,
)


def _gzip_compressed_body(body: bytes) -> bytes:
    key = hashlib.sha256(body).digest()
    with _GZIP_BODY_CACHE_LOCK:
        hit = _GZIP_BODY_CACHE.get(key)
        if hit is not None:
            _GZIP_BODY_CACHE.move_to_end(key)
            return hit
    packed = gzip.compress(body, compresslevel=6, mtime=0)
    with _GZIP_BODY_CACHE_LOCK:
        if len(_GZIP_BODY_CACHE) >= _GZIP_BODY_CACHE_MAX:
            _GZIP_BODY_CACHE.popitem(last=False)
        _GZIP_BODY_CACHE[key] = packed
    return packed


def _json_response(response_model, request: Optional[Request]) -> Response:
    """応答モデルを JSON にして返す（大きな本文の gzip は内容が同じなら使い回す）。"""
    body = response_model.model_dump_json().encode("utf-8")
    if len(body) >= 1024 and _accepts_gzip(request):
        packed = _gzip_compressed_body(body)
        # Content-Encoding を付けて返すと GZipMiddleware は二重圧縮せず素通しする。
        return Response(
            content=packed,
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
        )
    return Response(content=body, media_type="application/json")


def get_state_store() -> StateStore:
    return StateStore()


def authenticate_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid or missing authorization header")
    token = authorization[7:].strip()
    payload = get_state_store().validate_jwt(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return payload


def _is_snoozed(snooze_until: Optional[str], now_epoch: Optional[float] = None) -> bool:
    if not snooze_until or not isinstance(snooze_until, str):
        return False
    cleaned = snooze_until.strip()
    if not cleaned:
        return False
    epoch = parse_epoch(cleaned)
    if epoch <= 0:
        return False
    ref_now = now_epoch if now_epoch is not None else time.time()
    return epoch > ref_now


def _validate_snooze_until(snooze_until: Optional[str]) -> None:
    if snooze_until is None:
        return
    cleaned = snooze_until.strip()
    if not cleaned:
        return
    try:
        datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="Invalid snooze_until timestamp; expected ISO-8601 format",
        )


def apply_state_override(
    thread: ThreadSummary,
    state: Optional[dict],
    running_ids: Optional[set] = None,
) -> ThreadSummary:
    """state をスレッドに反映する。`running_ids` を渡すと実行中判定のロック取得を省く（B153）。"""
    updates = {}
    if state:
        for key in ("unread", "starred", "archived", "labels", "pinned", "exec_policy"):
            if state.get(key) is not None:
                updates[key] = state[key]
        custom_title = state.get("custom_title")
        if isinstance(custom_title, str) and custom_title.strip():
            updates["custom_title"] = custom_title.strip()
            updates["title"] = custom_title.strip()
        note = state.get("note")
        if isinstance(note, str) and note.strip():
            updates["note"] = note.strip()
        snooze_until = state.get("snooze_until")
        if isinstance(snooze_until, str) and snooze_until.strip() and _is_snoozed(snooze_until):
            updates["snooze_until"] = snooze_until.strip()
    is_running = (
        thread.id in running_ids
        if running_ids is not None
        else ReplyDispatcher.is_running(thread.id)
    )
    if is_running:
        updates["status"] = "running"
    return thread.model_copy(update=updates) if updates else thread


def _effective_search_meta(thread: ThreadSummary, state: Optional[dict]) -> str:
    """`apply_state_override` と同じ優先順位で検索メタ用フィールドだけ解決する（B153）。

    検索の一致判定は title/custom_title/note/labels（状態で変わる）と不変な
    snippet/workspace/agent にしか依存しない。`model_copy` せずに実効値で
    `normalized_thread_meta_fields()` を呼ぶため、コピー前の生スレッドでも同じ結果になる。
    """
    title = thread.title
    custom_title = thread.custom_title
    note = thread.note
    labels = thread.labels
    if state:
        ct = state.get("custom_title")
        if isinstance(ct, str) and ct.strip():
            custom_title = ct.strip()
            title = ct.strip()
        nv = state.get("note")
        if isinstance(nv, str) and nv.strip():
            note = nv.strip()
        if state.get("labels") is not None:
            labels = state["labels"]
    return normalized_thread_meta_fields(
        thread.id,
        title,
        custom_title,
        note,
        labels,
        thread.snippet,
        thread.workspace,
        thread.agent,
    )


def _pending_policy_expired(item: dict, now: float) -> bool:
    """pending exec_policy が TTL(900s) を過ぎているか（created_at 不正も期限切れ扱い）。"""
    created = item.get("created_at")
    if not isinstance(created, (int, float)) or isinstance(created, bool):
        return True
    return (now - float(created)) > StateStore.PENDING_EXEC_POLICY_TTL


def _bind_pending_exec_policies(store, threads: list[ThreadSummary]) -> None:
    """作成時に指定された exec_policy を、出現した新規スレッドへ一度だけ紐付ける。"""
    # B192: TTL(900s) を過ぎた pending も読む。作成 run が生きている間（長い初回プロンプト）は
    # 15分を超えても pid→スレッドの正確な対応付けで束縛する必要がある（従来は TTL で項目が
    # 消え、新規スレッドが既定 yolo のまま確定＝N3 fail-open だった）。
    pending = store.list_pending_exec_policies(include_expired=True)
    if not pending:
        return
    now = time.time()
    known = store.get_all_thread_states()
    bound: dict[str, str] = {}
    consumed: list[dict] = []
    for item in pending:
        policy = item.get("policy")
        agent = item.get("agent")
        if policy not in EXEC_POLICIES:
            consumed.append(item)
            continue
        # B93: 作成 run の pid が分かる時は「その run が対応付いたスレッド」へ直接適用する。
        # ヒューリスティック（新しいスレッドを max(updated_at) で選ぶ）は、作成 run が
        # セッションを作らずに終わった場合に、その後の無関係な新規スレッドへ
        # ポリシーを漏らしていた（実測: 失敗した readonly 作成 → 次の既定作成が readonly）。
        run_pid = item.get("run_pid")
        if run_pid is not None:
            try:
                run_pid = int(run_pid)
            except (TypeError, ValueError):
                run_pid = None
        if run_pid is not None:
            bound_thread = None
            try:
                bound_thread = ReplyDispatcher.created_run_thread_id(run_pid)
            except Exception:
                bound_thread = None
            if bound_thread:
                current = (known.get(bound_thread) or {}).get("exec_policy")
                if current is None or normalize_exec_policy(current) == DEFAULT_EXEC_POLICY:
                    # 既定（または行なし）なら適用。ユーザーが明示的に別ポリシーを選んで
                    # いれば上書きせず、この pending は役目を終える。
                    # B162: 保存に失敗したら一覧ごと 500 にせず、pending を残して次回再試行する。
                    try:
                        store.update_thread_state(bound_thread, ThreadStatePatch(exec_policy=policy))
                    except Exception:
                        continue
                    bound[bound_thread] = policy
                consumed.append(item)
                continue
            try:
                # 猶予を過ぎてもスレッドが現れない＝作成 run はセッションを作らず終了。
                # ここで候補ヒューリスティックに流すと、後から作られた無関係な新規
                # スレッド（既定 yolo）が吸い取られる（実測: 失敗作成→次の作成が readonly）。
                if ReplyDispatcher.created_run_finished_without_thread(run_pid):
                    consumed.append(item)
                    continue
            except Exception:
                pass
        # B164: bridge 再起動で作成 run のメモリ追跡が失われた（pid 不明）場合、
        # 従来のヒューリスティックは無関係な新規スレッドへポリシーを漏らしていた
        # （実測: 失敗作成→再起動→別スレッドが readonly）。プロンプト完全一致で
        # 元スレッドだけを特定し、一致が無ければ破棄する（生存中は再照合を待つ）。
        lost_after_restart = False
        if run_pid is not None:
            try:
                lost_after_restart = not ReplyDispatcher.created_run_tracked(run_pid)
            except Exception:
                lost_after_restart = False
        # B181: 作成時の一覧取得に失敗した pending は known_thread_ids が None（＝作成前に
        # 存在したIDを控えていないため、ID差分のヒューリスティックは直近に動いた無関係な
        # スレッドへポリシーを吸わせ得る）。B164 と同じくプロンプト完全一致で特定する。
        target_ws = os.path.expanduser(str(item.get("workspace") or "")).rstrip("/")
        created_at = float(item.get("created_at") or 0)
        # B92: 作成要求の時点で既に存在した（直近に動きのあった）スレッドは候補から外す。
        # これが無いと「新規スレッドがまだ一覧に現れていない瞬間の一覧取得」で、
        # 無関係な最近のスレッドが max(updated_at) で勝ち、要求したポリシーを吸い取る
        # （実測: readonly で作成 → 別スレッドが readonly になり、新規は --yolo で実行）。
        existed = item.get("known_thread_ids")
        existed_set = set(existed) if isinstance(existed, list) else None
        if existed_set is None:
            lost_after_restart = True
        # 要求時刻より前に動いたスレッドは対象外（猶予2秒。時計は同一ホスト）。
        # known_thread_ids の無い旧レコードは従来どおり5分の猶予で判定する。
        since = created_at - (2.0 if existed_set is not None else 300.0)
        # B93: 別の作成 run が確保したスレッドは横取りしない（失敗作成の policy が
        # 次の作成スレッドへ漏れる主因）。
        try:
            claimed_by_runs = ReplyDispatcher.created_run_claimed_thread_ids()
        except Exception:
            claimed_by_runs = set()
        candidates = [
            t for t in threads
            if t.agent == agent
            and t.id not in known
            and t.id not in bound
            and t.id not in claimed_by_runs
            and (existed_set is None or t.id not in existed_set)
            and (not target_ws or (t.workspace or "").rstrip("/") == target_ws)
            and parse_epoch(t.updated_at) >= since
        ]
        if lost_after_restart and run_pid is not None:
            prompt = item.get("prompt")
            if isinstance(prompt, str) and prompt.strip():
                want_prompt = prompt.strip()
                # B171: 状態行（既読マーク等で既定 yolo の行）が先に作られたスレッドは
                # `t.id not in known` の候補から外れる。再起動で追跡を失った後でも
                # プロンプト完全一致なら本人と特定できるので、既定ポリシーの状態行に
                # 限って照合対象へ戻す（readonly/standard の明示指定は上書きしない）。
                known_default = [
                    t for t in threads
                    if t.id in known
                    and (known.get(t.id) or {}).get("exec_policy") in (None, DEFAULT_EXEC_POLICY)
                    and t.agent == agent
                    and t.id not in bound
                    and t.id not in claimed_by_runs
                    and (existed_set is None or t.id not in existed_set)
                    and (not target_ws or (t.workspace or "").rstrip("/") == target_ws)
                    and parse_epoch(t.updated_at) >= since
                ]
                exact = []
                checked: set[str] = set()
                for t in list(candidates) + known_default:
                    if t.id in checked:
                        continue
                    checked.add(t.id)
                    try:
                        first_text = ReplyDispatcher._first_user_text(agent, t)
                    except Exception:
                        first_text = None
                    if first_text == want_prompt:
                        exact.append(t)
                if len(exact) > 1:
                    # 同名プロンプトが複数: 誤束縛しない（次回に持ち越す）
                    continue
                if len(exact) == 1:
                    candidates = exact
                else:
                    candidates = []
            else:
                # プロンプト未保存の旧レコード: 照合できないので束縛しない
                candidates = []
            if not candidates:
                try:
                    still_alive = ReplyDispatcher.created_run_pid_alive(int(run_pid))
                except Exception:
                    still_alive = True
                if still_alive:
                    # 作成 run がまだ生きている: セッションが現れるのを待つ
                    continue
                # 追跡が失われ、プロンプト一致スレッドも無い＝作成失敗として破棄
                consumed.append(item)
                continue
        if not candidates:
            # まだ新規スレッドが一覧に現れていない: この項目は保留のまま残す
            continue
        if _pending_policy_expired(item, now) and not lost_after_restart:
            # B192: TTL 超過の pending は「正確な対応付け」（run_pid→スレッド / 再起動後の
            # プロンプト完全一致）でしか使わない。委細なヒューリスティックで使うと無関係な
            # 新規スレッドへ漏れるため、生きている作成 run のスレッド出現待ちなら保留し、
            # そうでなければ破棄する。
            alive = False
            if run_pid is not None:
                try:
                    alive = ReplyDispatcher.created_run_pid_alive(run_pid)
                except Exception:
                    alive = False
            if alive:
                continue
            consumed.append(item)
            continue
        target = max(candidates, key=lambda t: parse_epoch(t.updated_at))
        try:
            store.update_thread_state(target.id, ThreadStatePatch(exec_policy=policy))
        except Exception:
            # B162: 保存できない間は消費せず保留のまま（次回の一覧取得で再試行）
            continue
        bound[target.id] = policy
        consumed.append(item)
    if consumed:
        # 消費した項目だけをアトミックに消す。従来の「残りで丸ごと上書き」は、
        # この関数の読み取り〜書き込みの間に POST /threads が積んだ pending を
        # まとめて消していた（実測: 同時作成の readonly が 5/5 消失＝yolo で実行）。
        try:
            store.remove_pending_exec_policies(consumed)
        except Exception:
            pass


def _load_raw_threads(enabled: set) -> list[ThreadSummary]:
    """有効エージェントのアダプタから生スレッド一覧を集約する（全列挙）。

    一覧の1ページ分だけが要る時は `_load_page_threads()` を使う（B127）。
    紐付け（B83/B90）は全列挙が前提の副作用なので、ここでだけ走らせる。
    """
    raw_threads: list[ThreadSummary] = []
    if "hermes" in enabled:
        raw_threads.extend(HermesAdapter.get_threads())
    if "agy" in enabled:
        raw_threads.extend(AgyAdapter.get_threads())
    if "opencode" in enabled:
        raw_threads.extend(OpenCodeAdapter.get_threads())
    # B90: 新規セッション作成の初回プロンプトを run として追跡対象に載せる。
    # B93: 先に対応付けることで、作成時の exec_policy を「その run のスレッド」へ
    # 直接適用できる（同じ一覧リクエスト内で解決する）。
    try:
        ReplyDispatcher.bind_created_runs(raw_threads)
    except Exception:
        pass
    try:
        _bind_pending_exec_policies(get_state_store(), raw_threads)
    except Exception:
        # 紐付け失敗で一覧取得自体を壊さない
        pass
    return raw_threads


def _load_page_threads(enabled: set, page: int) -> list[ThreadSummary]:
    """一覧の1ページ分だけを「まず時刻で絞ってから」組み立てる（B127）。

    3つのアダプタはそれぞれ独立に「更新の新しい順 page 件」を持っているので、
    全体の上位 page 件に入る候補は、その3リストのどれかに含まれる行だけ。
    まず `list_page_meta()` で各アダプタの page 件の時刻だけを安く集め、
    全体の page 位の時刻（カットオフ）を決めて、それ以上の行だけを
    `get_threads(ids=...)` で本構築する。

    なぜ要るか: 従来は各アダプタに `get_threads(limit=page)` を投げていたため、
    3アダプタ×page 件ぶんの ThreadSummary を組み立ててから全体を並べ替えて
    page 件に切っていた。opencode は1スレッドごとに `part` を JSON パースするので
    150件で約31ms かかり、ページに残るのが10件でも同じだけ払っていた
    （実DBコピー実測: 一覧 74.2ms → 39.9ms）。

    返す並びは従来と同じ「アダプタ順（hermes→agy→opencode）× 各アダプタ内の
    更新降順」で、呼び出し側の (pinned, updated_at) ソートに対して安定。
    """
    meta: list[dict] = []
    if "hermes" in enabled:
        meta.extend(HermesAdapter.list_page_meta(page))
    if "agy" in enabled:
        meta.extend(AgyAdapter.list_page_meta(page))
    if "opencode" in enabled:
        meta.extend(OpenCodeAdapter.list_page_meta(page))
    if not meta:
        return []

    ordered = list(meta)  # 出力順（アダプタ順）を保つコピー
    ranked = sorted(meta, key=lambda m: parse_epoch(m["updated_at"]), reverse=True)
    # 全体の page 位の時刻。母数が page に満たない時は全件が対象。
    cutoff = parse_epoch(ranked[page - 1]["updated_at"]) if len(ranked) >= page else 0.0
    keep_ids: dict[str, list[str]] = {"hermes": [], "agy": [], "opencode": []}
    for m in ranked:
        if parse_epoch(m["updated_at"]) >= cutoff:
            keep_ids[m["agent"]].append(m["external_id"])

    built: dict[str, ThreadSummary] = {}
    if "hermes" in enabled and keep_ids["hermes"]:
        built.update({t.id: t for t in HermesAdapter.get_threads(ids=keep_ids["hermes"])})
    if "agy" in enabled and keep_ids["agy"]:
        built.update({t.id: t for t in AgyAdapter.get_threads(ids=keep_ids["agy"])})
    if "opencode" in enabled and keep_ids["opencode"]:
        built.update({t.id: t for t in OpenCodeAdapter.get_threads(ids=keep_ids["opencode"])})

    return [built[m["id"]] for m in ordered if m["id"] in built]


def _can_limit_thread_list(
    *,
    agent: Optional[str],
    status: Optional[str],
    q: Optional[str],
    workspace: Optional[str],
    label: Optional[str],
    unread_only: bool,
    pinned_only: bool,
    starred_only: bool,
    running_only: bool,
    has_note: bool,
    include_archived: bool,
    snoozed_only: bool,
    include_snoozed: bool,
    overrides: dict,
) -> bool:
    """`GET /api/v1/threads` を LIMIT 押し込み経路で捌いてよいか（B125）。

    押し込みは「フィルタ無し・アーカイブ込み・ピン留め無し・未解決の紐付け無し」の時だけ安全:
    - フィルタ（q/agent/label/…）は状態オーバーレイや本文に依存し、件数を押し込むと
      ページ外の該当スレッドを取り落とす。
    - 並び順の第一キーが pinned なので、ピン留めが1つでもあるとページ外のピンを取り落とす。
    - 紐付け（B83/B90）は全列挙でしか進まない。
    """
    if any([agent, status, q, workspace, label, unread_only, pinned_only, starred_only,
            running_only, has_note, snoozed_only]):
        return False
    if not include_archived or not include_snoozed:
        return False
    for state in overrides.values():
        if state.get("pinned"):
            return False
    return not _pending_bindings_exist()



def _load_thread_flags(enabled: set) -> list[dict]:
    """件数集計用の軽量一覧（id と状態フラグだけ・ThreadSummary は組み立てない）。

    `GET /api/v1/stats` と `GET /api/v1/labels` は件数しか要らないのに
    `_load_raw_threads()`（タイトル/スニペット/メッセージ件数のための
    相関サブクエリ付き全件 SELECT）を回していた。アプリは一覧更新のたびに
    /threads + /stats + /labels を叩くので、同じ全走査を3回払っていた
    （実DB 2742スレッドで実測 2026-12-14: /stats p50 325ms / /labels p50 197ms。
    内訳は hermes 97ms・opencode 52ms・agy 12ms・状態のオーバーレイ 8ms）。
    各アダプタの `list_thread_flags()` は WHERE だけ同じで、本文を読まない。
    """
    flags: list[dict] = []
    # B138: 各アダプタの一覧は DB 版つきでメモ化した dict を共有して返すので、
    # ここで `f["agent"] = ...` と書き換えず（agent はアダプタ側で載せている）、
    # 読み取り専用のまま連結する。
    if "hermes" in enabled:
        flags.extend(HermesAdapter.list_thread_flags())
    if "agy" in enabled:
        flags.extend(AgyAdapter.list_thread_flags())
    if "opencode" in enabled:
        flags.extend(OpenCodeAdapter.list_thread_flags())
    return flags


def _effective_flag(state: Optional[dict], key: str, raw: bool) -> bool:
    """`apply_state_override()` と同じ優先順位で真偽を解決する。

    state の値が None でないときだけ上書きし、無ければアダプタの生値をそのまま使う。
    """
    if state:
        value = state.get(key)
        if value is not None:
            return bool(value)
    return bool(raw)


# Hermes の内部通知（バックグラウンドプロセス完了など）は role=user として保存される。
# 本物は必ず「[IMPORTANT: …」で始まり、末尾が gateway の footer（…because of it.]）で終わる。
# 部分一致で判定すると、ユーザーが通知文をコピペ引用しただけの発言まで巻き込む。
_NOTICE_PREFIX = "[IMPORTANT:"
_NOTICE_FOOTER_HEAD = "generated by the Hermes gateway"
_NOTICE_FOOTER_TAIL = "because of it.]"
_NOTICE_FOOTER_WINDOW = 400


def _is_internal_notice(content: str) -> bool:
    """Hermes が role=user として残した「本物の」内部通知かどうか。

    ユーザーが通知文を貼り付けて自分の発言として送った場合は、先頭が自分の文章なので
    ここで False になり、ユーザーの吹き出しのまま残る。
    """
    text = (content or "").strip()
    if not text.startswith(_NOTICE_PREFIX):
        return False
    if not text.endswith(_NOTICE_FOOTER_TAIL):
        return False
    return _NOTICE_FOOTER_HEAD in text[-_NOTICE_FOOTER_WINDOW:]


def _retag_internal_notices(messages: list, agent: str) -> list:
    """内部通知を role=notification に付け替える（1件→1件、件数は変えない）。

    Hermes は内部通知を role=user の行として書き込むため、そのまま返すと
    「ユーザーが言っていないこと」がユーザー発話として表示される。件数を変えずに
    role だけ付け替えるのは、message_count と詳細の件数を揃える契約（B87）を守るため。
    """
    if agent != "hermes":
        return messages
    return [
        m.model_copy(update={"role": "notification"})
        if m.role == "user" and _is_internal_notice(m.content) else m
        for m in messages
    ]


def _load_thread_messages(summary: ThreadSummary) -> list:
    """スレッドの agent に応じてメッセージ取得先を切り替える。

    本文が空のメッセージ（Hermes のツール呼び出しラッパー等）は UI 上は空の
    ボックスにしかならないので、表示・件数の両方から除外する。
    内部通知（role=user として保存されているもの）は notification に付け替える。
    """
    if summary.agent == "hermes":
        messages = HermesAdapter.get_messages(summary.external_id)
    elif summary.agent == "opencode":
        messages = OpenCodeAdapter.get_messages(summary.external_id)
    else:
        messages = AgyAdapter.get_messages(summary.external_id)
    visible = [m for m in messages if (m.content or "").strip()]
    return _retag_internal_notices(visible, summary.agent)


def _remember_default_agent(agent: str) -> None:
    """最後に使ったハーネスを新規セッションのデフォルトとして永続化する。"""
    if agent not in ("agy", "hermes", "opencode"):
        return
    try:
        store = get_state_store()
        prefs = store.get_preferences() or {}
        if prefs.get("default_agent") != agent:
            prefs["default_agent"] = agent
            store.save_preferences(prefs)
    except Exception:
        # 既定値の保存失敗でセッション作成自体を失敗させない
        pass


def _pending_bindings_exist() -> bool:
    """未解決の作成時 exec_policy / 作成 run があるか。

    これらは「一覧を列挙して初めて新規スレッドに紐付く」経路（B83/B90）なので、
    残っている間は単票の高速経路を使わず従来どおり全列挙する。
    判定できない時は True（安全側＝従来動作）を返す。
    """
    try:
        # B192: 期限切れでも作成 run が生きている pending は未解決なので一覧側で処理する。
        if get_state_store().list_pending_exec_policies(include_expired=True):
            return True
    except Exception:
        return True
    try:
        return ReplyDispatcher.has_unbound_created_runs()
    except Exception:
        return True


def _find_thread(thread_id: str) -> Optional[ThreadSummary]:
    if thread_id.startswith("hermes:"):
        session_id = thread_id.split(":", 1)[1]
        # 単票は主キー検索で済ませる（全列挙は相関サブクエリ3本×全セッションで
        # 実DB 1310セッション時 約95ms。詳細/メッセージ/キュー/コンテキスト/
        # state PATCH/reply/cancel がすべてここを通っていた）。
        # 未解決の紐付けが残っている間だけ従来の全列挙へ落とす（B83/B90 の契約を保つ）。
        fast = HermesAdapter.get_thread(session_id)
        if fast is not None and not _pending_bindings_exist():
            return fast
        threads = HermesAdapter.get_threads()
    elif thread_id.startswith("agy:"):
        conversation_id = thread_id.split(":", 1)[1]
        # B172: agy も単票（主キー）で読む。従来は一覧（1204件のモデル構築、実DB
        # コピー実測 cold median 8.9ms / max 50.5ms）を毎回回していて、詳細・
        # メッセージ・キュー・コンテキスト・state PATCH・reply・cancel・rewind が
        # すべてそのコストを払っていた。
        fast = AgyAdapter.get_thread(conversation_id)
        if not _pending_bindings_exist():
            return fast
        threads = AgyAdapter.get_threads()
    elif thread_id.startswith("opencode:"):
        session_id = thread_id.split(":", 1)[1]
        # B98: opencode も単票（主キー）で読む。従来は一覧（最大200セッション×part 集計、
        # 実測 p50 56.5ms）を毎回回していて、LIMIT 200 から外れたセッションは 404 だった。
        fast = OpenCodeAdapter.get_thread(session_id)
        if fast is not None and not _pending_bindings_exist():
            return fast
        threads = OpenCodeAdapter.get_threads()
    else:
        return None
    # B83: 新規作成時の exec_policy は一覧取得時にしか紐付いていなかったため、
    # 一覧を踏まずに詳細/返信へ進むと、作成直後のスレッドが要求した
    # readonly/standard ではなく既定の yolo（全権限）で走っていた
    # （実測: 詳細=exec_policy yolo / 返信 argv に --yolo）。
    # どの経路でも _find_thread を通るので、ここで pending を解決してから返す。
    try:
        # B93: 先に作成 run を対応付ける（pid → スレッド）と、pending policy を
        # そのスレッドへ直接適用できる。
        ReplyDispatcher.bind_created_runs(threads)
    except Exception:
        pass
    try:
        _bind_pending_exec_policies(get_state_store(), threads)
    except Exception:
        # 紐付け失敗で詳細/返信そのものを壊さない
        pass
    for t in threads:
        if t.id == thread_id:
            return t
    return None


@app.post("/api/v1/pair/tailscale", response_model=PairExchangeResponse)
def pair_tailscale(request: Request, req: Optional[PairTailscaleRequest] = None):
    """
    Pair with Tailscale network nodes.
    
    This endpoint allows authorized Tailscale nodes to pair with the bridge 
    without requiring manual token entry.
    
    Args:
        request: FastAPI request object
        req: Optional request body containing device name
        
    Returns:
        PairExchangeResponse: JWT access token and expiration details
        
    Raises:
        HTTPException: If client is not authorized or Tailscale verification fails
    """
    client_ip = request.client.host if request.client else None
    verified = verify_tailscale_client(client_ip)
    
    if not verified:
        raise HTTPException(
            status_code=403, 
            detail="Client is not an authorized Tailscale node for this host"
        )
    
    # Authentication successful
    device_name = (req.device_name if req and req.device_name else None) or verified.get("node_name", "Tailscale Device")
    store = get_state_store()
    access_token, expires_at = store.generate_jwt(sub="mobile", device_name=device_name)
    
    return PairExchangeResponse(access_token=access_token, token_type="bearer", expires_at=expires_at)
@app.get("/api/v1/health")
def health():
    detected = detect_agents()
    # 件数だけを数える軽量経路を使う（従来は get_threads() を3エージェント分呼び、
    # 実DBで 1リクエスト 217ms・うち52msがメッセージ行の読み出しだった）。
    # health は認証不要なので、重い処理を公開しているとスレッドプールを埋められて
    # N1通知の差分取得や N2キューの応答が遅れる（同時実行で実測）。
    agy_count = AgyAdapter.count_threads() if detected["agy"]["enabled"] else 0
    hermes_count = HermesAdapter.count_threads() if detected["hermes"]["enabled"] else 0
    opencode_count = OpenCodeAdapter.count_threads() if detected["opencode"]["enabled"] else 0
    enabled_agents = [name for name, info in detected.items() if info["enabled"]]
    search_stats = get_agy_search_index().get_stats()
    store = get_state_store()
    store_metrics = store.get_health_metrics()
    try:
        disk_path = os.path.dirname(os.path.abspath(store.db_path)) or "."
        usage = shutil.disk_usage(disk_path)
        disk_info = {
            "total_bytes": int(usage.total),
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
        }
    except OSError:
        disk_info = {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0}
    return {
        "status": "ok",
        "version": app.version,
        "started_at": BRIDGE_STARTED_AT_ISO,
        "uptime_seconds": max(0, int(time.time() - BRIDGE_STARTED_AT)),
        "agents": {"agy": agy_count, "hermes": hermes_count, "opencode": opencode_count},
        "detected_agents": detected,
        "enabled_agents": enabled_agents,
        "total_threads": agy_count + hermes_count + opencode_count,
        "search_index": search_stats,
        "state_db_size_bytes": store_metrics["state_db_size_bytes"],
        "active_devices": store_metrics["active_devices"],
        "total_devices": store_metrics["total_devices"],
        "tracked_thread_states": store_metrics["tracked_thread_states"],
        "disk_free_bytes": disk_info["free_bytes"],
        "disk_total_bytes": disk_info["total_bytes"],
        "disk": disk_info,
    }


def is_allowed_pair_ip(client_ip: Optional[str]) -> bool:
    if not client_ip:
        return False
    if client_ip == "testclient":
        return True
    try:
        ip = ipaddress.ip_address(client_ip)
        if ip.is_loopback:
            return True
        if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
            return True
        if isinstance(ip, ipaddress.IPv6Address) and ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
            return True
        return False
    except ValueError:
        return False


def get_tailscale_owner_login() -> Optional[str]:
    login = os.environ.get("AGENT_INBOX_OWNER_EMAIL")
    if login:
        return login
    try:
        result = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            self_node = data.get("Self", {})
            user_id = str(self_node.get("UserID", ""))
            users = data.get("User", {})
            if user_id in users:
                return users[user_id].get("LoginName")
    except Exception:
        pass
    return None


def verify_tailscale_client(client_ip: Optional[str]) -> Optional[dict]:
    """
    Verify if the client IP is a valid Tailscale node for this host.
    
    Args:
        client_ip (str): The client IP address
        
    Returns:
        dict: A dictionary with login and node_name if valid, None otherwise
    """
    # If client_ip is None or empty, return None
    if not client_ip:
        return None
    
    # For testing purposes, if it's a test client or localhost, return mock data
    if client_ip == "testclient" or client_ip == "127.0.0.1":
        if os.environ.get("TEST_MOCK_TAILSCALE") == "1":
            return {"login": os.environ.get("AGENT_INBOX_OWNER_EMAIL", "test@example.com"), "node_name": "test-device"}
        return None
    
    # Check if IP is in Tailscale ranges
    try:
        ip = ipaddress.ip_address(client_ip)
        # Check if it's in Tailscale IPv4 range (100.64.0.0/10)
        if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
            pass  # Valid Tailscale IPv4
        # Check if it's in Tailscale IPv6 range (fd7a:115c:a1e0::/48)
        elif isinstance(ip, ipaddress.IPv6Address) and ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
            pass  # Valid Tailscale IPv6
        else:
            # Not a Tailscale IP
            return None
    except ValueError:
        # Invalid IP address
        return None
    
    # Get the whois information for the client IP
    try:
        result = subprocess.run(
            ["tailscale", "whois", "--json", client_ip],
            capture_output=True,
            text=True,
            timeout=3
        )
        if result.returncode != 0:
            return None
            
        data = json.loads(result.stdout)
        
        # Extract login from whois data
        login = data.get("UserProfile", {}).get("LoginName")
        owner_login = get_tailscale_owner_login()
        
        # Verify that the login matches the owner
        if login and login == owner_login:
            return {
                "login": login,
                "node_name": data.get("Node", {}).get("ComputedName", "tailscale-device")
            }
        
        return None
    except Exception:
        return None


@app.get("/pair", response_class=HTMLResponse)
def get_pair_web(request: Request):
    client_ip = request.client.host if request.client else None
    if not is_allowed_pair_ip(client_ip):
        raise HTTPException(status_code=403, detail="Access restricted to Tailscale network and localhost")

    store = get_state_store()
    pair_token, expires_at = store.create_pair_token()
    host = os.environ.get("AGENT_INBOX_PUBLIC_HOST", socket.gethostname())
    qr_payload = json.dumps({"v": 1, "host": host, "token": pair_token})

    # Generate QR code SVG
    import io
    import qrcode
    import qrcode.image.svg

    qr = qrcode.QRCode(
        image_factory=qrcode.image.svg.SvgImage,
        box_size=10,
        border=2,
    )
    qr.add_data(qr_payload)
    img = qr.make_image()
    buf = io.BytesIO()
    img.save(buf)
    svg_content = buf.getvalue().decode("utf-8")
    svg_clean = svg_content.split("?>", 1)[-1].strip()

    html = f"""<!DOCTYPE html>
<html lang="ja">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Agent Inbox Pairing</title>
    <style>
        :root {{
            --bg: #0f172a;
            --card-bg: #1e293b;
            --text: #f8fafc;
            --text-muted: #94a3b8;
            --primary: #38bdf8;
            --border: #334155;
        }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: var(--bg);
            color: var(--text);
            margin: 0;
            padding: 24px 16px;
            display: flex;
            justify-content: center;
            align-items: center;
            min-height: 100vh;
            box-sizing: border-box;
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 16px;
            padding: 32px 24px;
            max-width: 440px;
            width: 100%;
            text-align: center;
            box-shadow: 0 10px 25px rgba(0,0,0,0.3);
        }}
        h1 {{
            font-size: 1.5rem;
            margin: 0 0 8px 0;
            font-weight: 700;
        }}
        p.subtitle {{
            color: var(--text-muted);
            font-size: 0.9rem;
            margin: 0 0 24px 0;
        }}
        .qr-wrapper {{
            background: white;
            padding: 16px;
            border-radius: 12px;
            display: inline-block;
            margin-bottom: 24px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.15);
        }}
        .qr-wrapper svg {{
            display: block;
            width: 240px;
            height: 240px;
        }}
        .manual-section {{
            text-align: left;
            background: rgba(0, 0, 0, 0.2);
            border: 1px solid var(--border);
            border-radius: 8px;
            padding: 16px;
            margin-bottom: 20px;
            font-size: 0.85rem;
        }}
        .field {{
            margin-bottom: 10px;
        }}
        .field:last-child {{
            margin-bottom: 0;
        }}
        .field-label {{
            color: var(--text-muted);
            font-size: 0.75rem;
            margin-bottom: 4px;
            text-transform: uppercase;
            letter-spacing: 0.05em;
        }}
        .field-value {{
            font-family: monospace;
            word-break: break-all;
            background: rgba(255,255,255,0.05);
            padding: 6px 8px;
            border-radius: 4px;
            color: var(--primary);
            user-select: all;
        }}
        button.btn {{
            width: 100%;
            background: var(--primary);
            color: #0f172a;
            font-weight: 600;
            border: none;
            padding: 12px;
            border-radius: 8px;
            cursor: pointer;
            font-size: 0.95rem;
            transition: opacity 0.15s;
        }}
        button.btn:hover {{
            opacity: 0.9;
        }}
    </style>
</head>
<body>
    <div class="card">
        <h1>Agent Inbox Pairing</h1>
        <p class="subtitle">Agent Inbox アプリのカメラでQRコードを読み取ってください</p>
        <div class="qr-wrapper">
            {svg_clean}
        </div>
        <div class="manual-section">
            <div class="field">
                <div class="field-label">Bridge URL</div>
                <div class="field-value">{host}</div>
            </div>
            <div class="field">
                <div class="field-label">Pair Token</div>
                <div class="field-value">{pair_token}</div>
            </div>
            <div class="field">
                <div class="field-label">Expires At</div>
                <div class="field-value">{expires_at}</div>
            </div>
        </div>
        <button class="btn" onclick="location.reload()">再読み込み（トークン再発行）</button>
    </div>
</body>
</html>"""
    return HTMLResponse(content=html)


@app.post("/api/v1/pair/create", response_model=PairCreateResponse)
def create_pair(request: Request):
    # B60: ペアリングトークンの発行は /pair ページと同じIP制限をかける。
    # 未認証の LAN 内ホストが自分でトークンを作って /pair/exchange で JWT を得る
    # （＝自己ペアリング）経路を塞ぐ。トークン自体は 256bit / 300秒 / 単回使用。
    client_ip = request.client.host if request.client else None
    if not is_allowed_pair_ip(client_ip):
        raise HTTPException(status_code=403, detail="Access restricted to Tailscale network and localhost")
    store = get_state_store()
    pair_token, expires_at = store.create_pair_token()
    host = os.environ.get("AGENT_INBOX_PUBLIC_HOST", socket.gethostname())
    qr_payload = json.dumps({"v": 1, "host": host, "token": pair_token})
    return PairCreateResponse(
        pair_token=pair_token,
        expires_at=expires_at,
        qr_payload=qr_payload,
    )


@app.post("/api/v1/pair/exchange", response_model=PairExchangeResponse)
def exchange_pair(req: PairExchangeRequest):
    store = get_state_store()
    if not store.consume_pair_token(req.pair_token):
        raise HTTPException(status_code=401, detail="Invalid, expired, or already used pair token")
    access_token, expires_at = store.generate_jwt(sub="mobile", device_name=req.device_name)
    return PairExchangeResponse(
        access_token=access_token,
        token_type="bearer",
        expires_at=expires_at,
    )


@app.get("/api/v1/threads", response_model=ThreadListResponse)
def list_threads(
    agent: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    workspace: Optional[str] = None,
    label: Optional[str] = None,
    unread_only: bool = False,
    pinned_only: bool = False,
    starred_only: bool = False,
    running_only: bool = False,
    has_note: bool = False,
    include_archived: bool = False,
    snoozed_only: bool = False,
    include_snoozed: bool = True,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    request: Request = None,
    _auth=Depends(authenticate_user),
):
    store = get_state_store()
    enabled = set(get_enabled_agents())
    overrides = store.get_all_thread_states()
    running_ids = ReplyDispatcher.running_thread_ids()

    # B125: フィルタ無し・アーカイブ込みの一覧（アプリの通常リフレッシュ）は
    # 各アダプタへ LIMIT を押し込み、1ページ分だけ読む。並び順は従来と同じ
    # (pinned, updated_at) 降順なので結果は全列挙経路と一致する。
    if _can_limit_thread_list(
        agent=agent,
        status=status,
        q=q,
        workspace=workspace,
        label=label,
        unread_only=unread_only,
        pinned_only=pinned_only,
        starred_only=starred_only,
        running_only=running_only,
        has_note=has_note,
        include_archived=include_archived,
        snoozed_only=snoozed_only,
        include_snoozed=include_snoozed,
        overrides=overrides,
    ):
        page = offset + limit
        # B127: まず時刻だけでページに残る行を絞り、その行だけ ThreadSummary を組み立てる。
        limited = _load_page_threads(enabled, page)
        items_all = [
            apply_state_override(t, overrides.get(t.id), running_ids=running_ids)
            for t in limited
        ]
        items_all.sort(key=lambda t: (1 if t.pinned else 0, parse_epoch(t.updated_at)), reverse=True)
        # 件数は各アダプタの COUNT（本文を読まない軽量経路）で数える。
        # フィルタ無し・アーカイブ込みなので、全件数＝count_threads() の合計と一致する。
        total = 0
        if "hermes" in enabled:
            total += HermesAdapter.count_threads()
        if "agy" in enabled:
            total += AgyAdapter.count_threads()
        if "opencode" in enabled:
            total += OpenCodeAdapter.count_threads()
        return _json_response(
            ThreadListResponse(
                items=items_all[offset : offset + limit],
                total=total,
                limit=limit,
                offset=offset,
            ),
            request,
        )

    raw_threads = _load_raw_threads(enabled)
    # 紐付け（B83）が全列挙経路で状態を書くので、オーバーレイは列挙後に読み直す
    overrides = store.get_all_thread_states()

    search_matches = None
    if q:
        # B153: q の一致判定は state 適用前のスレッドに実効メタ（状態で変わる
        # title/custom_title/note/labels だけ解決）を渡して行い、一致した行だけ
        # model_copy する。全件 is_running と全件コピーを廃止（意味は従来と同じ）。
        candidate_matches = search_thread_matches(
            raw_threads,
            q,
            enabled,
            meta_norm={
                t.id: _effective_search_meta(t, overrides.get(t.id))
                for t in raw_threads
            },
        )
        if candidate_matches.terms and candidate_matches.matched_ids is not None:
            matched_ids = candidate_matches.matched_ids
            raw_threads = [t for t in raw_threads if t.id in matched_ids]
            search_matches = candidate_matches

    threads = [
        apply_state_override(t, overrides.get(t.id), running_ids=running_ids)
        for t in raw_threads
    ]

    if agent:
        threads = [t for t in threads if t.agent == agent]
    if status:
        threads = [t for t in threads if t.status == status]
    if workspace:
        target_ws = workspace.strip().rstrip("/")
        threads = [t for t in threads if (t.workspace or "").strip().rstrip("/") == target_ws]
    if label:
        target_label = label.strip()
        threads = [t for t in threads if target_label in (t.labels or [])]
    if unread_only:
        threads = [t for t in threads if t.unread]
    if pinned_only:
        threads = [t for t in threads if t.pinned]
    if starred_only:
        threads = [t for t in threads if t.starred]
    if running_only:
        threads = [t for t in threads if t.status == "running"]
    if has_note:
        threads = [t for t in threads if bool((t.note or "").strip())]
    if not include_archived:
        threads = [t for t in threads if not t.archived]
    if snoozed_only:
        threads = [t for t in threads if _is_snoozed(t.snooze_until)]
    elif not include_snoozed:
        threads = [t for t in threads if not _is_snoozed(t.snooze_until)]

    threads.sort(key=lambda t: (1 if t.pinned else 0, parse_epoch(t.updated_at)), reverse=True)
    total = len(threads)
    items = threads[offset : offset + limit]
    if search_matches is not None:
        # B129: snippet（本文の抜粋）は返すページのぶんだけ組み立てる。
        items = apply_body_snippets(items, search_matches)
    # B153: 検索一覧（?q=）も LIMIT 押し込み経路・詳細と同じ _json_response を通す。
    # 以前はモデルを直接返していて FastAPI の再シリアライズと毎回の gzip 圧縮を
    # 払っていた（実DBコピー実測: ?q=the 12.6ms）。本文の内容は一切変えない。
    # request が無い直接呼び出し（単体テスト等）は従来どおりモデルを返す。
    response = ThreadListResponse(items=items, total=total, limit=limit, offset=offset)
    if request is None:
        return response
    return _json_response(response, request)


@app.get("/api/v1/threads/stale", response_model=StaleThreadsResponse)
def list_stale_threads(
    days: int = Query(default=30, ge=0, le=3650),
    exclude_pinned: bool = True,
    exclude_starred: bool = True,
    limit: int = Query(default=100, ge=1, le=500),
    _auth=Depends(authenticate_user),
):
    store = get_state_store()
    enabled = set(get_enabled_agents())
    raw_threads = _load_raw_threads(enabled)
    overrides = store.get_all_thread_states()

    cutoff = time.time() - (days * 86400)
    stale: list[ThreadSummary] = []
    for raw in raw_threads:
        t = apply_state_override(raw, overrides.get(raw.id))
        if t.archived or t.status == "running":
            continue
        if exclude_pinned and t.pinned:
            continue
        if exclude_starred and t.starred:
            continue
        if parse_epoch(t.updated_at) <= cutoff:
            stale.append(t)

    stale.sort(key=lambda t: parse_epoch(t.updated_at))
    return StaleThreadsResponse(
        days=days,
        exclude_pinned=exclude_pinned,
        exclude_starred=exclude_starred,
        total=len(stale),
        items=stale[:limit],
    )


@app.get("/api/v1/threads/{thread_id}", response_model=ThreadDetail)
def get_thread(thread_id: str, request: Request, _auth=Depends(authenticate_user)):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    state = get_state_store().get_thread_state(thread_id)
    summary = apply_state_override(summary, state)

    messages = _load_thread_messages(summary)

    return _json_response(
        ThreadDetail(**summary.model_dump(), messages=messages), request
    )


@app.get("/api/v1/threads/{thread_id}/messages", response_model=ThreadMessagesResponse)
def get_thread_messages(
    thread_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    include_thinking: bool = True,
    include_tools: bool = True,
    # B187: 内部通知は role=notification で返す（_retag_internal_notices）ので、
    # フィルタの列挙にも同じ値を入れる（入れないと応答に出た role を自分で 422 で拒否する）。
    role: Optional[
        Literal["user", "assistant", "tool", "system", "thinking", "notification"]
    ] = None,
    q: Optional[str] = None,
    order: Literal["asc", "desc"] = Query(default="asc"),
    _auth=Depends(authenticate_user),
):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")

    messages = _load_thread_messages(summary)

    if not include_thinking:
        messages = [m for m in messages if m.role != "thinking"]
    if not include_tools:
        messages = [m for m in messages if m.role != "tool"]
    if role is not None:
        messages = [m for m in messages if m.role == role]
    if q:
        terms = parse_query_terms(q)
        if terms:
            filtered_messages = []
            for m in messages:
                haystack = normalize_text(f"{m.content or ''} {m.tool_name or ''}")
                if all(term in haystack for term in terms):
                    filtered_messages.append(m)
            messages = filtered_messages
    if order == "desc":
        messages = list(reversed(messages))

    total = len(messages)
    items = messages[offset : offset + limit]
    has_more = (offset + len(items)) < total
    return _json_response(
        ThreadMessagesResponse(
            thread_id=thread_id,
            items=items,
            total=total,
            limit=limit,
            offset=offset,
            has_more=has_more,
        ),
        request,
    )


@app.get("/api/v1/threads/{thread_id}/context", response_model=ContextUsageResponse)
def get_thread_context(
    thread_id: str,
    _auth=Depends(authenticate_user),
):
    """スレッドのコンテキスト使用量（上限・現在値・累計・使用率）を返す。

    現在値は実測できるものだけを返し、推計値は used_tokens_source で明示する。
    未知モデルの上限や agy の使用量は null（推測で埋めない）。
    """
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    return build_context_usage(summary)


def _safe_export_filename(thread_id: str, title: str) -> str:
    raw = f"{thread_id}_{title or 'thread'}"
    cleaned = re.sub(r"[^0-9A-Za-z_\-\u3040-\u30ff\u4e00-\u9fff]+", "_", raw).strip("_")
    cleaned = cleaned[:80] or "thread"
    return f"{cleaned}.md"


def _format_thread_markdown(
    summary: ThreadSummary,
    messages: list,
    include_thinking: bool = False,
    include_tools: bool = False,
) -> tuple[str, int]:
    role_labels = {
        "user": "User",
        "assistant": "Assistant",
        "system": "System",
        "tool": "Tool",
        "thinking": "Thinking",
    }
    lines = [
        f"# {summary.title}",
        "",
        f"- **Thread ID**: `{summary.id}`",
        f"- **Agent**: `{summary.agent}`",
        f"- **Workspace**: `{summary.workspace}`",
        f"- **Updated At**: `{summary.updated_at}`",
        "",
        "---",
        "",
    ]
    exported_count = 0
    for msg in messages:
        if msg.role == "thinking" and not include_thinking:
            continue
        if msg.role == "tool" and not include_tools:
            continue
        label = role_labels.get(msg.role, msg.role.title())
        if msg.role == "tool" and msg.tool_name:
            label = f"Tool (`{msg.tool_name}`)"
        header = f"## {label}"
        if msg.timestamp:
            header += f" ({msg.timestamp})"
        lines.append(header)
        lines.append("")
        lines.append((msg.content or "").rstrip())
        lines.append("")
        exported_count += 1
    return "\n".join(lines).rstrip() + "\n", exported_count


@app.get("/api/v1/threads/{thread_id}/export", response_model=ThreadExportResponse)
def export_thread_markdown(
    thread_id: str,
    include_thinking: bool = False,
    include_tools: bool = False,
    _auth=Depends(authenticate_user),
):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    state = get_state_store().get_thread_state(thread_id)
    summary = apply_state_override(summary, state)

    # B186: 詳細/メッセージ一覧と同じ正準経路を通す。本文が空のメッセージ（ツール
    # 呼び出しラッパー等）を export だけが数えない・内部通知を role=user のまま
    # 出さない（B87 の件数一致契約）。実DB copy 実測: 同一スレッドで
    # detail messages=584 に対し export message_count=895（差分311は空本文）。
    messages = _load_thread_messages(summary)

    markdown, exported_count = _format_thread_markdown(
        summary,
        messages,
        include_thinking=include_thinking,
        include_tools=include_tools,
    )
    return ThreadExportResponse(
        thread_id=summary.id,
        filename=_safe_export_filename(summary.id, summary.title),
        markdown=markdown,
        message_count=exported_count,
    )


@app.patch("/api/v1/threads/{thread_id}/state", response_model=ThreadSummary)
def update_thread_state(
    thread_id: str,
    patch: ThreadStatePatch,
    _auth=Depends(authenticate_user),
):
    _validate_snooze_until(patch.snooze_until)
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    updated_state = get_state_store().update_thread_state(thread_id, patch)
    return apply_state_override(summary, updated_state)


@app.post(
    "/api/v1/threads/{thread_id}/reply",
    response_model=ThreadReplyResponse,
    status_code=202,
)
def reply_to_thread(
    thread_id: str,
    req: ThreadReplyRequest,
    _auth=Depends(authenticate_user),
):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    # スレッド状態（exec_policy 等）を反映してから dispatch する
    summary = apply_state_override(summary, get_state_store().get_thread_state(thread_id))
    message = (req.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="Reply message must not be empty")
    try:
        pid = RunQueue.dispatch_now(summary, message)
    except ThreadAlreadyRunningError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        # 起動失敗は 503（FileNotFoundError だけだと、実行権限の無いバイナリ等の
        # PermissionError が未処理の 500 に化けていた）
        raise HTTPException(status_code=503, detail=str(e))
    policy_info = ReplyDispatcher.last_policy_info(thread_id)
    return ThreadReplyResponse(
        thread_id=thread_id,
        status="accepted",
        pid=pid,
        queued_at=datetime.now(timezone.utc).isoformat(),
        exec_policy=policy_info.get("exec_policy", summary.exec_policy),
        requested_exec_policy=policy_info.get("requested_exec_policy", summary.exec_policy),
        policy_note=policy_info.get("policy_note"),
    )


@app.post("/api/v1/threads/{thread_id}/cancel", response_model=ThreadCancelResponse)
def cancel_thread(
    thread_id: str,
    _auth=Depends(authenticate_user),
):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    cancelled = ReplyDispatcher.cancel(summary)
    return ThreadCancelResponse(
        thread_id=thread_id,
        cancelled=cancelled,
        status="cancelled" if cancelled else "not_running",
    )


@app.get("/api/v1/threads/{thread_id}/queue", response_model=ThreadQueueResponse)
def get_thread_queue(
    thread_id: str,
    _auth=Depends(authenticate_user),
):
    """実行中キューの内容（積まれた順、position は1始まり）。"""
    if _find_thread(thread_id) is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    raw_items = RunQueue.items(thread_id)
    items = [ThreadQueueItem(**raw) for raw in raw_items]
    return ThreadQueueResponse(
        thread_id=thread_id,
        items=items,
        total=len(items),
        running=ReplyDispatcher.is_running(thread_id),
    )


@app.post(
    "/api/v1/threads/{thread_id}/queue",
    response_model=ThreadQueueAddResponse,
    status_code=202,
)
def enqueue_thread_message(
    thread_id: str,
    req: ThreadQueueAddRequest,
    _auth=Depends(authenticate_user),
):
    """実行中キューに次の指示を積む。実行中 run が無ければその場で dispatch する。

    多重 dispatch を防ぐため、実行中判定と spawn はスレッド単位ロックで直列化される。
    """
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    # 積む時点のポリシー/workspace を反映したスナップショットを保持する
    summary = apply_state_override(summary, get_state_store().get_thread_state(thread_id))
    message = (req.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="Queue message must not be empty")
    try:
        item = RunQueue.enqueue(summary, message)
        pid = RunQueue.pump(summary)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except sqlite3.Error as e:
        # B163: キューの永続化（sqlite）失敗は再試行可能な 503 で返す。
        raise HTTPException(status_code=503, detail=f"Failed to persist queue item: {e}")
    except OSError as e:
        # spawn 失敗は 503（PermissionError 等も FileNotFoundError と同じ扱い）
        raise HTTPException(status_code=503, detail=str(e))
    total = RunQueue.count(thread_id)
    # B73: pump は先頭から順に試すので、pid が返っても「今回積んだ項目」が走ったとは限らない
    # （前に残っていた項目が先に dispatch されることがある）。実際にキューから消えたかで判定する。
    still_queued = any(entry["id"] == item.id for entry in RunQueue.items(thread_id))
    status = "dispatched" if (pid is not None and not still_queued) else "queued"
    # B175: 即時 dispatch は /reply と同じ契約で実効ポリシー（agy/opencode の
    # standard→readonly 降格を含む）を返す。queued は dispatch 前なので要求値だけ。
    if status == "dispatched":
        policy_info = ReplyDispatcher.last_policy_info(thread_id)
        reported_exec = policy_info.get("exec_policy", summary.exec_policy)
        reported_requested = policy_info.get("requested_exec_policy", summary.exec_policy)
        reported_note = policy_info.get("policy_note")
    else:
        reported_exec = None
        reported_requested = summary.exec_policy
        reported_note = None
    return ThreadQueueAddResponse(
        thread_id=thread_id,
        item_id=item.id,
        status=status,
        pid=pid if status == "dispatched" else None,
        position=0 if status == "dispatched" else total,
        total=total,
        exec_policy=reported_exec,
        requested_exec_policy=reported_requested,
        policy_note=reported_note,
    )


@app.delete(
    "/api/v1/threads/{thread_id}/queue/{item_id}",
    response_model=ThreadQueueDeleteResponse,
)
def delete_thread_queue_item(
    thread_id: str,
    item_id: str,
    _auth=Depends(authenticate_user),
):
    """キューから1件取り消す（実行中 run や dispatch 済み項目には影響しない）。"""
    if _find_thread(thread_id) is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    try:
        removed = RunQueue.remove(thread_id, item_id)
    except sqlite3.Error as e:
        # B163: 永続行の削除に失敗。メモリ側は触っていないので項目は残る。
        raise HTTPException(status_code=503, detail=f"Failed to remove queued item: {e}")
    return ThreadQueueDeleteResponse(
        thread_id=thread_id,
        item_id=item_id,
        removed=removed,
        status="removed" if removed else "not_found",
        remaining=RunQueue.count(thread_id),
    )


@app.get("/api/v1/runs", response_model=ActiveRunsResponse)
def list_active_runs(
    tail: int = Query(default=1, ge=0, le=50),
    since: Optional[float] = Query(
        default=None,
        ge=0,
        description="epoch秒。この時刻より後に終了(finished_only=true)/開始した run だけを返す",
    ),
    finished_only: bool = Query(
        default=False,
        description="true なら実行中ではなく『直近終了した run』を返す（通知の差分取得用）",
    ),
    _auth=Depends(authenticate_user),
):
    """いま走っている全エージェント実行の一覧（ライブ進捗つき）。

    `finished_only=true` のときは既存の直近終了 run キャッシュを `since` で絞って返す。
    ポーリング間隔より短い run も、次回ポーリングで拾えるようになる（B51）。
    """
    if finished_only:
        rows = ReplyDispatcher.finished_runs(since=since, tail_lines=tail)
    else:
        rows = ReplyDispatcher.active_runs(tail_lines=tail, since=since)
    runs = [ThreadRunStatus(**r) for r in rows]
    return ActiveRunsResponse(runs=runs, total=len(runs))


@app.get("/api/v1/threads/{thread_id}/run", response_model=ThreadRunStatus)
def get_thread_run(
    thread_id: str,
    tail: int = Query(default=8, ge=0, le=200),
    _auth=Depends(authenticate_user),
):
    """実行中ジョブの経過時間とログ末尾を返す（未実行なら running=false）。"""
    info = ReplyDispatcher.run_status(thread_id, tail_lines=tail)
    if info is None:
        return ThreadRunStatus(thread_id=thread_id, running=False)
    return ThreadRunStatus(**info)


def _rewind_stop_timeout() -> float:
    """rewind が run の終了を待つ上限秒（テスト用に env で短縮できる）。"""
    raw = (os.environ.get("AGENT_INBOX_REWIND_WAIT_SEC") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return ReplyDispatcher.CANCEL_KILL_GRACE + 3.0


@app.post("/api/v1/threads/{thread_id}/rewind", response_model=ThreadRewindResponse)
def rewind_thread(
    thread_id: str,
    req: ThreadRewindRequest,
    _auth=Depends(authenticate_user),
):
    summary = _find_thread(thread_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Thread not found")
    if summary.agent != "hermes":
        raise HTTPException(
            status_code=400,
            detail="Rewind is currently supported for Hermes sessions only",
        )
    # B84: キューに項目が残っている間の rewind は fail-closed で拒否する。
    # 実行中 run の終了後に reaper が次のキュー項目を自動 dispatch するため、
    # wait_until_stopped() が待つ相手が「いま cancel した run」ではなく
    # 「積まれていた次の指示」にすり替わる。実測（修正前）: キュー1件で rewind が
    # 200 を 2.11 秒後に返し、走ったキュー項目のターンごと削除された（長い run なら
    # 8秒待たされた末に "still running" という誤った理由の 409）。キューは触らない。
    # B120: ここから先（cancel → 実終了待ち → 切り詰め）の間は、このスレッドの
    # 新規 dispatch を保留する。従来は count チェックが一発だけだったため、
    # 待ちの窓に積まれた項目を reaper が自動 dispatch し、その run のターンごと
    # 切り詰めていた（実測: 待ち中に積んだ1件が走り、rewind が 200 removed_count=3）。
    # /reply も同じ窓で spawn し得るので、dispatch_now 側も hold 中は 409 にする。
    # B154: 残件チェックと hold は dispatch と同じスレッドロック内で原子に行う
    # （ロック外で見ると pop 済み・spawn 中の dispatch を「キュー空・proc なし」と
    # 誤認し、切り詰め後にその run が書き込む）。
    if not RunQueue.hold_if_idle(thread_id):
        # B156: hold_if_idle は「キュー残あり」に加えて「既に別の rewind が実行中」も
        # False で返す。並行 rewind は cancel の2重実行（即 SIGKILL）と切り詰めの
        # 競合を招くため、理由を分けて 409 で拒否する。
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot rewind: another rewind is already in progress"
                if RunQueue.is_held(thread_id)
                else "Cannot rewind while queued instructions are pending; "
                "cancel the queued items first"
            ),
        )
    try:
        ReplyDispatcher.cancel(summary)
        # B79: cancel は「シグナルを送るだけ」なので（B71）、直後にセッションDBを切り詰めると
        # まだ生きている CLI がターン末尾のメッセージを書き戻す（実測: 200 removed_count=1 の
        # 1秒後に assistant メッセージが復活）。プロセスが実際に終了するまで待ち、猶予内に
        # 終わらなければ DB を触らず 409 で拒否する（fail-closed）。
        if not ReplyDispatcher.wait_until_stopped(thread_id, timeout=_rewind_stop_timeout()):
            raise HTTPException(
                status_code=409,
                detail="Thread is still running; retry after the run stops",
            )
        if RunQueue.count(thread_id) > 0:
            # 待ちの間に積まれた指示は「この rewind が対象にした run」の外側にある。
            # 切り詰めるとそのターンが消えるので、DB は触らず 409（キューはそのまま
            # finally 側で通常どおり続行させる＝静かに止めない）。
            raise HTTPException(
                status_code=409,
                detail=(
                    "Cannot rewind: instructions were queued while the run was stopping; "
                    "retry after they finish"
                ),
            )
        try:
            removed = HermesAdapter.rewind_to_message(
                summary.external_id,
                req.message_id,
                inclusive=req.inclusive,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except LookupError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except FileNotFoundError as e:
            raise HTTPException(status_code=503, detail=str(e))
    finally:
        RunQueue.release_dispatch(thread_id)
        # 保留中に積まれた項目 / 保留中に 409 になった /reply の代わりに積まれた項目を流す。
        # 走っている run があれば pump は何もしない。
        try:
            RunQueue.pump(summary)
        except Exception as exc:
            print(f"[rewind] queue resume failed on {thread_id}: {exc}", flush=True)
    return ThreadRewindResponse(
        thread_id=thread_id,
        message_id=req.message_id,
        removed_count=removed,
    )


@app.get("/api/v1/models", response_model=AgentModelsResponse)
def list_models(
    agent: str = Query(default="agy"),
    refresh: bool = Query(default=False),
    _auth=Depends(authenticate_user),
):
    if agent not in ("agy", "hermes", "opencode"):
        raise HTTPException(status_code=400, detail=f"Unsupported agent: {agent}")
    models = ModelCatalog.get_models(agent, force_refresh=refresh)
    return AgentModelsResponse(agent=agent, models=models)


@app.get("/api/v1/workspaces", response_model=WorkspaceListResponse)
def list_workspaces(_auth=Depends(authenticate_user)):
    return WorkspaceListResponse(workspaces=WorkspaceCatalog.list_workspaces())


@app.get("/api/v1/workspaces/browse", response_model=WorkspaceBrowseResponse)
def browse_workspaces(
    path: Optional[str] = Query(default=None),
    _auth=Depends(authenticate_user),
):
    try:
        return WorkspaceCatalog.browse(path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.post(
    "/api/v1/threads",
    response_model=ThreadCreateResponse,
    status_code=202,
)
def create_thread(
    req: ThreadCreateRequest,
    _auth=Depends(authenticate_user),
):
    prompt = (req.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt must not be empty")
    try:
        pid = ReplyDispatcher.create_session(
            req.agent,
            prompt,
            req.workspace,
            req.model,
            context_length=req.context_length,
            reasoning_effort=req.reasoning_effort,
            exec_policy=req.exec_policy,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OSError as e:
        # spawn 失敗は 503（PermissionError 等も FileNotFoundError と同じ扱い）
        raise HTTPException(status_code=503, detail=str(e))
    _remember_default_agent(req.agent)
    if req.exec_policy != "yolo":
        # 新規スレッドIDは起動直後は未確定なので、最初の一覧取得時に紐付ける。
        # B92: 「作成前に既に存在した直近スレッド」のIDを一緒に保存し、新規スレッドが
        # 一覧に現れる前の取得で無関係なスレッドへ誤って紐付けないようにする。
        try:
            known_recent = ReplyDispatcher.created_run_known_recent_ids(pid)
        except Exception:
            known_recent = None
        try:
            get_state_store().add_pending_exec_policy(
                req.agent,
                req.workspace or "",
                req.exec_policy,
                known_recent,
                run_pid=pid,
                prompt=prompt,
            )
        except Exception as e:
            # B162: pending を保存できないまま走らせると、指定した readonly/standard が
            # 抜け落ちて既定 yolo のスレッドが残る（fail-open）。run を止めて 503。
            ReplyDispatcher.abort_created_run(pid)
            raise HTTPException(
                status_code=503, detail=f"Failed to persist exec policy: {e}"
            )
    policy_info = ReplyDispatcher.last_create_policy_info(pid)
    return ThreadCreateResponse(
        agent=req.agent,
        status="accepted",
        pid=pid,
        queued_at=datetime.now(timezone.utc).isoformat(),
        exec_policy=policy_info.get("exec_policy", req.exec_policy),
        requested_exec_policy=policy_info.get("requested_exec_policy", req.exec_policy),
        policy_note=policy_info.get("policy_note"),
    )
@app.post("/api/v1/uploads", response_model=UploadResponse)
async def upload_file(
    request: Request,
    x_filename: Optional[str] = Header(default=None, alias="X-Filename"),
    _auth=Depends(authenticate_user),
):
    content_type = request.headers.get("content-type", "application/octet-stream")
    try:
        # B182: 上限を超える本文は全体をバッファせずに読むのを止める
        data = await read_upload_body(request)
        saved = save_uploaded_bytes(
            data=data,
            filename=x_filename,
            mime_type=content_type,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OverflowError as e:
        raise HTTPException(status_code=413, detail=str(e))
    return UploadResponse(**saved)


@app.get("/api/v1/uploads", response_model=UploadListResponse)
def list_uploads(_auth=Depends(authenticate_user)):
    raw_items = list_uploaded_files()
    items = [UploadItem(**item) for item in raw_items]
    total_bytes = sum(item.size for item in items)
    return UploadListResponse(
        items=items,
        total_count=len(items),
        total_bytes=total_bytes,
    )


@app.get("/api/v1/uploads/{filename}")
def get_uploaded_file(
    filename: str,
    _auth=Depends(authenticate_user),
):
    try:
        file_path = resolve_uploaded_file(filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return FileResponse(path=str(file_path), filename=file_path.name)


@app.delete("/api/v1/uploads/{filename}", response_model=UploadDeleteResponse)
def remove_uploaded_file(
    filename: str,
    _auth=Depends(authenticate_user),
):
    try:
        deleted = delete_uploaded_file(filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return UploadDeleteResponse(**deleted)


@app.post("/api/v1/uploads/cleanup", response_model=UploadCleanupResponse)
def cleanup_uploads(
    older_than_days: int = Query(default=30, ge=0, le=3650),
    dry_run: bool = False,
    _auth=Depends(authenticate_user),
):
    try:
        result = cleanup_uploaded_files(older_than_days=older_than_days, dry_run=dry_run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return UploadCleanupResponse(**result)


@app.get("/api/v1/preferences", response_model=UserPreferencesResponse)
def get_preferences(_auth=Depends(authenticate_user)):
    stored = get_state_store().get_preferences()
    if not stored:
        return UserPreferencesResponse()
    return UserPreferencesResponse.model_validate(stored)


@app.put("/api/v1/preferences", response_model=UserPreferencesResponse)
def put_preferences(
    prefs: UserPreferences,
    _auth=Depends(authenticate_user),
):
    saved = get_state_store().save_preferences(prefs.model_dump())
    return UserPreferencesResponse.model_validate(saved)


@app.post("/api/v1/threads/bulk-state", response_model=BulkThreadStateResponse)
def bulk_update_thread_state(
    req: BulkThreadStateRequest,
    _auth=Depends(authenticate_user),
):
    _validate_snooze_until(req.patch.snooze_until)
    store = get_state_store()
    thread_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in req.thread_ids:
        tid = (raw_id or "").strip()
        if not tid or tid in seen:
            continue
        seen.add(tid)
        thread_ids.append(tid)

    # B81: 従来は id ごとに _find_thread() を呼んでいたが、_find_thread() は
    # そのたびにエージェントの全スレッドを列挙する（実DB 2312件で実測 約47ms/件）。
    # 一括更新で N 件渡すと N 回フルスキャンになり、20件で約1秒かかっていた。
    # リクエストに現れる接頭辞のエージェントだけを1回ずつ列挙し、判定は集合で行う。
    prefixes = {tid.split(":", 1)[0] for tid in thread_ids}
    existing_threads: dict[str, ThreadSummary] = {}
    if "hermes" in prefixes:
        existing_threads.update({t.id: t for t in HermesAdapter.get_threads()})
    if "agy" in prefixes:
        existing_threads.update({t.id: t for t in AgyAdapter.get_threads()})
    if "opencode" in prefixes:
        existing_threads.update({t.id: t for t in OpenCodeAdapter.get_threads()})
    existing = set(existing_threads)

    # B85: 一括状態更新も thread_states に「状態行」を作る。ここで pending な exec_policy を
    # 先に解決しないと、作成時に要求した readonly/standard が既定の yolo の状態行に潰され、
    # 以後 pending の候補条件（状態行がまだ無い）を満たさず永久に適用されない
    # （実測: bulk-state(既読) 直後の詳細 exec_policy=yolo / 返信 argv に --yolo）。
    # B165: 候補は「リクエストに含まれるID」ではなく、そのエージェントの全スレッドを渡す。
    # 部分集合だけを渡すと、正しい作成スレッド Y（要求に含まれない・より新しい）を無視して
    # 要求に含まれる無関係な新規スレッド X が max(updated_at) で勝ち、readonly を吸い取る
    # （一覧取得の正準経路 `_load_raw_threads` と結果が食い違う）。全スレッドは上の
    # `existing_threads` を組む時点で既に取得済みなので追加コストはない。
    # また作成 run の対応付け（B90）を先に進めておき、pid→スレッドで直接束縛できるようにする。
    if existing_threads:
        all_threads = list(existing_threads.values())
        try:
            ReplyDispatcher.bind_created_runs(all_threads)
        except Exception:
            pass
        try:
            _bind_pending_exec_policies(store, all_threads)
        except Exception:
            # 紐付け失敗で一括更新そのものを壊さない
            pass

    updated_ids: list[str] = []
    not_found_ids: list[str] = []
    for tid in thread_ids:
        if tid not in existing:
            not_found_ids.append(tid)
            continue
        store.update_thread_state(tid, req.patch)
        updated_ids.append(tid)
    return BulkThreadStateResponse(
        updated_ids=updated_ids,
        not_found_ids=not_found_ids,
        updated_count=len(updated_ids),
    )


@app.post("/api/v1/search/rebuild", response_model=SearchIndexRebuildResponse)
def rebuild_search_index(_auth=Depends(authenticate_user)):
    result = get_agy_search_index().rebuild()
    return SearchIndexRebuildResponse(**result)


@app.get("/api/v1/labels", response_model=LabelListResponse)
def list_labels(include_archived: bool = False, _auth=Depends(authenticate_user)):
    store = get_state_store()
    enabled = set(get_enabled_agents())
    # ラベルは `thread_states` のオーバーレイにしか無いので、ThreadSummary を
    # 組み立てずに「存在するスレッドの id + archived フラグ」だけを使う（stats と同じ軽量経路）。
    overrides = store.get_all_thread_states()
    counts: dict[str, int] = {}
    for row in _load_thread_flags(enabled):
        state = overrides.get(row["id"])
        if state is None:
            # B134: ラベルは `thread_states` のオーバーレイにしか無いので、
            # 状態行の無いスレッド（実DBで 2406/2763）は数えても 0 件。
            # `_effective_flag`/`labels` の解決を丸ごと省く。
            continue
        if not include_archived and _effective_flag(state, "archived", row["archived"]):
            continue
        labels = state.get("labels") or []
        if not isinstance(labels, list):
            continue
        for lbl in labels:
            cleaned = (lbl or "").strip()
            if cleaned:
                counts[cleaned] = counts.get(cleaned, 0) + 1
    items = [
        LabelStat(name=name, count=count)
        for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return LabelListResponse(labels=items)


@app.post("/api/v1/labels/rename", response_model=LabelRenameResponse)
def rename_label(req: LabelRenameRequest, _auth=Depends(authenticate_user)):
    old_name = (req.old_name or "").strip()
    new_name = (req.new_name or "").strip()
    if not old_name or not new_name:
        raise HTTPException(status_code=422, detail="old_name and new_name must not be empty")
    if old_name == new_name:
        raise HTTPException(status_code=422, detail="old_name and new_name must be different")
    store = get_state_store()
    updated_count = store.rename_label(old_name, new_name)
    return LabelRenameResponse(
        old_name=old_name,
        new_name=new_name,
        updated_count=updated_count,
    )


@app.delete("/api/v1/labels/{label}", response_model=LabelDeleteResponse)
def delete_label(label: str, _auth=Depends(authenticate_user)):
    cleaned = (label or "").strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="label must not be empty")
    store = get_state_store()
    updated_count = store.delete_label(cleaned)
    return LabelDeleteResponse(
        name=cleaned,
        updated_count=updated_count,
    )


@app.get("/api/v1/stats", response_model=ThreadStatsResponse)
def get_thread_stats(_auth=Depends(authenticate_user)):
    store = get_state_store()
    enabled = set(get_enabled_agents())
    # 件数だけが目的なので、ThreadSummary（タイトル/スニペット/メッセージ件数）は
    # 組み立てない軽量経路を使う。数え方は apply_state_override() と同じ優先順位:
    # 「state の値が None でなければそれ、無ければアダプタの生値」。
    overrides = store.get_all_thread_states()
    # B134: 実行中判定は 2763 行ぶん `is_running()` を呼ばずに、run を持ち得る
    # スレッド（_active_procs/_adopted のキー）だけを1回で解決する。
    # 終了した adopted run の記録・掃除は is_running() 側の副作用として残る。
    running_ids = ReplyDispatcher.running_thread_ids()

    total = 0
    active = 0
    archived = 0
    unread = 0
    pinned = 0
    starred = 0
    running = 0
    snoozed = 0
    by_agent: dict[str, int] = {}

    for row in _load_thread_flags(enabled):
        thread_id = row["id"]
        state = overrides.get(thread_id)
        total += 1
        by_agent[row["agent"]] = by_agent.get(row["agent"], 0) + 1
        if state is None:
            # B134: 状態行の無いスレッド（実DBで 2406/2763）は上書きが起きないので、
            # `_effective_flag()` を経由せず生値をそのまま数える（1行あたりの
            # 関数呼び出しを最大7回減らす）。
            if row["archived"]:
                archived += 1
                continue
            active += 1
            if row["unread"]:
                unread += 1
            if row["starred"]:
                starred += 1
            if row["status"] == "running" or thread_id in running_ids:
                running += 1
            continue
        if _effective_flag(state, "archived", row["archived"]):
            archived += 1
            continue
        active += 1
        if _effective_flag(state, "unread", row["unread"]):
            unread += 1
        if _effective_flag(state, "pinned", False):
            pinned += 1
        if _effective_flag(state, "starred", row["starred"]):
            starred += 1
        if row["status"] == "running" or thread_id in running_ids:
            running += 1
        snooze_until = state.get("snooze_until")
        if _is_snoozed(snooze_until if isinstance(snooze_until, str) else None):
            snoozed += 1

    return ThreadStatsResponse(
        total=total,
        active=active,
        archived=archived,
        unread=unread,
        pinned=pinned,
        starred=starred,
        running=running,
        snoozed=snoozed,
        by_agent=by_agent,
    )


@app.get("/api/v1/backup/export", response_model=StateBackupPayload)
def export_state_backup(_auth=Depends(authenticate_user)):
    data = get_state_store().export_state_backup()
    prefs = UserPreferences.model_validate(data["preferences"]) if data.get("preferences") else None
    thread_states = {
        tid: ThreadStateBackupItem.model_validate(state)
        for tid, state in data.get("thread_states", {}).items()
    }
    return StateBackupPayload(
        version=data.get("version", 1),
        exported_at=data.get("exported_at"),
        preferences=prefs,
        thread_states=thread_states,
    )


@app.post("/api/v1/backup/import", response_model=StateBackupImportResponse)
def import_state_backup(
    req: StateBackupImportRequest,
    _auth=Depends(authenticate_user),
):
    for item in req.thread_states.values():
        _validate_snooze_until(item.snooze_until)
    result = get_state_store().import_state_backup(
        thread_states={tid: item.model_dump() for tid, item in req.thread_states.items()},
        preferences=req.preferences.model_dump() if req.preferences is not None else None,
        mode=req.mode,
    )
    return StateBackupImportResponse(**result)


@app.get("/api/v1/devices", response_model=DeviceListResponse)
def list_devices(include_revoked: bool = False, auth=Depends(authenticate_user)):
    store = get_state_store()
    # B63: 一覧を返す前に未使用の古い端末を失効させる（実使用端末は last_seen が進むので残る）
    try:
        store.auto_prune_devices()
    except Exception as exc:
        print(f"[devices] auto prune failed: {exc}", flush=True)
    current_jti = auth.get("jti") if isinstance(auth, dict) else None
    raw_devices = store.list_devices(include_revoked=include_revoked)
    items = [
        DeviceInfo(
            **d,
            is_current=bool(current_jti and d["device_id"] == current_jti),
        )
        for d in raw_devices
    ]
    return DeviceListResponse(items=items, total=len(items))


@app.post("/api/v1/devices/prune", response_model=DevicePruneResponse)
def prune_devices(
    max_age_days: float = Query(default=7.0, ge=0.0, le=3650.0),
    dry_run: bool = True,
    _auth=Depends(authenticate_user),
):
    # B63: 手動実行用。既定は dry_run=true（候補の確認だけ）。
    store = get_state_store()
    result = store.auto_prune_devices(max_age_days=max_age_days, dry_run=dry_run)
    return DevicePruneResponse(**result)


@app.delete("/api/v1/devices/{device_id}", response_model=DeviceRevokeResponse)
def revoke_device(device_id: str, _auth=Depends(authenticate_user)):
    store = get_state_store()
    result = store.revoke_device(device_id)
    if not result:
        raise HTTPException(status_code=404, detail="Device not found")
    return DeviceRevokeResponse(**result)
