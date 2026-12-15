import json
import os
import re
import sqlite3
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from pathlib import Path
from typing import Optional, List, Dict, Tuple, Set
from .models import ThreadSummary
from .state_store import default_state_db_path

# Text normalization and snippet extraction
#
# B129: 検索の最大コストは「同じ本文・同じタイトルを毎クエリ NFKC 正規化し直す」こと。
# 実DB 実測: `?q=the` 1リクエストで normalize_text 25,359 回 / 0.55s、うち
# メッセージ本文 2MB を NFKC するだけで 85ms。
# 正規化は純関数なので「入力文字列 -> 出力文字列」の辞書でメモ化してよい
# （内容アドレスなので DB が変わっても古い値は返らない）。メモリは文字数予算で
# 上限を切る。1エントリだけで予算を超える入力はキャッシュしない。
# B150: 以前は予算が埋まった時点で以後一切キャッシュせず、古いエントリも
# 追い出さなかったため、長時間動いている bridge では「一度埋まったら二度と
# キャッシュされない」状態になっていた（実DBコピー: 予算8M充填後の `?q=the` は
# DB変化でヒットキャッシュを失うたびに本文1.7MBをNFKCし直して101ms、
# キャッシュが効いていればSQL込みで17ms）。LRU（最も使われていない順に追い出す）
# にして、直近の検索で使った本文の正規化結果を保つ。
_NORM_CACHE: "OrderedDict[str, str]" = OrderedDict()
_NORM_CACHE_CHARS = 0
_NORM_CACHE_MAX_CHARS = 8_000_000
_NORM_CACHE_MAX_ENTRIES = 20_000
_NORM_CACHE_LOCK = threading.Lock()


def clear_normalize_cache() -> None:
    """メモ化を捨てる（テスト・DB差し替え用）。"""
    global _NORM_CACHE_CHARS
    with _NORM_CACHE_LOCK:
        _NORM_CACHE.clear()
        _NORM_CACHE_CHARS = 0


def normalize_text(text: str) -> str:
    """Normalize text using NFKC normalization and lowercase."""
    global _NORM_CACHE_CHARS
    if not text:
        return ""
    with _NORM_CACHE_LOCK:
        cached = _NORM_CACHE.get(text)
        if cached is not None:
            # 使ったエントリを新しい位置へ（LRU）。検索ワーカーは ThreadPoolExecutor から
            # 並行に呼ぶので、ヒット後の移動と追い出しが噛み合わないようロック内で行う。
            _NORM_CACHE.move_to_end(text)
            return cached
    normalized = unicodedata.normalize("NFKC", text).lower()
    size = len(text)
    if size <= _NORM_CACHE_MAX_CHARS:
        with _NORM_CACHE_LOCK:
            if text not in _NORM_CACHE:  # 並行に同じ入力を計算した時の二重計上を防ぐ
                while _NORM_CACHE and (
                    len(_NORM_CACHE) >= _NORM_CACHE_MAX_ENTRIES
                    or _NORM_CACHE_CHARS + size > _NORM_CACHE_MAX_CHARS
                ):
                    evicted, _ = _NORM_CACHE.popitem(last=False)
                    _NORM_CACHE_CHARS -= len(evicted)
                _NORM_CACHE[text] = normalized
                _NORM_CACHE_CHARS += size
    return normalized

# B151: 検索一覧 (`GET /threads?q=`) の後処理にある2つの純関数を内容キーで使い回す。
# 実DBコピー実測 (2782スレッド・in-process p50): `list_threads(q="the")` 12.0ms の内訳は
#   メタ正規化 2.1ms (全スレッド分の合成文字列を作って normalize_text に渡し直す)
#   スニペット抽出 1.9ms (ページ150件の本文 約156KB を毎回 split/join で空白畳み込み)
#   agy 同期 3.0ms / apply_state_override 2.1ms など。
# 両方とも入力が同じなら出力は同じ（純関数）なので、合成済みのメタ文字列と
# 抽出済みスニペットを入力キー付きで保持する。アプリは同じ q を20秒毎に取り直すため、
# 2回目以降はこの2つが丸ごと省ける。値はキャッシュの有無で常に同じ計算結果。
#
# - メタ正規化: キーは normalize の入力になる全フィールドのタプル
#   (title/custom_title/note/labels/snippet/workspace/agent)。str のハッシュは
#   オブジェクトにキャッシュされるので、同じ ThreadSummary のフィールドを並べた
#   タプルの照合は合成文字列を毎回作り直してハッシュするより安い（実測 2.21 → 0.59ms）。
# - スニペット: キーは (本文, terms, radius_before, radius_after)。
# - 読み出しはロックなし (CPython の dict.get は単発では原子的)、挿入だけロックする。
#   上限を超えたら丸ごと捨てる（LRU の移動コストをホットパスに載せない）。値は純関数の
#   結果なので捨てても正しさは変わらない。
_META_NORM_CACHE: Dict[tuple, str] = {}
_META_NORM_CACHE_LOCK = threading.Lock()
_META_NORM_CACHE_MAX_ENTRIES = 20_000

_SNIPPET_CACHE: Dict[tuple, str] = {}
_SNIPPET_CACHE_CHARS = 0
_SNIPPET_CACHE_LOCK = threading.Lock()
_SNIPPET_CACHE_MAX_CHARS = 8_000_000
_SNIPPET_CACHE_MAX_ENTRIES = 20_000


def clear_search_presentation_cache() -> None:
    """B151 のメタ正規化・スニペットのキャッシュを捨てる（テスト・DB差し替え用）。"""
    global _SNIPPET_CACHE_CHARS
    with _META_NORM_CACHE_LOCK:
        _META_NORM_CACHE.clear()
    with _SNIPPET_CACHE_LOCK:
        _SNIPPET_CACHE.clear()
        _SNIPPET_CACHE_CHARS = 0


def normalized_thread_meta_fields(
    thread_id: str,
    title: str,
    custom_title: Optional[str],
    note: Optional[str],
    labels: Optional[List[str]],
    snippet: str,
    workspace: Optional[str],
    agent: str,
) -> str:
    """ぴったりの8フィールドからメタ検索用の正規化文字列を返す（B151/B153）。

    B153: `GET /threads?q=` は 2784 件すべてを state 反映のため `model_copy` してから
    検索メタを作っていた。状態で変わるのは title/custom_title/note/labels だけなので、
    コピーせずに実効フィールドで同じキー・同じ文字列を作れるよう、キー生成を分離した。
    """
    labels = labels or []
    key = (
        thread_id,
        title,
        custom_title,
        note,
        tuple(labels),
        snippet,
        workspace,
        agent,
    )
    cached = _META_NORM_CACHE.get(key)
    if cached is not None:
        return cached
    labels_str = " ".join(labels)
    value = normalize_text(
        f"{title} {custom_title or ''} {note or ''} "
        f"{labels_str} {snippet} {workspace} {agent}"
    )
    with _META_NORM_CACHE_LOCK:
        if len(_META_NORM_CACHE) >= _META_NORM_CACHE_MAX_ENTRIES:
            _META_NORM_CACHE.clear()
        _META_NORM_CACHE[key] = value
    return value


def normalized_thread_meta(thread: ThreadSummary) -> str:
    """メタ検索用の正規化文字列（検索ヒット判定の入力）を返す（B151 キャッシュ付き）。"""
    return normalized_thread_meta_fields(
        thread.id,
        thread.title,
        thread.custom_title,
        thread.note,
        thread.labels,
        thread.snippet,
        thread.workspace,
        thread.agent,
    )


# B207: 検索語数の上限。q= は語ごとに本文検索（hermes の2文字語 LIKE 全走査
# ~40ms / opencode LIKE 等）を回すため、語数を制限しないと1リクエストの処理時間が
# 語数に比例して伸びる。FastAPI のスレッドプール（既定40）を長時間占有すると
# N1通知（/runs）・N2キュー（/queue）の応答まで遅れる。
# 実DBコピー実測（in-process・ヒットキャッシュクリア後）: 2文字日本語語の q= が
# 8語 481ms / 20語 1108ms / 40語 3392ms / 60語 4615ms（URL は179文字）。
# 検索は AND なので、8語を超える部分は絞り込みに実質寄与しない。先頭8語だけを
# 使う（順序・重複除去は従来どおり）。
MAX_QUERY_TERMS = 8


def parse_query_terms(q: str) -> List[str]:
    """Parse query terms from text, removing duplicates while preserving order.

    語数は MAX_QUERY_TERMS で打ち切る（9語目以降は検索に使わない）。
    """
    normalized = normalize_text(q)
    terms = re.split(r"\s+", normalized)
    # Remove empty strings and deduplicate while preserving order
    seen = set()
    result = []
    for term in terms:
        if term and term not in seen:
            result.append(term)
            seen.add(term)
            if len(result) >= MAX_QUERY_TERMS:
                break
    return result

def extract_snippet(text: str, terms: List[str], radius_before: int = 30, radius_after: int = 55) -> str:
    """Extract snippet from text around matching terms（B151: 内容キーのキャッシュ付き）。"""
    global _SNIPPET_CACHE_CHARS
    key = (text, tuple(terms), radius_before, radius_after)
    cached = _SNIPPET_CACHE.get(key)
    if cached is not None:
        return cached
    result = _extract_snippet_uncached(text, terms, radius_before, radius_after)
    size = len(text or "") + len(result)
    if size <= _SNIPPET_CACHE_MAX_CHARS:
        with _SNIPPET_CACHE_LOCK:
            if key not in _SNIPPET_CACHE:
                if (
                    len(_SNIPPET_CACHE) >= _SNIPPET_CACHE_MAX_ENTRIES
                    or _SNIPPET_CACHE_CHARS + size > _SNIPPET_CACHE_MAX_CHARS
                ):
                    _SNIPPET_CACHE.clear()
                    _SNIPPET_CACHE_CHARS = 0
                _SNIPPET_CACHE[key] = result
                _SNIPPET_CACHE_CHARS += size
    return result


def _extract_snippet_uncached(text: str, terms: List[str], radius_before: int = 30, radius_after: int = 55) -> str:
    """Extract snippet from text around matching terms."""
    # B146: 空白の畳み込みは re.sub(r"\s+", " ", text).strip() と完全同値だが、
    # str.split() は C 実装で空白集合も \s と全コードポイント一致（検証済み）。
    # 実DBコピー・`?q=git` の150件（約45万文字）で re.sub 12.5ms → split+join 3.2ms。
    # スニペット組み立ては本文検索に次ぐ第2のホットパス（cProfile: 36ms 中 17ms）。
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    
    norm_cleaned = normalize_text(cleaned)
    # Find the first occurrence of any term
    idx = -1
    matched_term = ""
    for term in terms:
        pos = norm_cleaned.find(term)
        if pos != -1 and (idx == -1 or pos < idx):
            idx = pos
            matched_term = term
    
    if idx == -1:
        # No match found, return truncated text
        if len(cleaned) <= radius_before + radius_after:
            return cleaned
        else:
            return f"{cleaned[:radius_before + radius_after]}…"
    
    # Extract snippet around the match
    start = max(0, idx - radius_before)
    end = min(len(cleaned), idx + len(matched_term) + radius_after)
    
    snippet = cleaned[start:end]
    
    # Add ellipsis if needed
    if start > 0:
        snippet = f"…{snippet}"
    if end < len(cleaned):
        snippet = f"{snippet}…"
    
    return snippet

def _fts_phrase(term: str) -> str:
    """Escape quotes for FTS5 phrase search."""
    escaped = re.sub(r'"', '""', term)
    return f'"{escaped}"'

def _like_pattern(term: str) -> str:
    """Escape pattern for LIKE search."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"

# B145: agy インデックスの FTS5 trigram は 3文字未満の語を索引で引けず、2文字語
# （日本語の「設定」や英語の "th" など実利用の多い検索）が毎回 agy_docs 7MB の
# LIKE 全走査に落ちていた（実DBコピー実測: 設定 28.5ms / th 13.7ms）。
# インデックス側の本文を「1文字ごとに \x01 を挟んだ文字列」に置き換えると、
# 2文字語 "ab" は 3文字 "a\x01b" になり trigram トークンとして直接索引で引ける
# （3文字以上の語も同じ整合で索引が効く）。検索結果は LIKE と完全一致を実DBで確認済み。
_AGY_PAD_SEP = "\x01"


def _agy_pad_content(content: str) -> str:
    return _AGY_PAD_SEP.join(content)


def _agy_pad_term(term: str) -> str:
    escaped = term.replace('"', '""')
    return f'"{_AGY_PAD_SEP.join(escaped)}"'

# B144: 本文検索（hermes / opencode / agy index）の読み取り専用接続を使い回し、mmap を有効にする。
#
# 実DBコピー（hermes 1.07GB / opencode 299MB）・in-process 実測（2026-12-15）:
#   hermes LIKE（2文字フォールバック）51.0ms → 28.1ms / hermes FTS 21.9ms → 13.8ms
#   opencode LIKE 18.2ms → 12.8ms
# 検索のたびに `sqlite3.connect()` で新しい読み取り専用接続を作っていたため、
# 1) 接続ごとに SQLite がスキーマを読み直す、2) 全表走査（LIKE）が read() 経由で
# ページを 1 ページずつ取りに行く、という2つのコストを毎回払っていた。
# `PRAGMA mmap_size` は接続単位にしか効かないので、接続自体をスレッドローカルに
# 再利用する（B139 の adapters._read_only_connection と同じ考え方）。
# - `isolation_level=None`: 各 SELECT が独立トランザクション。他プロセス（hermes / opencode）
#   のコミットは次のクエリからそのまま見える（読み取りトランザクションを跨いで保持しない）。
# - DB ファイルが入れ替わった（dev/ino が変わった）時は張り直す（古い inode を読み続けない）。
# - mmap は仮想アドレスだけを張り、実ページは OS のページキャッシュ（ファイル単位で共有）。
#   スレッドが増えても物理メモリは重複しない。
_SEARCH_CONN_LOCAL = threading.local()
_SEARCH_CONN_MAX_FILES = 8
_SEARCH_MMAP_SIZE = 1 << 30  # 1GiB（実DBの全表走査で 1.6〜1.8x）


def _search_read_connection(db_path: str) -> sqlite3.Connection:
    """検索用の読み取り専用接続をそのスレッドで使い回して返す（B144）。"""
    st = os.stat(db_path)
    key = (st.st_dev, st.st_ino)
    cached = getattr(_SEARCH_CONN_LOCAL, "conns", None)
    if cached is None:
        cached = {}
        _SEARCH_CONN_LOCAL.conns = cached
    hit = cached.get(db_path)
    if hit is not None and hit[0] == key:
        return hit[1]
    if hit is not None:
        try:
            hit[1].close()
        except Exception:
            pass
        cached.pop(db_path, None)
    if len(cached) >= _SEARCH_CONN_MAX_FILES:
        for other in list(cached):
            try:
                cached[other][1].close()
            except Exception:
                pass
        cached.clear()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, isolation_level=None)
    try:
        conn.execute(f"PRAGMA mmap_size={_SEARCH_MMAP_SIZE}")
    except Exception:
        pass
    cached[db_path] = (key, conn)
    return conn

# B147: 同じ検索語の本文ヒット結果を DB の変化トークン付きで再利用する。
# 実DBコピー実測(p50): hermes 2文字 LIKE th 30.8ms / 設定 39.6ms（messages 全表走査）、
# hermes trigram the 16.8ms、opencode th 15.6ms。アプリは同じ q で20秒毎に一覧を
# 取り直すので、DB が1バイトも変わっていなければ結果も同一（同値）。
# 同一性の担保: PRAGMA data_version は他接続のコミットで増える（WAL / rollback
# journal とも実測）。専用の読み取り接続で毎回読み、(dev,ino,size,mtime_ns,dv) を
# トークンにする。計算中に DB が変わったらキャッシュせず今回の結果だけ返す。
_VERSION_CONNS: Dict[str, tuple] = {}
_VERSION_CONNS_MAX = 16
_VERSION_LOCK = threading.Lock()
_HITS_CACHE: "OrderedDict[tuple, tuple[int, Dict[str, str]]]" = OrderedDict()
_HITS_CACHE_CHARS = 0
_HITS_CACHE_LOCK = threading.Lock()
_HITS_CACHE_MAX_CHARS = 4_000_000
_HITS_CACHE_MAX_ENTRIES = 64


def _db_change_token(db_path: str):
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    ident = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    with _VERSION_LOCK:
        entry = _VERSION_CONNS.get(db_path)
        if entry is None or entry[0] != ident:
            if entry is not None:
                try:
                    entry[1].close()
                except Exception:
                    pass
            if entry is None and len(_VERSION_CONNS) >= _VERSION_CONNS_MAX:
                oldest = next(iter(_VERSION_CONNS))
                try:
                    _VERSION_CONNS.pop(oldest)[1].close()
                except Exception:
                    pass
            conn = sqlite3.connect(
                f"file:{db_path}?mode=ro", uri=True, isolation_level=None,
                check_same_thread=False,
            )
            _VERSION_CONNS[db_path] = (ident, conn)
            entry = (ident, conn)
        try:
            dv = entry[1].execute("PRAGMA data_version").fetchone()[0]
        except Exception:
            return None
    return ident + (dv,)


def _cached_term_search(source: str, db_path: str, term: str, compute):
    if not term:
        return {}
    token = _db_change_token(db_path)
    if token is None:
        return compute()
    key = (source, db_path, term, token)
    with _HITS_CACHE_LOCK:
        hit = _HITS_CACHE.get(key)
        if hit is not None:
            _HITS_CACHE.move_to_end(key)
            return dict(hit[1])
    result = compute()
    if _db_change_token(db_path) != token:
        return result
    chars = sum(len(k) + len(v) for k, v in result.items())
    if chars <= _HITS_CACHE_MAX_CHARS:
        global _HITS_CACHE_CHARS
        with _HITS_CACHE_LOCK:
            while _HITS_CACHE and (
                len(_HITS_CACHE) >= _HITS_CACHE_MAX_ENTRIES
                or _HITS_CACHE_CHARS + chars > _HITS_CACHE_MAX_CHARS
            ):
                _, (old_chars, _) = _HITS_CACHE.popitem(last=False)
                _HITS_CACHE_CHARS -= old_chars
            _HITS_CACHE[key] = (chars, dict(result))
            _HITS_CACHE_CHARS += chars
    return result


def clear_search_hit_cache() -> None:
    """本文ヒットのキャッシュを捨てる（テスト・DB差し替え用）。"""
    global _HITS_CACHE_CHARS
    with _HITS_CACHE_LOCK:
        _HITS_CACHE.clear()
        _HITS_CACHE_CHARS = 0
    with _VERSION_LOCK:
        for entry in _VERSION_CONNS.values():
            try:
                entry[1].close()
            except Exception:
                pass
        _VERSION_CONNS.clear()


# Hermes search
def _search_hermes_term_uncached(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """Search Hermes database for term."""
    if db_path is None:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
    
    if not os.path.exists(db_path):
        return {}
    
    try:
        conn = _search_read_connection(db_path)
        cursor = conn.cursor()
        
        # Check if FTS table exists
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts_trigram'"
        )
        fts_exists = cursor.fetchone() is not None
        
        if len(term) >= 3 and fts_exists:
            # Use FTS5 trigram search
            try:
                cursor.execute(
                    """
                    SELECT m.session_id, m.content
                    FROM messages_fts_trigram f
                    JOIN messages m ON m.id = f.rowid
                    WHERE messages_fts_trigram MATCH ?
                      AND m.active = 1
                      AND m.role IN ('user', 'assistant', 'gemini')
                    ORDER BY m.id DESC
                    """,
                    (_fts_phrase(term),)
                )
                
                # Process results
                results = {}
                for row in cursor.fetchall():
                    session_id = row[0]
                    content = row[1]
                    sid = f"hermes:{session_id}"
                    # 同じセッションで既に一致を採ったら（id 降順の先頭が勝つ）、
                    # 後続行は NFKC 検証を丸ごと省く（結果は同じ・GIL 保持も短くなる）。
                    if sid in results:
                        continue
                    # Verify content contains the term (FTS5 might have false positives)
                    if normalize_text(content).find(term) != -1:
                        results[sid] = content
                
                return results
            
            except Exception:
                # Fall back to LIKE search
                pass
        
        # LIKE fallback
        cursor.execute(
            """
            SELECT session_id, content
            FROM messages
            WHERE active = 1
              AND role IN ('user', 'assistant', 'gemini')
              AND content LIKE ? ESCAPE '\\'
            ORDER BY id DESC
            """,
            (_like_pattern(term),)
        )
        
        results = {}
        for row in cursor.fetchall():
            session_id = row[0]
            content = row[1]
            sid = f"hermes:{session_id}"
            if sid not in results:
                results[sid] = content
        
        return results
    
    except Exception:
        return {}

def search_hermes_term(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """Search Hermes database for term（B147: DB変化トークン付きキャッシュ）。"""
    if db_path is None:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
    return _cached_term_search("hermes", db_path, term, lambda: _search_hermes_term_uncached(term, db_path))


def default_search_db_path() -> str:
    """Get default search DB path."""
    env_path = os.environ.get("AGENT_INBOX_SEARCH_DB")
    if env_path:
        return os.path.expanduser(env_path)
    state_db_path = default_state_db_path()
    return os.path.join(os.path.dirname(state_db_path), "search_index.db")


# Agy Search Index
class AgySearchIndex:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or default_search_db_path()
        self.lock = threading.Lock()
        self._ensure_db_initialized()
    
    def default_search_db_path(self) -> str:
        """Get default search DB path."""
        return default_search_db_path()
    
    def _ensure_db_initialized(self):
        """Initialize database with required tables."""
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA journal_mode=WAL")  # Enable WAL mode
            
            # Create tables if they don't exist
            conn.execute("""
                CREATE TABLE IF NOT EXISTS indexed_files (
                    conversation_id TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL
                )
            """)
            
            conn.execute("""
                CREATE TABLE IF NOT EXISTS agy_docs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL
                )
            """)
            
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agy_docs_cid ON agy_docs(conversation_id)")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS search_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            # B145: 旧スキーマ（生の本文を trigram に載せるだけ）からの移行。
            # メタが付いていなければパディング済み本文で FTS を作り直す。
            row = conn.execute(
                "SELECT value FROM search_meta WHERE key = 'agy_fts_padding'"
            ).fetchone()
            if not row or row[0] != "1":
                conn.execute("DROP TABLE IF EXISTS agy_docs_fts")
                conn.execute("""
                    CREATE VIRTUAL TABLE agy_docs_fts USING fts5(
                        content,
                        tokenize='trigram'
                    )
                """)
                docs = conn.execute("SELECT id, content FROM agy_docs").fetchall()
                conn.executemany(
                    "INSERT INTO agy_docs_fts(rowid, content) VALUES (?, ?)",
                    ((doc_id, _agy_pad_content(content)) for doc_id, content in docs if content),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO search_meta(key, value) VALUES ('agy_fts_padding', '1')"
                )

            conn.commit()
            conn.close()
    
    def _extract_transcript_docs(self, transcript_path: str) -> List[Tuple[str, str]]:
        """Extract user and assistant message documents from a transcript.jsonl file."""
        docs: List[Tuple[str, str]] = []
        try:
            with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(d, dict):
                        continue
                    msg_type = d.get("type")
                    if msg_type == "USER_INPUT":
                        raw_content = d.get("content") or ""
                        if not isinstance(raw_content, str):
                            raw_content = str(raw_content)
                        m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", raw_content, re.DOTALL)
                        extracted = m.group(1).strip() if m else raw_content.strip()
                        if extracted:
                            docs.append(("user", extracted))
                    elif msg_type == "PLANNER_RESPONSE":
                        text = d.get("response") or d.get("content") or ""
                        if not isinstance(text, str):
                            text = str(text)
                        text = text.strip()
                        if text:
                            docs.append(("assistant", text))
        except Exception:
            pass
        return docs
    
    def _scan_transcripts(self, brain_dir: str) -> Dict[str, Tuple[float, int]]:
        """brain_dir 直下の会話ディレクトリを1パスで舐め、transcript の (mtime, size) を返す。

        B153: `?q=` のたびに走る 654 会話の stat が検索最大の単一コスト（実測 2.3ms）。
        brain_dir を dir_fd で開き、相対パス + join を使わずに stat する（実測 1.3ms）。
        検出条件（mtime と size）・対象ファイルは従来どおり。
        """
        scans: Dict[str, Tuple[float, int]] = {}
        dir_fd = os.open(brain_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with os.scandir(dir_fd) as it:
                for entry in it:
                    try:
                        if not entry.is_dir():
                            continue
                        st = os.stat(
                            entry.name + "/.system_generated/logs/transcript.jsonl",
                            dir_fd=dir_fd,
                        )
                    except OSError:
                        continue
                    scans[entry.name] = (st.st_mtime, st.st_size)
        finally:
            os.close(dir_fd)
        return scans

    def sync(self, brain_dir: Optional[str] = None) -> Dict[str, int]:
        """Sync index with brain directory."""
        if brain_dir is None:
            brain_dir = os.path.expanduser(os.environ.get("AGY_BRAIN_DIR", "~/.gemini/antigravity-cli/brain"))

        if not os.path.exists(brain_dir):
            return {"indexed": 0, "skipped": 0, "removed": 0}

        # B144: 旧実装は「listdir + isdir（全 conv）」「exists + stat（全 conv）」
        # 「exists（indexed な conv ごと）」と FS を3回舐め、変更があっても無くても
        # BEGIN/COMMIT を張っていた（実DB 654 conv で 7.2ms/検索）。
        # scandir + 1回の stat にまとめ、差分が無ければ書き込みトランザクションを
        # 一切張らずに返す（実測 2.3ms）。検出条件（mtime と size）と差分の適用は従来どおり。
        try:
            scans = self._scan_transcripts(brain_dir)
        except OSError:
            return {"indexed": 0, "skipped": 0, "removed": 0}

        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                cursor = conn.execute("SELECT conversation_id, mtime, size FROM indexed_files")
                indexed_files = {
                    row[0]: (row[1], row[2])
                    for row in cursor.fetchall()
                }

                changed: List[str] = []
                skipped = 0
                for cid in scans:
                    old = indexed_files.get(cid)
                    mtime, size = scans[cid]
                    if old is not None and old[0] == mtime and old[1] == size:
                        skipped += 1
                    else:
                        changed.append(cid)
                removed = [cid for cid in indexed_files if cid not in scans]

                if not changed and not removed:
                    return {"indexed": 0, "skipped": skipped, "removed": 0}

                conn.execute("BEGIN")

                for cid in removed:
                    conn.execute("DELETE FROM agy_docs_fts WHERE rowid IN (SELECT id FROM agy_docs WHERE conversation_id = ?)", (cid,))
                    conn.execute("DELETE FROM agy_docs WHERE conversation_id = ?", (cid,))
                    conn.execute("DELETE FROM indexed_files WHERE conversation_id = ?", (cid,))

                indexed = 0
                for cid in changed:
                    transcript_path = os.path.join(
                        brain_dir, cid, ".system_generated", "logs", "transcript.jsonl"
                    )
                    conn.execute("DELETE FROM agy_docs_fts WHERE rowid IN (SELECT id FROM agy_docs WHERE conversation_id = ?)", (cid,))
                    conn.execute("DELETE FROM agy_docs WHERE conversation_id = ?", (cid,))
                    conn.execute("DELETE FROM indexed_files WHERE conversation_id = ?", (cid,))

                    docs = self._extract_transcript_docs(transcript_path)
                    for role, content in docs:
                        if content:
                            conn.execute(
                                "INSERT INTO agy_docs (conversation_id, role, content) VALUES (?, ?, ?)",
                                (cid, role, content),
                            )

                    inserted = conn.execute(
                        "SELECT id, content FROM agy_docs WHERE conversation_id = ?",
                        (cid,),
                    ).fetchall()
                    conn.executemany(
                        "INSERT INTO agy_docs_fts (rowid, content) VALUES (?, ?)",
                        ((doc_id, _agy_pad_content(content)) for doc_id, content in inserted if content),
                    )
                    conn.execute(
                        "INSERT INTO indexed_files VALUES (?, ?, ?)",
                        (cid, scans[cid][0], scans[cid][1]),
                    )
                    indexed += 1

                conn.execute("COMMIT")
            finally:
                conn.close()

        return {"indexed": indexed, "skipped": skipped, "removed": len(removed)}

    def get_stats(self) -> Dict[str, int]:
        """Return indexed conversation/document counts and database file size."""
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conv_count = int(conn.execute("SELECT COUNT(*) FROM indexed_files").fetchone()[0])
                doc_count = int(conn.execute("SELECT COUNT(*) FROM agy_docs").fetchone()[0])
            finally:
                conn.close()
            db_size = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0
            return {
                "indexed_conversations": conv_count,
                "indexed_documents": doc_count,
                "db_size_bytes": db_size,
            }

    def rebuild(self, brain_dir: Optional[str] = None) -> Dict[str, int]:
        """Clear and rebuild the Agy search index from scratch."""
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute("DELETE FROM agy_docs_fts")
                conn.execute("DELETE FROM agy_docs")
                conn.execute("DELETE FROM indexed_files")
                conn.commit()
            finally:
                conn.close()
        sync_res = self.sync(brain_dir=brain_dir)
        stats = self.get_stats()
        return {
            "indexed": sync_res.get("indexed", 0),
            "skipped": sync_res.get("skipped", 0),
            "removed": sync_res.get("removed", 0),
            **stats,
        }

    def search_term(self, term: str, brain_dir: Optional[str] = None, auto_sync: bool = True) -> Dict[str, str]:
        """Search for term in index.

        B149: 検索結果を検索DBの変化トークン付きで再利用する（B147 の hermes/opencode と同型）。
        sync は毎回走らせる（brain_dir の変化を検知して DB を更新するため）が、DB が
        前回から１バイトも変わっていなければ FTS 検索の結果は同じなのでキャッシュを返す。
        """
        if auto_sync:
            self.sync(brain_dir)
        return _cached_term_search("agy", self.db_path, term, lambda: self._search_term_uncached(term))

    def _search_term_uncached(self, term: str) -> Dict[str, str]:
        with self.lock:
            conn = _search_read_connection(self.db_path)
            
            results = {}
            
            # B145: パディング済み FTS は 2文字以上の語ならすべて索引で引ける。
            # 一致判定は trigram の完全部分列なので LIKE と同値（実DBで多数の語を比較済み）。
            if len(term) >= 2 and _AGY_PAD_SEP not in term:
                try:
                    rows = conn.execute(
                        """
                        SELECT d.conversation_id, MAX(d.id)
                        FROM agy_docs_fts f
                        JOIN agy_docs d ON d.id = f.rowid
                        WHERE agy_docs_fts MATCH ?
                        GROUP BY d.conversation_id
                        """,
                        (_agy_pad_term(term),),
                    ).fetchall()
                    contents: Dict[int, str] = {}
                    ids = [doc_id for _, doc_id in rows]
                    for start in range(0, len(ids), 400):
                        chunk = ids[start:start + 400]
                        placeholders = ",".join("?" * len(chunk))
                        for doc_id, content in conn.execute(
                            f"SELECT id, content FROM agy_docs WHERE id IN ({placeholders})",
                            chunk,
                        ).fetchall():
                            contents[doc_id] = content
                    # 従来の ORDER BY id DESC → セッションごと最初の1件と同じ順・同じ値を返す
                    for conversation_id, doc_id in sorted(rows, key=lambda r: -r[1]):
                        sid = f"agy:{conversation_id}"
                        if sid not in results:
                            results[sid] = contents.get(doc_id, "")
                    return results
                except Exception:
                    results = {}

            # 2文字未満・セパレータを含む語・FTS 失敗時のフォールバック
            if not results:
                cursor = conn.execute(
                    """
                    SELECT conversation_id, content
                    FROM agy_docs
                    WHERE content LIKE ? ESCAPE '\\'
                    ORDER BY id DESC
                    """,
                    (_like_pattern(term),)
                )
                
                for row in cursor.fetchall():
                    conversation_id = row[0]
                    content = row[1]
                    sid = f"agy:{conversation_id}"
                    if sid not in results:
                        results[sid] = content
            
            return results

# Global singleton for AgySearchIndex
_agy_search_index = None
_aga_search_index_path = None

def get_agy_search_index() -> AgySearchIndex:
    """Get or create singleton AgySearchIndex."""
    global _agy_search_index, _aga_search_index_path
    resolved = default_search_db_path()
    if _agy_search_index is None or _aga_search_index_path != resolved:
        # Reinitialize if path changed
        _aga_search_index_path = resolved
        _agy_search_index = AgySearchIndex(resolved)
    return _agy_search_index

# B142: opencode の part.data は JSON オブジェクトで、結果に寄与しうる行（`$.text` を
# 持つ行）は JSON の先頭付近に `"text"` キーがある（実DB 2,519行すべて先頭 24バイト以内、
# 最初の 64バイトを見れば取りこぼし 0・tool 行の誤通過 0）。先頭 64文字だけの走査は
# 不一致なら数バイトで終わるので、36MB の tool パートを全量 LIKE せずに済む。
# 誤通過（`"text"` が先頭付近にあるだけの tool 行）は従来どおり json_extract が NULL を
# 返すので結果は変わらない。取りこぼしは `"text"` キーが 64バイトより後ろにある JSON のみ。
# 候補の上位 2000行 は「全 part の一致」から「text 行の一致」になり、一致が 2000件を
# 超える語では text の発話が古いセッションも拾える（従来の上位集合）。実DBの重い語
# (the/th/a/e/ok) を含む 15語で /threads?q= の API 応答はバイト一致を確認。
_OPENCODE_TEXT_PART_PREFILTER = "(substr(data, 1, 64) LIKE '%\"text\"%')"


def _search_opencode_term_uncached(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """OpenCode の part テーブルを LIKE 走査して term を含む発話を拾う。"""
    if db_path is None:
        db_path = os.path.expanduser(
            os.environ.get("OPENCODE_DB", "~/.local/share/opencode/opencode.db")
        )
    if not term or not os.path.exists(db_path):
        return {}
    # B129: 従来は `part.data`（実DBで 17MB/2000行）を Python に持ってきて
    # 1行ずつ json.loads していた（実測 107.6ms）。必要なのは `text` フィールドだけなので
    # SQLite 側の json_extract で抜く（同条件で 45.1ms、抽出結果は同一）。
    # data が壊れた JSON だと json_extract はクエリごと失敗するので、
    # その時だけ従来の Python パースへフォールバックする（結果は同じ）。
    rows = None
    try:
        # B144: 接続はスレッドローカルで再利用（+ mmap）。実測 18.2ms → 12.8ms。
        conn = _search_read_connection(db_path)
        # B141: 時間順の並び替えは軽量な rowid だけで行い、json_extract は並び替え後に実行する
        # （旧実装は 17MB の data を含む行を並び替えてから text を展開していた）
        # B142: 候補行を text パートだけに絞る。part は 36MB/13,142行のうち 33MB が
        # tool パート（3,052行）で `$.text` を持たない＝結果に寄与しないのに、
        # 全量 LIKE 走査されていた（実DBコピー実測: opencode 検索 44ms のうち約 24ms）。
        # `$.text` を持つ行の data は必ず `{"type":"text"...` か `{"text":...` で
        # 始まる（実DB 13,142行で例外 0）ので、接頭辞だけの LIKE（不一致なら数バイトで
        # 打ち切り）を先に評価させ、該当行だけを全量 LIKE する。
        rows = conn.execute(
            "SELECT p.session_id, json_extract(p.data, '$.text') "
            "FROM (SELECT rowid AS rid FROM part WHERE "
            + _OPENCODE_TEXT_PART_PREFILTER +
            " AND data LIKE ? "
            "ORDER BY time_created DESC LIMIT 2000) t "
            "JOIN part p ON p.rowid = t.rid",
            (f"%{term}%",),
        ).fetchall()
    except Exception:
        rows = None
    if rows is None:
        try:
            conn = _search_read_connection(db_path)
            raw_rows = conn.execute(
                "SELECT p.session_id, p.data "
                "FROM (SELECT rowid AS rid FROM part WHERE "
                + _OPENCODE_TEXT_PART_PREFILTER +
                " AND data LIKE ? "
                "ORDER BY time_created DESC LIMIT 2000) t "
                "JOIN part p ON p.rowid = t.rid",
                (f"%{term}%",),
            ).fetchall()
        except Exception:
            return {}
        rows = []
        for sid, raw in raw_rows:
            try:
                data = json.loads(raw or "{}")
            except Exception:
                continue
            rows.append((sid, data.get("text") if isinstance(data, dict) else None))
    results: Dict[str, str] = {}
    for sid, text in rows:
        if isinstance(text, str) and term in normalize_text(text):
            key = f"opencode:{sid}"
            if key not in results or len(text) > len(results[key]):
                results[key] = text
    return results

def search_opencode_term(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """OpenCode の part テーブルを LIKE 走査して term を含む発話を拾う（B147: キャッシュ付き）。"""
    if db_path is None:
        db_path = os.path.expanduser(
            os.environ.get("OPENCODE_DB", "~/.local/share/opencode/opencode.db")
        )
    return _cached_term_search("opencode", db_path, term, lambda: _search_opencode_term_uncached(term, db_path))


# Thread search function
class ThreadSearchMatches:
    """検索の「一致判定」結果。スニペットは呼び出し側がページ分だけ組み立てる（B129）。"""

    __slots__ = ("terms", "matched_ids", "best_body_hit")

    def __init__(self, terms: List[str], matched_ids: Optional[Set[str]], best_body_hit: Dict[str, str]):
        self.terms = terms
        self.matched_ids = matched_ids
        self.best_body_hit = best_body_hit


# B141: 検索ホットパスの本文検索は 3 エージェントに独立であり、SQLite の処理中は GIL を離す。
# 毎タームで並行に実行し、合流には従来通り "hermes" -> "opencode" -> "agy" の順で重ねる。
_SEARCH_EXECUTOR: Optional[ThreadPoolExecutor] = None


def _get_search_executor() -> ThreadPoolExecutor:
    global _SEARCH_EXECUTOR
    if _SEARCH_EXECUTOR is None:
        _SEARCH_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="inbox-search")
    return _SEARCH_EXECUTOR


def _sync_and_search_agy(active_agy_index, term: str) -> Dict[str, str]:
    """agy インデックスの同期と検索を同じワーカーで順に行う（B144）。"""
    active_agy_index.sync()
    return active_agy_index.search_term(term, None, False)


def _search_body_hits(
    term: str,
    enabled_agents: Set[str],
    active_agy_index,
    sync_agy: bool = True,
) -> Dict[str, str]:
    """3 エージェントの本文検索を並行に実行し、旧来の順番でまとめる。

    B144: agy の同期は以前は並行実行の前に1件だけ直列で走っており、その間
    hermes/opencode が待たされていた（実測 7.2ms）。同期は agy 検索の直前なら
    必ず走るので、同じワーカー内で順に実行して並行に隠す。検索結果は変わらない。
    """
    executor = _get_search_executor()
    futures = []
    if "hermes" in enabled_agents:
        futures.append(executor.submit(search_hermes_term, term))
    if "opencode" in enabled_agents:
        futures.append(executor.submit(search_opencode_term, term))
    if active_agy_index is not None:
        if sync_agy:
            futures.append(executor.submit(_sync_and_search_agy, active_agy_index, term))
        else:
            futures.append(executor.submit(active_agy_index.search_term, term, None, False))
    body_hits: Dict[str, str] = {}
    for fut in futures:
        body_hits.update(fut.result())
    return body_hits


def search_thread_matches(
    threads: List[ThreadSummary],
    q: str,
    enabled_agents: Set[str],
    agy_index: Optional[AgySearchIndex] = None,
    meta_norm: Optional[Dict[str, str]] = None,
) -> ThreadSearchMatches:
    """どのスレッドが q に一致するかだけを求める（本文 snippet は作らない）。

    一覧は 150 件しか返さないのに、従来はヒットした全スレッド（実DB の `?q=the` で
    1263 件）ぶん snippet を組み立てていた。抽出は返すページだけで足りるので、
    ここでは一致判定と「スレッドごとの最長ボディヒット」までに留める。
    """
    terms = parse_query_terms(q)
    if not terms:
        return ThreadSearchMatches([], None, {})

    # Normalize metadata (B151: content-keyed cache; see normalized_thread_meta)
    if meta_norm is None:
        meta_norm = {t.id: normalized_thread_meta(t) for t in threads}

    # Sync Agy index once per query (B144: 初回タームの本文検索ワーカーで並行に走らせる)
    active_agy_index = None
    if "agy" in enabled_agents:
        active_agy_index = agy_index or get_agy_search_index()

    # Track hits for each term
    matched_ids = None
    best_body_hit = {}

    for index, term in enumerate(terms):
        # Check metadata hits
        meta_hits = {t.id for t in threads if term in meta_norm[t.id]}

        # Search body content
        body_hits = _search_body_hits(term, enabled_agents, active_agy_index, sync_agy=(index == 0))

        # Combine hits
        term_hits = meta_hits.union(set(body_hits.keys()))

        if matched_ids is None:
            matched_ids = term_hits
        else:
            matched_ids &= term_hits

        # Track best body hit for each thread
        for tid, content in body_hits.items():
            if tid not in best_body_hit or len(content) > len(best_body_hit[tid]):
                best_body_hit[tid] = content

        # B207: AND 検索なので、交差が空になった後の語は一致を増やせない。
        # 残りの語の本文検索（2文字語で1語あたり数十ms）を打ち切る。
        if not matched_ids:
            break

    return ThreadSearchMatches(terms, matched_ids, best_body_hit)


def apply_body_snippets(
    threads: List[ThreadSummary],
    matches: ThreadSearchMatches,
) -> List[ThreadSummary]:
    """一致したスレッドの snippet をボディヒットから差し替える（順序・件数は変えない）。"""
    if not matches.terms:
        return threads
    result_threads = []
    for t in threads:
        if t.id in matches.best_body_hit:
            new_thread = t.model_copy(update={"snippet": extract_snippet(matches.best_body_hit[t.id], matches.terms)})
        else:
            new_thread = t
        result_threads.append(new_thread)
    return result_threads


def search_threads(threads: List[ThreadSummary], q: str, enabled_agents: Set[str], agy_index: Optional[AgySearchIndex] = None) -> List[ThreadSummary]:
    """Search threads across metadata and body content."""
    matches = search_thread_matches(threads, q, enabled_agents, agy_index)
    if not matches.terms:
        return threads
    filtered = [
        t for t in threads
        if matches.matched_ids is not None and t.id in matches.matched_ids
    ]
    return apply_body_snippets(filtered, matches)
