import json
import os
import re
import sqlite3
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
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
# 上限を切る（超過分はキャッシュせず毎回計算するだけ）。
_NORM_CACHE: Dict[str, str] = {}
_NORM_CACHE_CHARS = 0
_NORM_CACHE_MAX_CHARS = 8_000_000
_NORM_CACHE_MAX_ENTRIES = 20_000


def clear_normalize_cache() -> None:
    """メモ化を捨てる（テスト・DB差し替え用）。"""
    global _NORM_CACHE_CHARS
    _NORM_CACHE.clear()
    _NORM_CACHE_CHARS = 0


def normalize_text(text: str) -> str:
    """Normalize text using NFKC normalization and lowercase."""
    global _NORM_CACHE_CHARS
    if not text:
        return ""
    cached = _NORM_CACHE.get(text)
    if cached is not None:
        return cached
    normalized = unicodedata.normalize("NFKC", text).lower()
    if (
        len(_NORM_CACHE) < _NORM_CACHE_MAX_ENTRIES
        and _NORM_CACHE_CHARS + len(text) <= _NORM_CACHE_MAX_CHARS
    ):
        _NORM_CACHE[text] = normalized
        _NORM_CACHE_CHARS += len(text)
    return normalized

def parse_query_terms(q: str) -> List[str]:
    """Parse query terms from text, removing duplicates while preserving order."""
    normalized = normalize_text(q)
    terms = re.split(r"\s+", normalized)
    # Remove empty strings and deduplicate while preserving order
    seen = set()
    result = []
    for term in terms:
        if term and term not in seen:
            result.append(term)
            seen.add(term)
    return result

def extract_snippet(text: str, terms: List[str], radius_before: int = 30, radius_after: int = 55) -> str:
    """Extract snippet from text around matching terms."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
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

# Hermes search
def search_hermes_term(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
    """Search Hermes database for term."""
    if db_path is None:
        db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
    
    if not os.path.exists(db_path):
        return {}
    
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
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
                    
                    # Verify content contains the term (FTS5 might have false positives)
                    if normalize_text(content).find(term) != -1:
                        sid = f"hermes:{session_id}"
                        if sid not in results:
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
    finally:
        try:
            conn.close()
        except Exception:
            pass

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
                CREATE VIRTUAL TABLE IF NOT EXISTS agy_docs_fts USING fts5(
                    content, 
                    tokenize='trigram'
                )
            """)
            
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
    
    def sync(self, brain_dir: Optional[str] = None) -> Dict[str, int]:
        """Sync index with brain directory."""
        if brain_dir is None:
            brain_dir = os.path.expanduser(os.environ.get("AGY_BRAIN_DIR", "~/.gemini/antigravity-cli/brain"))
        
        if not os.path.exists(brain_dir):
            return {"indexed": 0, "skipped": 0, "removed": 0}
        
        # Get list of conversations
        conv_dirs = []
        for item in os.listdir(brain_dir):
            item_path = os.path.join(brain_dir, item)
            if os.path.isdir(item_path):
                conv_dirs.append(item)
        
        # Get current indexed files
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            
            conn.execute("BEGIN")
            
            # Get current indexed files
            cursor = conn.execute("SELECT conversation_id, mtime, size FROM indexed_files")
            indexed_files = {
                row[0]: (row[1], row[2]) 
                for row in cursor.fetchall()
            }
            
            # Process each conversation
            indexed = 0
            skipped = 0
            removed = 0
            
            # Remove files that no longer exist
            for cid in list(indexed_files.keys()):
                if not os.path.exists(os.path.join(brain_dir, cid, ".system_generated", "logs", "transcript.jsonl")):
                    conn.execute("DELETE FROM agy_docs_fts WHERE rowid IN (SELECT id FROM agy_docs WHERE conversation_id = ?)", (cid,))
                    conn.execute("DELETE FROM agy_docs WHERE conversation_id = ?", (cid,))
                    conn.execute("DELETE FROM indexed_files WHERE conversation_id = ?", (cid,))
                    removed += 1
            
            # Process new/modified files
            for cid in conv_dirs:
                transcript_path = os.path.join(brain_dir, cid, ".system_generated", "logs", "transcript.jsonl")
                if not os.path.exists(transcript_path):
                    continue
                
                stat_info = os.stat(transcript_path)
                current_mtime = stat_info.st_mtime
                current_size = stat_info.st_size
                
                if cid in indexed_files:
                    # Check if modified
                    old_mtime, old_size = indexed_files[cid]
                    if old_mtime == current_mtime and old_size == current_size:
                        skipped += 1
                        continue
                
                # Remove old records and insert new ones
                conn.execute("DELETE FROM agy_docs_fts WHERE rowid IN (SELECT id FROM agy_docs WHERE conversation_id = ?)", (cid,))
                conn.execute("DELETE FROM agy_docs WHERE conversation_id = ?", (cid,))
                conn.execute("DELETE FROM indexed_files WHERE conversation_id = ?", (cid,))
                
                # Insert new docs
                docs = self._extract_transcript_docs(transcript_path)
                for role, content in docs:
                    if content:
                        conn.execute(
                            "INSERT INTO agy_docs (conversation_id, role, content) VALUES (?, ?, ?)",
                            (cid, role, content)
                        )
                
                # Insert into FTS table
                conn.execute(
                    "INSERT INTO agy_docs_fts (rowid, content) SELECT id, content FROM agy_docs WHERE conversation_id = ?",
                    (cid,)
                )
                
                # Insert into indexed files
                conn.execute(
                    "INSERT INTO indexed_files VALUES (?, ?, ?)",
                    (cid, current_mtime, current_size)
                )
                
                indexed += 1
            
            conn.execute("COMMIT")
            conn.close()
        
        return {"indexed": indexed, "skipped": skipped, "removed": removed}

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
        """Search for term in index."""
        if auto_sync:
            self.sync(brain_dir)
        
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            
            results = {}
            
            if len(term) >= 3:
                # Try FTS search
                try:
                    cursor = conn.execute(
                        """
                        SELECT d.conversation_id, d.content
                        FROM agy_docs_fts f
                        JOIN agy_docs d ON d.id = f.rowid
                        WHERE agy_docs_fts MATCH ?
                        ORDER BY d.id DESC
                        """,
                        (_fts_phrase(term),)
                    )
                    
                    for row in cursor.fetchall():
                        conversation_id = row[0]
                        content = row[1]
                        sid = f"agy:{conversation_id}"
                        if sid not in results:
                            results[sid] = content
                
                except Exception:
                    # Fall back to LIKE search
                    pass
            
            if not results:
                # LIKE fallback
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
            
            conn.close()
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


def search_opencode_term(term: str, db_path: Optional[str] = None) -> Dict[str, str]:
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
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        try:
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
        finally:
            conn.close()
    except Exception:
        rows = None
    if rows is None:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            try:
                raw_rows = conn.execute(
                    "SELECT p.session_id, p.data "
                    "FROM (SELECT rowid AS rid FROM part WHERE "
                    + _OPENCODE_TEXT_PART_PREFILTER +
                    " AND data LIKE ? "
                    "ORDER BY time_created DESC LIMIT 2000) t "
                    "JOIN part p ON p.rowid = t.rid",
                    (f"%{term}%",),
                ).fetchall()
            finally:
                conn.close()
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


def _search_body_hits(term: str, enabled_agents: Set[str], active_agy_index) -> Dict[str, str]:
    """3 エージェントの本文検索を並行に実行し、旧来の順番でまとめる。"""
    executor = _get_search_executor()
    futures = []
    if "hermes" in enabled_agents:
        futures.append(executor.submit(search_hermes_term, term))
    if "opencode" in enabled_agents:
        futures.append(executor.submit(search_opencode_term, term))
    if active_agy_index is not None:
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
) -> ThreadSearchMatches:
    """どのスレッドが q に一致するかだけを求める（本文 snippet は作らない）。

    一覧は 150 件しか返さないのに、従来はヒットした全スレッド（実DB の `?q=the` で
    1263 件）ぶん snippet を組み立てていた。抽出は返すページだけで足りるので、
    ここでは一致判定と「スレッドごとの最長ボディヒット」までに留める。
    """
    terms = parse_query_terms(q)
    if not terms:
        return ThreadSearchMatches([], None, {})

    # Normalize metadata
    meta_norm = {}
    for t in threads:
        labels_str = " ".join(t.labels or [])
        meta_norm[t.id] = normalize_text(f"{t.title} {t.custom_title or ''} {t.note or ''} {labels_str} {t.snippet} {t.workspace} {t.agent}")

    # Sync Agy index once per query
    active_agy_index = None
    if "agy" in enabled_agents:
        active_agy_index = agy_index or get_agy_search_index()
        active_agy_index.sync()

    # Track hits for each term
    matched_ids = None
    best_body_hit = {}

    for term in terms:
        # Check metadata hits
        meta_hits = {t.id for t in threads if term in meta_norm[t.id]}

        # Search body content
        body_hits = _search_body_hits(term, enabled_agents, active_agy_index)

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
