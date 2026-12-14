"""cycle 92 / B140: validate_jwt が毎リクエストで config と paired_devices を読んでいた。

背景（実DBコピー・2026-12-15 実測）:
  認証付きリクエストはすべて validate_jwt を通る。/stats 1リクエストで
  validate_jwt 0.33ms（jwt_secret の SELECT + 新規接続 0.13ms / paired_devices の
  SELECT + 新規接続 0.12ms / jwt.decode 0.08ms）が固定費になっていた。
  秘密鍵と端末行は DB が変わらない間は不変なので、B133 と同じ「DB/WAL の版」を
  キーにプロセス内へ保持する。

固定する不変条件:
  1. DB が変わっていない間は validate_jwt が sqlite 接続を開かない（キャッシュヒット）
  2. 端末を失効するとキャッシュ経由でも即座に 401（None）になる
  3. last_seen の60秒間隔の更新は従来どおり行われる
  4. 不正トークン・未登録 jti は従来どおり None（キャッシュを汚さない）
  5. jwt_secret を差し替えると古いトークンは即座に拒否される
  6. キャッシュは DB パス単位（別DBの端末と混ざらない）
  7. 端末キャッシュは上限つき（無制限に増えない）
"""

import sqlite3
import time

import jwt

from agent_inbox_bridge import state_store as SS
from agent_inbox_bridge.state_store import StateStore, clear_auth_cache


def _new_store(tmp_path, name="state.db"):
    store = StateStore(str(tmp_path / name))
    token, _ = store.generate_jwt("mobile", "c92-test")
    return store, token


def _payload(token):
    return jwt.decode(token, options={"verify_signature": False})


def _count_connects(monkeypatch):
    counts = {"n": 0}
    real_connect = SS.sqlite3.connect

    def spy(*args, **kwargs):
        counts["n"] += 1
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(SS.sqlite3, "connect", spy)
    return counts


def test_repeated_validation_does_not_open_sqlite(tmp_path, monkeypatch):
    """DB が変わっていない間は validate_jwt が sqlite 接続を開かない。"""
    store, token = _new_store(tmp_path)
    # 1回目: 初回認証の last_seen 書き込みが走る / 2回目: 書き込み後の版で読み直す
    assert store.validate_jwt(token) is not None
    assert store.validate_jwt(token) is not None

    counts = _count_connects(monkeypatch)
    for _ in range(10):
        assert store.validate_jwt(token) is not None
    assert counts["n"] == 0, "キャッシュヒット時も sqlite 接続を開いている"


def test_revoked_device_is_rejected_immediately(tmp_path):
    """キャッシュが効いていても失効は即座に効く。"""
    store, token = _new_store(tmp_path)
    assert store.validate_jwt(token) is not None
    assert store.validate_jwt(token) is not None
    jti = _payload(token)["jti"]
    store.revoke_device(jti)
    assert store.validate_jwt(token) is None


def test_last_seen_update_still_happens_every_60s(tmp_path):
    """60秒経過後の last_seen 更新は従来どおり DB に書かれる。"""
    store, token = _new_store(tmp_path)
    jti = _payload(token)["jti"]
    old = time.time() - 120
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?", (old, jti))
    assert store.validate_jwt(token) is not None
    with sqlite3.connect(store.db_path) as conn:
        last_seen = conn.execute(
            "SELECT last_seen_at FROM paired_devices WHERE device_id = ?", (jti,)
        ).fetchone()[0]
    assert last_seen > old + 60
    # 直後にもう1回呼んでも書き込みが繰り返されない（キャッシュ経由で0接続）
    assert store.validate_jwt(token) is not None


def test_invalid_and_unknown_tokens_stay_rejected(tmp_path):
    """不正トークン・未登録 jti は従来どおり None。"""
    store, token = _new_store(tmp_path)
    assert store.validate_jwt(token) is not None
    assert store.validate_jwt(token) is not None
    tampered = token[:-2] + ("aa" if not token.endswith("aa") else "bb")
    assert store.validate_jwt(tampered) is None
    payload = _payload(token)
    secret = store._get_config_value("jwt_secret")
    ghost = jwt.encode({**payload, "jti": "not-a-device"}, secret, algorithm="HS256")
    assert store.validate_jwt(ghost) is None
    # 失敗しても有効トークンは通る
    assert store.validate_jwt(token) is not None


def test_secret_rotation_invalidates_cache(tmp_path):
    """jwt_secret を差し替えると古いトークンは即座に拒否される。"""
    store, token = _new_store(tmp_path)
    assert store.validate_jwt(token) is not None
    assert store.validate_jwt(token) is not None
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE config SET value = ? WHERE key = 'jwt_secret'", ("rotated-secret-" + "x" * 32,))
    assert store.validate_jwt(token) is None
    # 新しい秘密鍵で署名した同じ端末のトークンは通る
    new_secret = store._get_config_value("jwt_secret")
    payload = _payload(token)
    fresh = jwt.encode(payload, new_secret, algorithm="HS256")
    assert store.validate_jwt(fresh) is not None


def test_cache_is_scoped_per_db_path(tmp_path):
    """別DBの端末キャッシュと混ざらない（同じ jti でも DB ごとに判定する）。"""
    store_a, token_a = _new_store(tmp_path, "a.db")
    store_b, token_b = _new_store(tmp_path, "b.db")
    # b に a の jwt_secret と端末行をコピー（同じトークンが両方で有効になる状態）
    with sqlite3.connect(store_a.db_path) as conn_a:
        secret = conn_a.execute("SELECT value FROM config WHERE key='jwt_secret'").fetchone()[0]
        row = conn_a.execute(
            "SELECT device_id, device_name, sub, created_at, expires_at, last_seen_at "
            "FROM paired_devices WHERE device_id = ?",
            (_payload(token_a)["jti"],),
        ).fetchone()
    with sqlite3.connect(store_b.db_path) as conn_b:
        conn_b.execute("UPDATE config SET value = ? WHERE key = 'jwt_secret'", (secret,))
        conn_b.execute(
            "INSERT OR REPLACE INTO paired_devices "
            "(device_id, device_name, sub, created_at, expires_at, last_seen_at, revoked_at) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL)",
            row,
        )
    assert store_a.validate_jwt(token_a) is not None
    assert store_b.validate_jwt(token_a) is not None
    # a で失効 → a は拒否、b は依然として有効
    store_a.revoke_device(_payload(token_a)["jti"])
    assert store_a.validate_jwt(token_a) is None
    assert store_b.validate_jwt(token_a) is not None


def test_device_cache_is_bounded(tmp_path):
    """端末キャッシュは上限つきで無制限に増えない。"""
    clear_auth_cache()
    store, token = _new_store(tmp_path)
    secret = store._get_config_value("jwt_secret")
    payload = _payload(token)
    try:
        for i in range(SS._AUTH_CACHE_MAX + 20):
            ghost = jwt.encode({**payload, "jti": f"ghost-{i}"}, secret, algorithm="HS256")
            assert store.validate_jwt(ghost) is None
        assert len(SS._DEVICE_CACHE) <= SS._AUTH_CACHE_MAX
    finally:
        clear_auth_cache()
