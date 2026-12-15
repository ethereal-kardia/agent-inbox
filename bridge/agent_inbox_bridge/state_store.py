import os
import json
import sqlite3
import secrets
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
import jwt
from .models import ThreadStatePatch

EXEC_POLICIES = ("yolo", "standard", "readonly")
DEFAULT_EXEC_POLICY = "yolo"

# --- B133: thread_states のオーバーレイを DB 版つきでメモ化する ---------------------
# アプリは20秒ごとに `/threads?limit=150` `/stats` `/labels` を叩く。3つとも冒頭で
# `get_all_thread_states()`（357行を読み捨て・json.loads 357回・dict 構築）を払っており、
# 実DBでは 1リクエストあたり p50 1.20ms（in-process 実測）＝1リフレッシュで約 3.6ms。
# DB が1バイトも変わっていない20秒周期のポーリングでも同じだけ払っていた。
# adapters.py の B128/B130/B132 と同じ考え方で、SQL の結果を「DB と WAL の版」を
# キーにプロセス内へ保持する。版はクエリを投げる**前**に読む（後から書き込みが入った
# 場合は次回ミスして読み直す＝安全側）。
# 値は state_store の外へ渡す時にトップレベルの dict をコピーする（呼び出し側が
# キーを足しても内部キャッシュを壊さない）。内側の値 dict は共有なので変更禁止。
_STATES_CACHE_LOCK = threading.Lock()
_STATES_CACHE: dict[str, tuple] = {}


def _file_version(db_path: str) -> tuple:
    """DB と WAL の (inode, mtime_ns, size)。他プロセスの書き込みを検出する版番号。

    WAL モードの DB は1接続ごとに 0 バイトの `-wal` を作って最後の接続で消す
    （StateStore は1リクエストごとに接続を開閉する）。その増減を版の変化と
    取り違えると毎リクエストでキャッシュが落ちる（実測: /stats を直叩きした時の
    26/27 回がミス）ので、0 バイトの WAL は「無い」と同じに扱う。
    実際の書き込みは WAL にフレームが追記され size>0 になるか、checkpoint で
    DB 本体の mtime/size が変わるので、どちらかで必ず検出できる。
    """
    version = []
    for path in (db_path, f"{db_path}-wal"):
        try:
            st = os.stat(path)
        except OSError:
            version.append(None)
            continue
        if path.endswith("-wal") and st.st_size == 0:
            version.append(None)
            continue
        version.append((st.st_ino, st.st_mtime_ns, st.st_size))
    return tuple(version)


def clear_thread_states_cache() -> None:
    """オーバーレイのメモ化を捨てる（DB差し替え・テスト用）。"""
    with _STATES_CACHE_LOCK:
        _STATES_CACHE.clear()


# --- B140: validate_jwt の固定費（config と paired_devices の SELECT + 新規接続）-------
# 認証付きリクエストはすべて validate_jwt を通る。実DBコピーでの実測（2026-12-15）:
# 1回 0.33ms のうち jwt_secret の SELECT（新規接続込み）0.13ms と paired_devices の
# SELECT 0.12ms。DB が変わっていない間は同じ値なので、B133 のオーバーレイと同じ
# 「DB/WAL の版（inode, mtime_ns, size）」をキーにプロセス内へ保持する。
# 失効・last_seen 更新・jwt_secret 変更は DB か WAL の版を変えるので、次のリクエストで
# 必ずミスして読み直す（＝失効はキャッシュを経由しても即時に効く）。
# 版はクエリの**前**に読む（読み取り中に書き込みが入った場合も次回ミスする側に倒れる）。
_AUTH_CACHE_LOCK = threading.Lock()
_SECRET_CACHE: dict[str, tuple] = {}          # db_path -> (version, secret)
_DEVICE_CACHE: dict[tuple, tuple] = {}        # (db_path, jti) -> (version, row)
_AUTH_CACHE_MAX = 512


def clear_auth_cache() -> None:
    """認証用のメモ化を捨てる（テスト・DB差し替え用）。"""
    with _AUTH_CACHE_LOCK:
        _SECRET_CACHE.clear()
        _DEVICE_CACHE.clear()


def _parse_labels_json(labels_json) -> list[str] | None:
    """thread_states.labels_json を安全に list[str] へ読む。

    壊れた1行（非JSON・JSONの非リスト・非文字列要素）で
    get_all_thread_states() / get_thread_state() 全体が例外になると、
    GET /threads や /stats・/backup/export まで端末全体が 500 になる。
    読めない値は「ラベル無し（None）」として扱い、文字列要素だけを残す。
    """
    if not labels_json:
        return None
    try:
        parsed = json.loads(labels_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list):
        return None
    return [item for item in parsed if isinstance(item, str)]


def _normalize_exec_policy(value) -> str:
    """保存済みの exec_policy 値を正規化する。

    未指定（None / 空文字）は既定どおり yolo（既存挙動を壊さない）。
    未知の値（タイポ・破損行・別バージョンが書いた未知のポリシー名）は
    fail-closed で readonly に倒す: yolo に丸めると、意図しない全権限実行に化ける
    （実測: 状態行に `read_only` を入れると API は `yolo` を返し dispatch argv が
    `--yolo` になっていた）。
    """
    if value is None:
        return DEFAULT_EXEC_POLICY
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if not cleaned:
            return DEFAULT_EXEC_POLICY
        if cleaned in EXEC_POLICIES:
            return cleaned
    # 解釈できない値は最小権限（readonly）へ
    return "readonly"

def default_state_db_path() -> str:
    env_path = os.environ.get("AGENT_INBOX_STATE_DB")
    if env_path:
        return os.path.expanduser(env_path)
    legacy_path = Path(__file__).resolve().parent.parent / "bridge_state.db"
    if legacy_path.exists():
        return str(legacy_path)
    return str(Path.home() / ".local" / "share" / "agent-inbox" / "bridge_state.db")


def repo_state_db_path() -> Path:
    """リポジトリ内の本番DB（テストが絶対に触ってはいけないパス）。"""
    return Path(__file__).resolve().parent.parent / "bridge_state.db"


def running_under_pytest() -> bool:
    """このプロセスが pytest 配下か（テスト用の安全弁の判定に使う）。"""
    return "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules


class ProductionStateDbInTestsError(RuntimeError):
    """pytest 配下で本番DB（bridge/bridge_state.db）を開こうとした時のエラー。"""


# --- B135: スキーマ初期化を DB ファイルごとに1回だけにする -------------------
# StateStore() はリクエストごとに作られ（認証・ハンドラ・pending 判定で2〜3回）、
# そのたびに CREATE TABLE IF NOT EXISTS ×7＋PRAGMA/ALTER 判定＋jwt_secret 参照を
# 走らせていた（実測 1回 0.30ms）。結果は同じなので、DB ファイルの (dev, ino) を
# キーに「このプロセスで初期化済みか」だけ覚えて2回目以降を省く。
# ファイルが作り直されると inode が変わる → 初期化し直す（新規DB・削除後の再作成）。
_SCHEMA_INIT_LOCK = threading.Lock()
_SCHEMA_INITIALIZED: set = set()


def _schema_state_key(db_path: str):
    """スキーマ初期化のキャッシュキー（ファイルの同一性）。未作成なら None。"""
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    return (os.path.realpath(db_path), st.st_dev, st.st_ino)


class StateStore:
    def __init__(self, db_path: str = None):
        if db_path is None:
            db_path = default_state_db_path()
        # テストが本番DBへ書くのを型で止める（実測 2026-12-14: env を設定しない
        # テストが 35 ファイルあり、pytest を1回流すたびに paired_devices が増えて
        # 240行中 227行が test-device/Android、finished_run_history の 20行が
        # pytest の tmp ログを指していた）。env を設定し忘れたテストは
        # ここで即座に落ちる（黙って本番DBを汚さない）。
        if running_under_pytest():
            try:
                resolved = Path(db_path).expanduser().resolve()
            except OSError:
                resolved = Path(db_path)
            if resolved == repo_state_db_path():
                raise ProductionStateDbInTestsError(
                    "refusing to open the production state DB under pytest: "
                    f"{db_path} (set AGENT_INBOX_STATE_DB to a temp path)"
                )
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        with _SCHEMA_INIT_LOCK:
            schema_key = _schema_state_key(db_path)
            if schema_key is not None and schema_key in _SCHEMA_INITIALIZED:
                return
            self._initialize_schema()
            new_key = _schema_state_key(db_path)
            if new_key is not None:
                _SCHEMA_INITIALIZED.add(new_key)

    def _initialize_schema(self) -> None:
        """テーブル・列・jwt_secret をこの DB ファイルに1回だけ作る（B135）。"""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS config (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS pair_tokens (
                    token TEXT PRIMARY KEY,
                    expires_at REAL NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS paired_devices (
                    device_id TEXT PRIMARY KEY,
                    device_name TEXT NOT NULL,
                    sub TEXT NOT NULL DEFAULT 'mobile',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_seen_at REAL,
                    revoked_at REAL
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS thread_states (
                    thread_id TEXT PRIMARY KEY,
                    unread INTEGER,
                    starred INTEGER,
                    archived INTEGER,
                    labels_json TEXT,
                    updated_at REAL,
                    pinned INTEGER,
                    custom_title TEXT,
                    note TEXT,
                    snooze_until TEXT,
                    exec_policy TEXT
                )
            ''')
            cols = {row[1] for row in conn.execute("PRAGMA table_info(thread_states)").fetchall()}
            if "pinned" not in cols:
                conn.execute("ALTER TABLE thread_states ADD COLUMN pinned INTEGER")
            if "custom_title" not in cols:
                conn.execute("ALTER TABLE thread_states ADD COLUMN custom_title TEXT")
            if "note" not in cols:
                conn.execute("ALTER TABLE thread_states ADD COLUMN note TEXT")
            if "snooze_until" not in cols:
                conn.execute("ALTER TABLE thread_states ADD COLUMN snooze_until TEXT")
            if "exec_policy" not in cols:
                # 既存DBの自動マイグレーション（NULL は yolo 扱い）
                conn.execute("ALTER TABLE thread_states ADD COLUMN exec_policy TEXT")
            # B55: 実行中キューの永続化（bridge 再起動を跨いで残す）
            conn.execute('''
                CREATE TABLE IF NOT EXISTS run_queue (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    thread_json TEXT NOT NULL,
                    dispatched INTEGER NOT NULL DEFAULT 0
                )
            ''')
            rq_cols = {row[1] for row in conn.execute("PRAGMA table_info(run_queue)").fetchall()}
            if "dispatched" not in rq_cols:
                # B195: dispatch 済みの目印。永続行の削除に失敗しても再起動で再実行しない
                conn.execute(
                    "ALTER TABLE run_queue ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_run_queue_thread ON run_queue (thread_id, created_at)"
            )
            # B55: 実行中 run の pid。再起動後に生存確認して二重 dispatch を防ぐ
            conn.execute('''
                CREATE TABLE IF NOT EXISTS active_runs (
                    thread_id TEXT PRIMARY KEY,
                    pid INTEGER NOT NULL,
                    started_at REAL NOT NULL,
                    agent TEXT,
                    log_path TEXT,
                    cwd TEXT,
                    start_ticks INTEGER
                )
            ''')
            # B74: 再起動を跨いだ(adopted) run の終了を通知として残すため、
            # 実行中 run の agent / log_path / cwd も持つ（既存DBは自動マイグレーション）
            ar_cols = {row[1] for row in conn.execute("PRAGMA table_info(active_runs)").fetchall()}
            for col in ("agent", "log_path", "cwd"):
                if col not in ar_cols:
                    conn.execute(f"ALTER TABLE active_runs ADD COLUMN {col} TEXT")
            # B111: 作成 run（POST /threads の初回プロンプト）は対応付く前はスレッドIDが
            # 無いため `created:<pid>` の仮IDで永続化する。再起動後に「どのセッションを
            # 作ろうとしていたか」を照合するため、CLIへ渡した一時クエリファイルを控える。
            if "query_file" not in ar_cols:
                conn.execute("ALTER TABLE active_runs ADD COLUMN query_file TEXT")
            # B82: pid 再利用を検出するためのプロセス起動時刻（/proc/<pid>/stat の starttime）。
            # pid だけでは「再起動前の run」と「その pid を再利用した別プロセス」を区別できない。
            if "start_ticks" not in ar_cols:
                conn.execute("ALTER TABLE active_runs ADD COLUMN start_ticks INTEGER")
            # B68: 直近終了した run（スレッドごとに1行）。
            # メモリ上の _last_runs だけだと bridge 再起動で完了通知の根拠が消え、
            # 再起動前に終わった run が永久に通知されないため sqlite に残す。
            conn.execute('''
                CREATE TABLE IF NOT EXISTS finished_runs (
                    thread_id TEXT PRIMARY KEY,
                    agent TEXT,
                    pid INTEGER,
                    started_at REAL,
                    finished_at REAL NOT NULL,
                    exit_code INTEGER,
                    log_path TEXT,
                    cwd TEXT
                )
            ''')
            # B70: 終了 run の履歴（同一スレッドで複数）。finished_runs は
            # スレッドごと1行（最新のみ）なので、キューで同じスレッドを連続実行すると
            # 中間の完了が通知対象から落ちていた。履歴は通知の差分取得専用。
            conn.execute('''
                CREATE TABLE IF NOT EXISTS finished_run_history (
                    thread_id TEXT NOT NULL,
                    finished_at REAL NOT NULL,
                    agent TEXT,
                    pid INTEGER,
                    started_at REAL,
                    exit_code INTEGER,
                    log_path TEXT,
                    cwd TEXT,
                    PRIMARY KEY (thread_id, finished_at)
                )
            ''')
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_finished_history_time "
                "ON finished_run_history (finished_at)"
            )
            # Ensure jwt_secret exists
            cursor = conn.execute("SELECT value FROM config WHERE key = 'jwt_secret'")
            if not cursor.fetchone():
                secret = secrets.token_urlsafe(48)
                conn.execute("INSERT INTO config (key, value) VALUES ('jwt_secret', ?)", (secret,))

    def create_pair_token(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        expires_ts = time.time() + 300
        expires_iso = datetime.fromtimestamp(expires_ts, tz=timezone.utc).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO pair_tokens (token, expires_at) VALUES (?, ?)",
                (token, expires_ts)
            )
            # B179: 発行のたびに使い終わった/失効した行を掃除する（行が増え続けない）
            conn.execute(
                "DELETE FROM pair_tokens WHERE used = 1 OR expires_at <= ?",
                (time.time(),)
            )
        return (token, expires_iso)

    def purge_pair_tokens(self, now: float | None = None) -> int:
        """使い終わった（used=1）・失効した（expires_at <= now）pair_token を削除する（B179）。

        consume_pair_token は「used=0 かつ expires_at > now」しか受け付けないので、
        これらはもう認証に使えない死んだ行。実DBでは 982 行 / 有効 0 行まで溜まっていた。
        """
        cutoff = time.time() if now is None else float(now)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM pair_tokens WHERE used = 1 OR expires_at <= ?",
                (cutoff,),
            )
            return cursor.rowcount

    def consume_pair_token(self, token: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE pair_tokens SET used=1 WHERE token=? AND used=0 AND expires_at > ?",
                (token, time.time())
            )
            return cursor.rowcount == 1

    def generate_jwt(self, sub: str = "mobile", device_name: str = "Android") -> tuple[str, str]:
        secret = self._get_config_value("jwt_secret")
        now = time.time()
        exp = int(now) + 365 * 24 * 3600
        device_id = secrets.token_urlsafe(16)
        payload = {
            "sub": sub,
            "device": device_name,
            "jti": device_id,
            "exp": exp,
        }
        token = jwt.encode(payload, secret, algorithm="HS256")
        expires_at = datetime.fromtimestamp(exp, tz=timezone.utc).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO paired_devices (device_id, device_name, sub, created_at, expires_at, last_seen_at, revoked_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (device_id, device_name, sub, now, float(exp), now),
            )
        return (token, expires_at)

    def validate_jwt(self, token: str) -> dict:
        cache_key = os.path.abspath(os.path.expanduser(self.db_path))
        # B140: 版はクエリの**前**に読む（後から書き込みが入った場合は次回ミスする）
        version = _file_version(cache_key)
        secret = self._cached_jwt_secret(cache_key, version)
        try:
            payload = jwt.decode(token, secret, algorithms=["HS256"])
        except Exception:
            return None
        jti = payload.get("jti")
        if jti:
            now = time.time()
            row_key = (cache_key, jti)
            with _AUTH_CACHE_LOCK:
                cached = _DEVICE_CACHE.get(row_key)
            if cached is not None and cached[0] == version:
                row = cached[1]
            else:
                with sqlite3.connect(self.db_path) as conn:
                    row = conn.execute(
                        "SELECT revoked_at, last_seen_at, created_at FROM paired_devices WHERE device_id = ?",
                        (jti,),
                    ).fetchone()
                with _AUTH_CACHE_LOCK:
                    if len(_DEVICE_CACHE) >= _AUTH_CACHE_MAX:
                        _DEVICE_CACHE.clear()
                    _DEVICE_CACHE[row_key] = (version, row)
            if not row or row[0] is not None:
                return None
            last_seen, created_at = row[1], row[2]
            # B63: 初回認証は必ず記録する（未使用端末の自動失効が実使用端末を巻き込まないように）。
            # 2回目以降は書き込みを抑えるため60秒間隔。
            first_use = last_seen is None or (created_at is not None and last_seen <= created_at)
            if first_use or (last_seen is not None and now - last_seen >= 60):
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute(
                        "UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?",
                        (now, jti),
                    )
                # 書いた内容をキャッシュに残さない（次の判定は読み直す）
                with _AUTH_CACHE_LOCK:
                    _DEVICE_CACHE.pop(row_key, None)
        return payload

    def _cached_jwt_secret(self, cache_key: str, version: tuple) -> str:
        """jwt_secret を DB の版つきでキャッシュする（B140）。"""
        with _AUTH_CACHE_LOCK:
            hit = _SECRET_CACHE.get(cache_key)
        if hit is not None and hit[0] == version:
            return hit[1]
        secret = self._get_config_value("jwt_secret")
        if secret is not None:
            with _AUTH_CACHE_LOCK:
                _SECRET_CACHE[cache_key] = (version, secret)
        return secret

    def _get_config_value(self, key: str) -> str:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("SELECT value FROM config WHERE key = ?", (key,))
            result = cursor.fetchone()
            return result[0] if result else None

    def get_thread_state(self, thread_id: str) -> dict:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy FROM thread_states WHERE thread_id = ?",
                (thread_id,)
            )
            row = cursor.fetchone()
            if row:
                unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy = row
                return {
                    "unread": bool(unread) if unread is not None else None,
                    "starred": bool(starred) if starred is not None else None,
                    "archived": bool(archived) if archived is not None else None,
                    "labels": _parse_labels_json(labels_json),
                    "updated_at": updated_at,
                    "pinned": bool(pinned) if pinned is not None else None,
                    "custom_title": custom_title,
                    "note": note,
                    "snooze_until": snooze_until,
                    "exec_policy": _normalize_exec_policy(exec_policy),
                }
            return None

    def get_all_thread_states(self) -> dict[str, dict]:
        """全スレッドの状態オーバーレイ（DB 版が同じ間は前回の結果を返す・B133）。"""
        cache_key = os.path.abspath(os.path.expanduser(self.db_path))
        # 版はクエリの**前**に読む（クエリ後に書き込みが入った場合も次回ミスする）
        version = _file_version(cache_key)
        with _STATES_CACHE_LOCK:
            hit = _STATES_CACHE.get(cache_key)
        if hit is not None and hit[0] == version:
            return dict(hit[1])
        result = self._query_all_thread_states()
        with _STATES_CACHE_LOCK:
            _STATES_CACHE[cache_key] = (version, result)
        return dict(result)

    def _query_all_thread_states(self) -> dict[str, dict]:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT thread_id, unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy FROM thread_states"
            )
            result = {}
            for row in cursor.fetchall():
                thread_id, unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy = row
                result[thread_id] = {
                    "unread": bool(unread) if unread is not None else None,
                    "starred": bool(starred) if starred is not None else None,
                    "archived": bool(archived) if archived is not None else None,
                    "labels": _parse_labels_json(labels_json),
                    "updated_at": updated_at,
                    "pinned": bool(pinned) if pinned is not None else None,
                    "custom_title": custom_title,
                    "note": note,
                    "snooze_until": snooze_until,
                    "exec_policy": _normalize_exec_policy(exec_policy),
                }
            return result

    def update_thread_state(self, thread_id: str, patch: ThreadStatePatch) -> dict:
        """1スレッドの状態を原子的に更新する（指定された列だけを書く）。

        旧実装は SELECT → Python 側でマージ → INSERT OR REPLACE だった。2つの
        PATCH（例: 画面を開いた時の unread=false と、ポリシー変更の exec_policy）が
        同時に来ると両方が同じ古い行を読み、後勝ちで片方の列が失われていた
        （実測: 別フィールドへの並行 PATCH 300回で 269回どちらかが消えた）。
        N3 ではこれが「readonly にした直後に unread 更新が来て yolo に戻る」＝
        意図しない全権限実行になるため、1文の UPSERT にして競合をなくす。
        """
        assignments: list[tuple[str, object]] = []
        if patch.unread is not None:
            assignments.append(("unread", int(bool(patch.unread))))
        if patch.starred is not None:
            assignments.append(("starred", int(bool(patch.starred))))
        if patch.archived is not None:
            assignments.append(("archived", int(bool(patch.archived))))
        if patch.labels is not None:
            assignments.append(("labels_json", json.dumps(patch.labels)))
        if patch.pinned is not None:
            assignments.append(("pinned", int(bool(patch.pinned))))
        if patch.custom_title is not None:
            cleaned_title = patch.custom_title.strip()
            # 空文字は「クリア」なので NULL を書く（列を省略すると保持になる）
            assignments.append(("custom_title", cleaned_title or None))
        if patch.note is not None:
            cleaned_note = patch.note.strip()
            assignments.append(("note", cleaned_note or None))
        if patch.snooze_until is not None:
            cleaned_snooze = patch.snooze_until.strip()
            assignments.append(("snooze_until", cleaned_snooze or None))
        if patch.exec_policy is not None:
            assignments.append(("exec_policy", _normalize_exec_policy(patch.exec_policy)))

        now = time.time()
        columns = ["thread_id", "updated_at", "exec_policy"]
        values: list[object] = [thread_id, now, DEFAULT_EXEC_POLICY]
        for column, value in assignments:
            # updated_at / exec_policy は上の初期値があるので、同じ列は上書きする
            if column in columns:
                values[columns.index(column)] = value
            else:
                columns.append(column)
                values.append(value)
        placeholders = ", ".join("?" for _ in columns)
        # 競合時は「今回指定された列だけ」を置き換える（他列は既存値を保つ）
        set_clause = ", ".join(f"{column} = excluded.{column}" for column, _ in assignments)
        set_clause = f"updated_at = excluded.updated_at, {set_clause}" if set_clause else "updated_at = excluded.updated_at"

        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            conn.execute(
                f"INSERT INTO thread_states ({', '.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(thread_id) DO UPDATE SET {set_clause}",
                values,
            )
            # 戻り値は同じトランザクション内で読み直す（並行更新の結果を返す）
            row = conn.execute(
                "SELECT unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy "
                "FROM thread_states WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
        unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy = row
        return {
            "unread": bool(unread) if unread is not None else None,
            "starred": bool(starred) if starred is not None else None,
            "archived": bool(archived) if archived is not None else None,
            "labels": _parse_labels_json(labels_json),
            "updated_at": updated_at,
            "pinned": bool(pinned) if pinned is not None else None,
            "custom_title": custom_title,
            "note": note,
            "snooze_until": snooze_until,
            "exec_policy": _normalize_exec_policy(exec_policy),
        }

    PENDING_EXEC_POLICIES_KEY = "pending_exec_policies_json"
    PENDING_EXEC_POLICY_TTL = 900.0
    # B192: 作成 run が生きている間は pending を TTL で消さない（長い初回プロンプトの間に
    # 一覧取得が来なくても exec_policy が yolo に落ちないため）。追跡が失われた古い項目が
    # 残り続けないよう絶対上限だけ設ける。
    PENDING_EXEC_POLICY_MAX_AGE = 6 * 3600.0

    def add_run_queue_item(
        self,
        item_id: str,
        thread_id: str,
        message: str,
        created_at: float,
        thread_json: str,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO run_queue (id, thread_id, message, created_at, thread_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (item_id, thread_id, message, float(created_at), thread_json),
            )

    def list_run_queue_items(self, include_dispatched: bool = False) -> list[dict]:
        """キュー項目を古い順で返す。既定では dispatch 済みの目印が付いた行を除く（B195）。"""
        query = (
            "SELECT id, thread_id, message, created_at, thread_json, dispatched "
            "FROM run_queue"
        )
        if not include_dispatched:
            query += " WHERE dispatched = 0"
        query += " ORDER BY created_at ASC, rowid ASC"
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(query).fetchall()
        # B199: 1行の壊れた値（非数値の dispatched / created_at 等）でリスト全体が
        # 例外になると、起動時の RunQueue.attach() が残りの正常な項目も復元できない
        # （B197 と同じ方針で、壊れた行だけ読み飛ばして残りを返す）。
        items: list[dict] = []
        for item_id, thread_id, message, created_at, thread_json, dispatched in rows:
            try:
                if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
                    raise ValueError(f"created_at={created_at!r}")
                if isinstance(dispatched, bool):
                    raise ValueError(f"dispatched={dispatched!r}")
                items.append({
                    "id": item_id,
                    "thread_id": thread_id,
                    "message": message,
                    "created_at": float(created_at),
                    "thread_json": thread_json,
                    "dispatched": int(dispatched or 0),
                })
            except (TypeError, ValueError):
                print(
                    f"[state] skip corrupt run_queue row id={item_id!r}: "
                    f"created_at={created_at!r} dispatched={dispatched!r}",
                    flush=True,
                )
                continue
        return items

    def mark_run_queue_item_dispatched(self, item_id: str) -> bool:
        """dispatch を始める項目に既読の目印を付ける（B195）。

        行削除が失敗したり bridge が直後に落ちたりしても、再起動の attach が
        同じ指示を再実行しないようにするための目印。
        """
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE run_queue SET dispatched = 1 WHERE id = ?", (item_id,)
            )
            return cursor.rowcount >= 1

    def purge_dispatched_run_queue_items(self) -> int:
        """dispatch 済みの目印が付いた行を掃除する（B195）。"""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM run_queue WHERE dispatched = 1")
            return cursor.rowcount

    def delete_run_queue_item(self, item_id: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM run_queue WHERE id = ?", (item_id,))
            return cursor.rowcount == 1

    def count_run_queue_items(self) -> int:
        with sqlite3.connect(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM run_queue").fetchone()[0])

    def set_active_run(
        self,
        thread_id: str,
        pid: int,
        started_at: float,
        agent: str | None = None,
        log_path: str | None = None,
        cwd: str | None = None,
        start_ticks: int | None = None,
        query_file: str | None = None,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO active_runs "
                "(thread_id, pid, started_at, agent, log_path, cwd, start_ticks, query_file) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id,
                    int(pid),
                    float(started_at),
                    agent,
                    log_path,
                    cwd,
                    int(start_ticks) if start_ticks is not None else None,
                    query_file,
                ),
            )

    def set_active_run_start_ticks(self, thread_id: str, pid: int, start_ticks: int) -> None:
        """既存行（B82 以前に書かれた start_ticks=NULL や B203 の壊れた値）へ起動時刻を補完する。"""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE active_runs SET start_ticks = ? "
                "WHERE thread_id = ? AND pid = ? AND (start_ticks IS NULL OR typeof(start_ticks) != 'integer')",
                (int(start_ticks), thread_id, int(pid)),
            )

    def list_active_runs(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT thread_id, pid, started_at, agent, log_path, cwd, start_ticks, query_file "
                "FROM active_runs"
            ).fetchall()
        # B197: 1行の壊れた pid（非数値）でリスト全体が例外になると、起動時の
        # adopt_persisted_runs が止まり、後続の RunQueue.attach / watch_adopted_run /
        # recover_stale まで巻き込まれて再起動前のキューと完了通知が復元されない。
        # 壊れた行だけ読み飛ばして残りを返す。
        items: list[dict] = []
        for tid, pid, started_at, agent, log_path, cwd, start_ticks, query_file in rows:
            try:
                pid_value = int(pid)
            except (TypeError, ValueError):
                print(
                    f"[state] skip corrupt active_runs row thread={tid!r}: pid={pid!r}",
                    flush=True,
                )
                continue
            items.append({
                "thread_id": tid,
                "pid": pid_value,
                "started_at": started_at,
                "agent": agent,
                "log_path": log_path,
                "cwd": cwd,
                "start_ticks": start_ticks,
                "query_file": query_file,
            })
        return items

    def get_active_run(self, thread_id: str, pid: int | None = None) -> dict | None:
        """実行中 run の行を取得する（pid 指定時は一致する行だけ）。"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if pid is None:
                row = conn.execute(
                    "SELECT thread_id, pid, started_at, agent, log_path, cwd, start_ticks, query_file "
                    "FROM active_runs WHERE thread_id = ?",
                    (thread_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT thread_id, pid, started_at, agent, log_path, cwd, start_ticks, query_file "
                    "FROM active_runs WHERE thread_id = ? AND pid = ?",
                    (thread_id, int(pid)),
                ).fetchone()
        return dict(row) if row is not None else None

    def delete_active_run(self, thread_id: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM active_runs WHERE thread_id = ?", (thread_id,))

    def delete_active_run_if_pid(self, thread_id: str, pid: int) -> bool:
        """終了した run の行だけ消す（同じスレッドの新しい run を巻き込まない）。"""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM active_runs WHERE thread_id = ? AND pid = ?",
                (thread_id, int(pid)),
            )
            return cursor.rowcount == 1

    # B68: 直近終了 run の永続化（bridge 再起動後も完了通知の根拠を残す）

    def set_finished_run(
        self,
        thread_id: str,
        agent: str | None,
        pid: int | None,
        started_at: float | None,
        finished_at: float,
        exit_code: int | None,
        log_path: str | None,
        cwd: str | None,
    ) -> None:
        """スレッドごとの直近終了 run を1行だけ保存する（新しい run で上書き）。

        B178: 「新しい run で上書き」は finished_at の単調増加で保証する。reaper は
        `_last_runs` の確認後・ロック外でこの書き込みを行うため、古い run の reaper が
        遅延すると新しい run の行を後から上書きしていた（実測: 再起動後の
        `/threads/{id}/run` が古い run の pid/exit_code を返す）。SQL 側で
        `excluded.finished_at >= finished_runs.finished_at` の時だけ更新する。
        """
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO finished_runs "
                "(thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(thread_id) DO UPDATE SET "
                "agent = excluded.agent, pid = excluded.pid, "
                "started_at = excluded.started_at, finished_at = excluded.finished_at, "
                "exit_code = excluded.exit_code, log_path = excluded.log_path, "
                "cwd = excluded.cwd "
                "WHERE excluded.finished_at >= finished_runs.finished_at",
                (
                    thread_id,
                    agent,
                    int(pid) if pid is not None else None,
                    float(started_at) if started_at is not None else None,
                    float(finished_at),
                    int(exit_code) if exit_code is not None else None,
                    log_path,
                    cwd,
                ),
            )

    def list_finished_runs(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd "
                "FROM finished_runs ORDER BY finished_at DESC"
            ).fetchall()
        # B197: 壊れた pid/exit_code の1行で全履歴が例外になると、起動時の
        # attach_store が何も復元せず完了通知(N1)が落ちる。壊れた行だけ読み飛ばす。
        items: list[dict] = []
        for tid, agent, pid, started_at, finished_at, exit_code, log_path, cwd in rows:
            try:
                items.append({
                    "thread_id": tid,
                    "agent": agent,
                    "pid": int(pid) if pid is not None else None,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "exit_code": int(exit_code) if exit_code is not None else None,
                    "log_path": log_path,
                    "cwd": cwd,
                })
            except (TypeError, ValueError):
                print(
                    f"[state] skip corrupt finished_runs row thread={tid!r}: pid={pid!r} exit_code={exit_code!r}",
                    flush=True,
                )
                continue
        return items

    def delete_finished_run(self, thread_id: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM finished_runs WHERE thread_id = ?", (thread_id,))
            return cursor.rowcount == 1

    # B70: 終了 run の履歴（通知の差分取得用）。スレッドごとに直近 N 件だけ残す。

    FINISHED_HISTORY_PER_THREAD = 20
    FINISHED_HISTORY_MAX_ROWS = 500

    def set_finished_run_history(
        self,
        thread_id: str,
        agent: str | None,
        pid: int | None,
        started_at: float | None,
        finished_at: float,
        exit_code: int | None,
        log_path: str | None,
        cwd: str | None,
    ) -> None:
        """終了 run を履歴に1行積む（同一 thread_id+finished_at は置換＝冪等）。

        スレッドごとに直近 `FINISHED_HISTORY_PER_THREAD` 件、全体で
        `FINISHED_HISTORY_MAX_ROWS` 件を超えた古い行は捨てる（増え続けない）。
        """
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO finished_run_history "
                "(thread_id, finished_at, agent, pid, started_at, exit_code, log_path, cwd) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id,
                    float(finished_at),
                    agent,
                    int(pid) if pid is not None else None,
                    float(started_at) if started_at is not None else None,
                    int(exit_code) if exit_code is not None else None,
                    log_path,
                    cwd,
                ),
            )
            conn.execute(
                "DELETE FROM finished_run_history WHERE thread_id = ? AND rowid NOT IN ("
                "  SELECT rowid FROM finished_run_history WHERE thread_id = ? "
                "  ORDER BY finished_at DESC LIMIT ?)",
                (thread_id, thread_id, int(self.FINISHED_HISTORY_PER_THREAD)),
            )
            conn.execute(
                "DELETE FROM finished_run_history WHERE rowid NOT IN ("
                "  SELECT rowid FROM finished_run_history ORDER BY finished_at DESC LIMIT ?)",
                (int(self.FINISHED_HISTORY_MAX_ROWS),),
            )

    def list_finished_run_history(self, limit: int = 500, thread_id: str | None = None) -> list[dict]:
        query = (
            "SELECT thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd "
            "FROM finished_run_history"
        )
        params: list = []
        if thread_id is not None:
            query += " WHERE thread_id = ?"
            params.append(thread_id)
        query += " ORDER BY finished_at DESC LIMIT ?"
        params.append(int(limit))
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(query, params).fetchall()
        # B197: 壊れた pid/exit_code の1行で履歴全体が例外になると、通知の差分取得が
        # メモリ分だけに落ちて古い完了が返らなくなる。壊れた行だけ読み飛ばす。
        items: list[dict] = []
        for tid, agent, pid, started_at, finished_at, exit_code, log_path, cwd in rows:
            try:
                items.append({
                    "thread_id": tid,
                    "agent": agent,
                    "pid": int(pid) if pid is not None else None,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "exit_code": int(exit_code) if exit_code is not None else None,
                    "log_path": log_path,
                    "cwd": cwd,
                })
            except (TypeError, ValueError):
                print(
                    f"[state] skip corrupt finished_run_history row thread={tid!r}: pid={pid!r} exit_code={exit_code!r}",
                    flush=True,
                )
                continue
        return items

    def delete_finished_run_history(self, thread_id: str | None = None) -> int:
        with sqlite3.connect(self.db_path) as conn:
            if thread_id is None:
                cursor = conn.execute("DELETE FROM finished_run_history")
            else:
                cursor = conn.execute(
                    "DELETE FROM finished_run_history WHERE thread_id = ?", (thread_id,)
                )
            return cursor.rowcount

    @staticmethod
    def _pending_item_identity(item: dict) -> tuple:
        """pending 1件の同一性キー（agent, policy, created_at）。"""
        raw_created = item.get("created_at")
        created = None
        if isinstance(raw_created, (int, float)) and not isinstance(raw_created, bool):
            created = round(float(raw_created), 6)
        return (str(item.get("agent") or ""), str(item.get("policy") or ""), created)

    @classmethod
    def _parse_pending_items(cls, raw: str | None) -> list[dict]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except Exception:
            return []
        if not isinstance(data, list):
            return []
        return [i for i in data if isinstance(i, dict)]

    @classmethod
    def _pending_item_fresh(cls, item: dict, now: float, ttl: float | None = None) -> bool:
        created = item.get("created_at")
        if not isinstance(created, (int, float)) or isinstance(created, bool):
            return False
        limit = cls.PENDING_EXEC_POLICY_TTL if ttl is None else ttl
        return (now - float(created)) <= limit

    def _mutate_pending_exec_policies(self, mutate) -> list[dict]:
        """pending リストの「読む→変更する→書く」を1トランザクションで行う。

        従来は list_pending_exec_policies() と set_pending_exec_policies() が別接続で、
        並行する add（POST /threads）と bind（GET /threads の書き戻し）が互いの書き込みを
        丸ごと上書きしていた（実測: 並行 add 24件→1件だけ残る／bind の書き戻しで
        同時に追加された pending が 5/5 消失）。BEGIN IMMEDIATE で読み書きの間に
        他の writer を入れない。
        """
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value FROM config WHERE key = ?", (self.PENDING_EXEC_POLICIES_KEY,)
            ).fetchone()
            items = self._parse_pending_items(row[0] if row else None)
            now = time.time()
            # ここでは絶対上限だけを超えたものを落とす（読み取りだけの list_* は書き込まない）。
            # TTL 超過でも作成 run が生きている間は使う側（_bind_pending_exec_policies）が
            # 判断するので、書き込み経路で消してしまわない（B192）。
            fresh = [
                i for i in items
                if self._pending_item_fresh(i, now, self.PENDING_EXEC_POLICY_MAX_AGE)
            ]
            new_items = mutate(fresh) or []
            conn.execute(
                "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
                (self.PENDING_EXEC_POLICIES_KEY, json.dumps(new_items, ensure_ascii=False)),
            )
            conn.execute("COMMIT")
            return new_items
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def list_pending_exec_policies(self, include_expired: bool = False) -> list[dict]:
        """作成時に指定されたが、まだスレッドIDに紐付いていないポリシー。

        読み取り専用（期限切れは返さないだけで、DB からの削除は次の更新時にまとめて行う）。
        呼び出し側は毎リクエストここを通るので、ここで書き込みトランザクションを
        取ると単票取得まで write-lock 待ちになる。

        include_expired=True は TTL を過ぎた項目も返す（B192）。作成 run が生きている間に
        15分を超えた pending を pid→スレッドの正確な対応付けで使うため。
        """
        items = self._parse_pending_items(self._get_config_value(self.PENDING_EXEC_POLICIES_KEY))
        if include_expired:
            return [
                i for i in items
                if self._pending_item_fresh(i, time.time(), self.PENDING_EXEC_POLICY_MAX_AGE)
            ]
        now = time.time()
        return [i for i in items if self._pending_item_fresh(i, now)]

    def set_pending_exec_policies(self, items: list[dict]) -> None:
        """pending リストを丸ごと差し替える（テスト・復元用）。

        本番経路の add / bind は read-modify-write の競合を避けるため
        add_pending_exec_policy() / remove_pending_exec_policies() を使う。
        """
        encoded = json.dumps(items, ensure_ascii=False)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
                (self.PENDING_EXEC_POLICIES_KEY, encoded),
            )

    def remove_pending_exec_policies(self, items: list[dict]) -> int:
        """指定した pending だけをアトミックに取り除き、残件数を返す。

        `_bind_pending_exec_policies()` は「消費した項目」だけを渡す。従来の
        「残りリストで丸ごと上書き」だと、読み取りから書き込みまでの間に
        追加された pending（＝同時に作成されたスレッドのポリシー）が消えていた。
        """
        targets = {self._pending_item_identity(i) for i in items if isinstance(i, dict)}
        if not targets:
            return len(self.list_pending_exec_policies())

        def _remove(current: list[dict]) -> list[dict]:
            return [i for i in current if self._pending_item_identity(i) not in targets]

        return len(self._mutate_pending_exec_policies(_remove))

    def add_pending_exec_policy(
        self,
        agent: str,
        workspace: str,
        policy: str,
        known_thread_ids: list | None = None,
        run_pid: int | None = None,
        prompt: str | None = None,
    ) -> None:
        """作成時の exec_policy を保留リストに積む。

        B92: `known_thread_ids` は「作成要求の時点で既に存在した（直近に動きのあった）
        スレッドID」。これがあると、新規スレッドがまだ一覧に現れていない瞬間に
        一覧を引いても、無関係な既存スレッドへポリシーを誤って紐付けない。
        B93: `run_pid` は作成 run の pid。対応付いたスレッドが分かった時点で
        そのスレッドへ直接適用する（ヒューリスティックで別スレッドへ漏らさない）。
        B164: `prompt` は作成プロンプト。bridge 再起動で run_pid の追跡が失われた後も、
        初回ユーザーメッセージが完全一致する元スレッドだけに束縛できるようにする。
        """
        item = {
            "agent": agent,
            "workspace": workspace or "",
            "policy": _normalize_exec_policy(policy),
            "created_at": time.time(),
        }
        if known_thread_ids is not None:
            item["known_thread_ids"] = list(known_thread_ids)
        if run_pid is not None:
            item["run_pid"] = int(run_pid)
        if prompt is not None and prompt.strip():
            item["prompt"] = prompt.strip()
        # 読み→追加→書きを1トランザクションで行う。別接続での read-modify-write は
        # 並行 add / bind の書き込みを失う（実測: 並行 add 24件で23件消失）。
        self._mutate_pending_exec_policies(lambda items: [*items, item])

    def get_preferences(self) -> dict | None:
        raw = self._get_config_value("user_preferences_json")
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def save_preferences(self, prefs: dict) -> dict:
        payload = dict(prefs)
        payload["updated_at"] = time.time()
        encoded = json.dumps(payload, ensure_ascii=False)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO config (key, value) VALUES ('user_preferences_json', ?)",
                (encoded,),
            )
        return payload

    @staticmethod
    def _ts_to_iso(ts: float | None) -> str | None:
        if ts is None:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    def list_devices(self, include_revoked: bool = False) -> list[dict]:
        query = (
            "SELECT device_id, device_name, sub, created_at, expires_at, last_seen_at, revoked_at "
            "FROM paired_devices"
        )
        if not include_revoked:
            query += " WHERE revoked_at IS NULL"
        query += " ORDER BY created_at DESC"
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(query).fetchall()
        devices = []
        for device_id, device_name, sub, created_at, expires_at, last_seen_at, revoked_at in rows:
            devices.append({
                "device_id": device_id,
                "device_name": device_name,
                "sub": sub,
                "created_at": self._ts_to_iso(created_at),
                "expires_at": self._ts_to_iso(expires_at),
                "last_seen_at": self._ts_to_iso(last_seen_at),
                "revoked": revoked_at is not None,
                "revoked_at": self._ts_to_iso(revoked_at),
            })
        return devices

    def revoke_device(self, device_id: str) -> dict | None:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT device_name, revoked_at FROM paired_devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
            if not row:
                return None
            device_name, existing_revoked_at = row
            revoked_ts = existing_revoked_at if existing_revoked_at is not None else time.time()
            if existing_revoked_at is None:
                conn.execute(
                    "UPDATE paired_devices SET revoked_at = ? WHERE device_id = ?",
                    (revoked_ts, device_id),
                )
        return {
            "device_id": device_id,
            "device_name": device_name,
            "revoked": True,
            "revoked_at": self._ts_to_iso(revoked_ts),
        }

    # B63: スモークや試行錯誤で作られた「一度も再訪されていない古い端末」を自動失効させる。
    # 実使用端末は validate_jwt が初回認証時に必ず last_seen_at を進める（以降は60秒間隔）ので対象外。
    # 判定は last_seen_at が created_at と完全一致（generate_jwt が同じ now を書く）に限定する。
    DEVICE_PRUNE_MAX_AGE_DAYS = 7.0

    def auto_prune_devices(
        self,
        max_age_days: float = DEVICE_PRUNE_MAX_AGE_DAYS,
        dry_run: bool = False,
    ) -> dict:
        """未使用の古い端末を失効（revoked_at 設定）する。行は削除しない。"""
        cutoff = time.time() - max_age_days * 86400
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT device_id, device_name, created_at FROM paired_devices
                WHERE revoked_at IS NULL
                  AND created_at IS NOT NULL
                  AND created_at < ?
                  AND (last_seen_at IS NULL OR last_seen_at = created_at)
                ORDER BY created_at ASC
                """,
                (cutoff,),
            ).fetchall()
            candidates = [
                {
                    "device_id": device_id,
                    "device_name": device_name,
                    "created_at": self._ts_to_iso(created_at),
                }
                for device_id, device_name, created_at in rows
            ]
            pruned_count = 0
            if candidates and not dry_run:
                now = time.time()
                conn.executemany(
                    "UPDATE paired_devices SET revoked_at = ? WHERE device_id = ? AND revoked_at IS NULL",
                    [(now, c["device_id"]) for c in candidates],
                )
                pruned_count = len(candidates)
        return {
            "dry_run": dry_run,
            "max_age_days": max_age_days,
            "candidate_count": len(candidates),
            "pruned_count": pruned_count,
            "devices": candidates,
        }

    def get_health_metrics(self) -> dict:
        try:
            db_size_bytes = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0
        except OSError:
            db_size_bytes = 0
        now = time.time()
        with sqlite3.connect(self.db_path) as conn:
            active_devices = conn.execute(
                "SELECT COUNT(*) FROM paired_devices WHERE revoked_at IS NULL AND expires_at > ?",
                (now,),
            ).fetchone()[0]
            total_devices = conn.execute(
                "SELECT COUNT(*) FROM paired_devices"
            ).fetchone()[0]
            tracked_thread_states = conn.execute(
                "SELECT COUNT(*) FROM thread_states"
            ).fetchone()[0]
        return {
            "state_db_size_bytes": int(db_size_bytes),
            "active_devices": int(active_devices),
            "total_devices": int(total_devices),
            "tracked_thread_states": int(tracked_thread_states),
        }

    def rename_label(self, old_name: str, new_name: str) -> int:
        old_clean = old_name.strip()
        new_clean = new_name.strip()
        if not old_clean or not new_clean or old_clean == new_clean:
            return 0
        now = time.time()
        updated = 0
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT thread_id, labels_json FROM thread_states WHERE labels_json IS NOT NULL"
            ).fetchall()
            for thread_id, labels_json in rows:
                try:
                    labels = json.loads(labels_json)
                except Exception:
                    continue
                if not isinstance(labels, list):
                    continue
                changed = False
                new_labels: list[str] = []
                seen: set[str] = set()
                for lbl in labels:
                    cleaned = (lbl or "").strip() if isinstance(lbl, str) else ""
                    if not cleaned:
                        continue
                    if cleaned == old_clean:
                        cleaned = new_clean
                        changed = True
                    if cleaned not in seen:
                        seen.add(cleaned)
                        new_labels.append(cleaned)
                if changed:
                    conn.execute(
                        "UPDATE thread_states SET labels_json = ?, updated_at = ? WHERE thread_id = ?",
                        (json.dumps(new_labels), now, thread_id),
                    )
                    updated += 1
        return updated

    def export_state_backup(self) -> dict:
        all_states = self.get_all_thread_states()
        thread_states: dict[str, dict] = {}
        for thread_id, state in all_states.items():
            thread_states[thread_id] = {
                "unread": state.get("unread"),
                "starred": state.get("starred"),
                "archived": state.get("archived"),
                "labels": state.get("labels"),
                "pinned": state.get("pinned"),
                "custom_title": state.get("custom_title"),
                "note": state.get("note"),
                "snooze_until": state.get("snooze_until"),
                "exec_policy": state.get("exec_policy"),
            }
        return {
            "version": 1,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "preferences": self.get_preferences(),
            "thread_states": thread_states,
        }

    def import_state_backup(
        self,
        thread_states: dict[str, dict],
        preferences: dict | None = None,
        mode: str = "merge",
    ) -> dict:
        now = time.time()
        restored_thread_states = 0
        with sqlite3.connect(self.db_path) as conn:
            if mode == "replace":
                conn.execute("DELETE FROM thread_states")
            for raw_tid, item in thread_states.items():
                tid = raw_tid.strip() if isinstance(raw_tid, str) else ""
                if not tid or not isinstance(item, dict):
                    continue
                existing = {}
                if mode == "merge":
                    row = conn.execute(
                        "SELECT unread, starred, archived, labels_json, pinned, custom_title, note, snooze_until, exec_policy FROM thread_states WHERE thread_id = ?",
                        (tid,),
                    ).fetchone()
                    if row:
                        ex_unread, ex_starred, ex_archived, ex_labels_json, ex_pinned, ex_custom_title, ex_note, ex_snooze_until, ex_exec_policy = row
                        existing = {
                            "unread": bool(ex_unread) if ex_unread is not None else None,
                            "starred": bool(ex_starred) if ex_starred is not None else None,
                            "archived": bool(ex_archived) if ex_archived is not None else None,
                            "labels": _parse_labels_json(ex_labels_json),
                            "pinned": bool(ex_pinned) if ex_pinned is not None else None,
                            "custom_title": ex_custom_title,
                            "note": ex_note,
                            "snooze_until": ex_snooze_until,
                            "exec_policy": _normalize_exec_policy(ex_exec_policy),
                        }

                raw_labels = item.get("labels")
                if raw_labels is not None and isinstance(raw_labels, list):
                    cleaned_labels: list[str] = []
                    seen_labels: set[str] = set()
                    for lbl in raw_labels:
                        cleaned = lbl.strip() if isinstance(lbl, str) else ""
                        if cleaned and cleaned not in seen_labels:
                            seen_labels.add(cleaned)
                            cleaned_labels.append(cleaned)
                    new_labels = cleaned_labels
                else:
                    new_labels = existing.get("labels") if mode == "merge" else None

                new_unread = item.get("unread") if item.get("unread") is not None else (existing.get("unread") if mode == "merge" else None)
                new_starred = item.get("starred") if item.get("starred") is not None else (existing.get("starred") if mode == "merge" else None)
                new_archived = item.get("archived") if item.get("archived") is not None else (existing.get("archived") if mode == "merge" else None)
                new_pinned = item.get("pinned") if item.get("pinned") is not None else (existing.get("pinned") if mode == "merge" else None)

                if item.get("custom_title") is not None:
                    ct = item["custom_title"].strip()
                    new_custom_title = ct if ct else None
                else:
                    new_custom_title = existing.get("custom_title") if mode == "merge" else None

                if item.get("note") is not None:
                    nt = item["note"].strip()
                    new_note = nt if nt else None
                else:
                    new_note = existing.get("note") if mode == "merge" else None

                if item.get("snooze_until") is not None:
                    sn = item["snooze_until"].strip()
                    new_snooze_until = sn if sn else None
                else:
                    new_snooze_until = existing.get("snooze_until") if mode == "merge" else None

                if item.get("exec_policy") is not None:
                    new_exec_policy = _normalize_exec_policy(item.get("exec_policy"))
                else:
                    new_exec_policy = (existing.get("exec_policy") or DEFAULT_EXEC_POLICY) if mode == "merge" else DEFAULT_EXEC_POLICY

                conn.execute(
                    """
                    INSERT OR REPLACE INTO thread_states
                    (thread_id, unread, starred, archived, labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        new_unread,
                        new_starred,
                        new_archived,
                        json.dumps(new_labels) if new_labels is not None else None,
                        now,
                        new_pinned,
                        new_custom_title,
                        new_note,
                        new_snooze_until,
                        new_exec_policy,
                    ),
                )
                restored_thread_states += 1

        restored_preferences = False
        if preferences is not None:
            self.save_preferences(preferences)
            restored_preferences = True

        return {
            "mode": mode,
            "restored_thread_states": restored_thread_states,
            "restored_preferences": restored_preferences,
        }

    def delete_label(self, name: str) -> int:
        target = name.strip()
        if not target:
            return 0
        now = time.time()
        updated = 0
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT thread_id, labels_json FROM thread_states WHERE labels_json IS NOT NULL"
            ).fetchall()
            for thread_id, labels_json in rows:
                try:
                    labels = json.loads(labels_json)
                except Exception:
                    continue
                if not isinstance(labels, list):
                    continue
                changed = False
                new_labels: list[str] = []
                for lbl in labels:
                    cleaned = (lbl or "").strip() if isinstance(lbl, str) else ""
                    if not cleaned:
                        continue
                    if cleaned == target:
                        changed = True
                        continue
                    new_labels.append(cleaned)
                if changed:
                    conn.execute(
                        "UPDATE thread_states SET labels_json = ?, updated_at = ? WHERE thread_id = ?",
                        (json.dumps(new_labels), now, thread_id),
                    )
                    updated += 1
        return updated