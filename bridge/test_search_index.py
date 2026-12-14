#!/usr/bin/env python3
"""
Standalone test script for search_index.py functionality.
"""

import tempfile
import os
import sqlite3
import sys
import shutil

# Add the main directory to path
sys.path.insert(0, '/home/kirin/workspace/agent-inbox')

# Test the functions directly from the module
def test_normalize_and_parse_terms():
    import bridge.agent_inbox_bridge.search_index as search_index
    
    # Test normalize_text
    assert search_index.normalize_text("Hello World") == "hello world"
    assert search_index.normalize_text("Ｈｅｌｌｏ　Ｗｏｒｌｄ") == "hello world"
    print("✓ normalize_text tests passed")
    
    # Test parse_query_terms with full-width space and NFKC normalization
    assert search_index.parse_query_terms("hello world") == ["hello", "world"]
    assert search_index.parse_query_terms(" hello   world  ") == ["hello", "world"]
    assert search_index.parse_query_terms("hello world") == ["hello", "world"]  # Full-width space
    assert search_index.parse_query_terms("hello hello world") == ["hello", "world"]
    assert search_index.parse_query_terms("HELLO World") == ["hello", "world"]
    
    # Test NFKC normalization with full-width characters
    assert search_index.parse_query_terms("ＡＢＣ　１２３") == ["abc", "123"]
    
    print("✓ normalize_and_parse_terms tests passed")


def test_extract_snippet():
    import bridge.agent_inbox_bridge.search_index as search_index
    
    # Test with long text and snippet around middle hit
    text = "This is a sample text for testing purposes."
    terms = ["sample", "testing"]
    snippet = search_index.extract_snippet(text, terms, 5, 10)
    assert "sample" in snippet
    assert "…" in snippet  # Should have ellipsis
    
    # Test with no matches
    text = "This is a sample text for testing purposes."
    terms = ["nonexistent"]
    snippet = search_index.extract_snippet(text, terms, 5, 10)
    assert "…" in snippet  # Should have ellipsis
    
    print("✓ extract_snippet tests passed")


def test_search_hermes_term_fts_and_like():
    import bridge.agent_inbox_bridge.search_index as search_index
    
    # Create a temporary database for testing
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = os.path.join(tmp_dir, "test.db")
        
        # Create test database with FTS5 trigram table
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, active INTEGER, role TEXT)")
        conn.execute("CREATE TABLE messages_fts_trigram (rowid INTEGER, content TEXT)")
        
        # Insert test data
        conn.execute("INSERT INTO messages VALUES (1, 'session1', 'Hello world', 1, 'user')")
        conn.execute("INSERT INTO messages VALUES (2, 'session2', 'Another message', 1, 'assistant')")
        conn.execute("INSERT INTO messages_fts_trigram VALUES (1, 'Hello world')")
        conn.execute("INSERT INTO messages_fts_trigram VALUES (2, 'Another message')")
        conn.commit()
        conn.close()
        
        # Test FTS5 trigram search with 3+ characters (should work)
        result = search_index.search_hermes_term("hello", db_path)
        assert "hermes:session1" in result
        assert result["hermes:session1"] == "Hello world"
        
        # Test LIKE search with 2 characters (should fall back)
        result = search_index.search_hermes_term("he", db_path)
        assert "hermes:session1" in result
        assert result["hermes:session1"] == "Hello world"
        
        # Test active=0 and role='tool' exclusion
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO messages VALUES (3, 'session3', 'Inactive message', 0, 'user')")
        conn.execute("INSERT INTO messages VALUES (4, 'session4', 'Tool message', 1, 'tool')")
        conn.commit()
        conn.close()
        
        # Should not include inactive or tool messages
        result = search_index.search_hermes_term("message", db_path)
        assert "hermes:session3" not in result  # Should not include inactive
        assert "hermes:session4" not in result  # Should not include tool role
    
    print("✓ search_hermes_term_fts_and_like tests passed")


def test_agy_search_index_incremental_sync():
    import bridge.agent_inbox_bridge.search_index as search_index
    
    # Create temporary directories for testing
    with tempfile.TemporaryDirectory() as tmp_dir:
        brain_dir = os.path.join(tmp_dir, "brain")
        search_db = os.path.join(tmp_dir, "search.db")
        
        # Create brain directory structure
        os.makedirs(brain_dir)
        
        conv_id = "test_conversation"
        conv_dir = os.path.join(brain_dir, conv_id)
        logs_dir = os.path.join(conv_dir, ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)
        
        # Create transcript file
        transcript_file = os.path.join(logs_dir, "transcript.jsonl")
        with open(transcript_file, "w") as f:
            f.write('{"type":"USER_INPUT","content":"This is a test message"}\n')
            f.write('{"type":"PLANNER_RESPONSE","content":"This is a response"}\n')
        
        # Create index
        index = search_index.AgySearchIndex(search_db)
        
        # Test initial sync - should index 1 file
        stats = index.sync(brain_dir)
        assert stats["indexed"] == 1
        assert stats["skipped"] == 0
        assert stats["removed"] == 0
        
        # Test sync again - should skip because no changes
        stats = index.sync(brain_dir)
        assert stats["indexed"] == 0
        assert stats["skipped"] == 1
        assert stats["removed"] == 0
        
        # Add new content to transcript
        with open(transcript_file, "w") as f:
            f.write('{"type":"USER_INPUT","content":"This is a test message"}\n')
            f.write('{"type":"PLANNER_RESPONSE","content":"This is a response"}\n')
            f.write('{"type":"PLANNER_RESPONSE","content":"New content added"}\n')
        
        # Sync again - should index 1 file because content changed
        stats = index.sync(brain_dir)
        assert stats["indexed"] == 1
        assert stats["skipped"] == 0
        assert stats["removed"] == 0
        
        # Remove the conversation directory entirely
        os.remove(transcript_file)
        shutil.rmtree(conv_dir)
        
        # Sync again - should remove 1 file
        stats = index.sync(brain_dir)
        assert stats["indexed"] == 0
        assert stats["skipped"] == 0
        assert stats["removed"] == 1
    
    print("✓ agy_search_index_incremental_sync tests passed")


def test_search_threads_cross_and_and_snippet(tmp_path, monkeypatch):
    from agent_inbox_bridge import search_index
    from agent_inbox_bridge.models import ThreadSummary

    brain_dir = tmp_path / "brain"
    conv_dir = brain_dir / "conv1" / ".system_generated" / "logs"
    conv_dir.mkdir(parents=True)
    (conv_dir / "transcript.jsonl").write_text(
        '{"type":"USER_INPUT","content":"<USER_REQUEST>Play アプリ内更新を実装して</USER_REQUEST>"}\n'
        '{"type":"PLANNER_RESPONSE","content":"Google Play Flexible In-App Updates API を追加しました。"}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "empty_hermes.db"))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(brain_dir))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search.db"))

    threads = [
        ThreadSummary(
            id="agy:conv1",
            agent="agy",
            external_id="conv1",
            title="Agent Inbox リリース作業",
            snippet="最後の短い要約",
            status="idle",
            workspace="/home/kirin/workspace/agent-inbox",
            updated_at="2026-12-09T00:00:00Z",
            unread=False,
            starred=False,
            archived=False,
            labels=[],
            message_count=2,
        ),
        ThreadSummary(
            id="agy:conv2",
            agent="agy",
            external_id="conv2",
            title="別の話題",
            snippet="関係ない内容",
            status="idle",
            workspace="/home/kirin/workspace/other",
            updated_at="2026-12-09T00:00:00Z",
            unread=False,
            starred=False,
            archived=False,
            labels=[],
            message_count=1,
        ),
    ]

    # タイトル語 ("リリース") + 本文語 ("Flexible") のクロス AND 検索
    result = search_index.search_threads(threads, "リリース Flexible", {"agy", "hermes"})
    assert len(result) == 1
    assert result[0].id == "agy:conv1"
    assert "Flexible" in result[0].snippet

    # メタデータのみ一致しても KeyError にならないこと
    meta_only = search_index.search_threads(threads, "別の話題", {"agy", "hermes"})
    assert len(meta_only) == 1
    assert meta_only[0].id == "agy:conv2"

    # 1語目が 0 件の AND 検索が必ず 0 件になること
    empty_res = search_index.search_threads(threads, "存在しないワード リリース", {"agy", "hermes"})
    assert len(empty_res) == 0




def test_search_hermes_term_includes_gemini_role():
    import bridge.agent_inbox_bridge.search_index as search_index

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = os.path.join(tmp_dir, "test_gemini.db")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, active INTEGER, role TEXT)")
        conn.execute("CREATE VIRTUAL TABLE messages_fts_trigram USING fts5(content, tokenize='trigram')")
        conn.execute("INSERT INTO messages VALUES (1, 's_gem', 'Gemini wireless_note here', 1, 'gemini')")
        conn.execute("INSERT INTO messages_fts_trigram (rowid, content) VALUES (1, 'Gemini wireless_note here')")
        conn.commit()
        conn.close()

        # FTS5 (>= 3 chars)
        res_fts = search_index.search_hermes_term("wireless", db_path)
        assert "hermes:s_gem" in res_fts

        # LIKE fallback (< 3 chars)
        res_like = search_index.search_hermes_term("ge", db_path)
        assert "hermes:s_gem" in res_like

        # Underscore literal match via _like_pattern (should not act as wildcard)
        res_us = search_index.search_hermes_term("wireless_note", db_path)
        assert "hermes:s_gem" in res_us


def test_agy_search_index_removes_stale_fts_entries_on_update():
    import bridge.agent_inbox_bridge.search_index as search_index

    with tempfile.TemporaryDirectory() as tmp_dir:
        brain_dir = os.path.join(tmp_dir, "brain")
        search_db = os.path.join(tmp_dir, "search.db")
        logs_dir = os.path.join(brain_dir, "conv_update", ".system_generated", "logs")
        os.makedirs(logs_dir, exist_ok=True)

        transcript_file = os.path.join(logs_dir, "transcript.jsonl")
        with open(transcript_file, "w", encoding="utf-8") as f:
            f.write('{"type":"USER_INPUT","content":"oldkeyword123 alpha"}\n')

        index = search_index.AgySearchIndex(search_db)
        stats1 = index.sync(brain_dir)
        assert stats1["indexed"] == 1
        assert "agy:conv_update" in index.search_term("oldkeyword123", auto_sync=False)

        with open(transcript_file, "w", encoding="utf-8") as f:
            f.write('{"type":"USER_INPUT","content":"newkeyword456 beta extra"}\n')
        st = os.stat(transcript_file)
        os.utime(transcript_file, (st.st_atime + 10, st.st_mtime + 10))

        stats2 = index.sync(brain_dir)
        assert stats2["indexed"] == 1
        assert "agy:conv_update" in index.search_term("newkeyword456", auto_sync=False)
        assert index.search_term("oldkeyword123", auto_sync=False) == {}

        # Verify raw FTS table also has zero stale rows for oldkeyword123
        # (B145: FTS は文字間にセパレータを挟んだパディング本文で索引している)
        conn = sqlite3.connect(search_db)
        padded_query = search_index._agy_pad_term("oldkeyword123")
        stale_cnt = conn.execute(
            "SELECT COUNT(*) FROM agy_docs_fts WHERE agy_docs_fts MATCH ?",
            (padded_query,),
        ).fetchone()[0]
        fresh_cnt = conn.execute(
            "SELECT COUNT(*) FROM agy_docs_fts WHERE agy_docs_fts MATCH ?",
            (search_index._agy_pad_term("newkeyword456"),),
        ).fetchone()[0]
        conn.close()
        assert stale_cnt == 0
        assert fresh_cnt > 0


if __name__ == "__main__":
    # Run tests manually if needed
    pass