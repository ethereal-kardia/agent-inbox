"""Accept-Encoding の q 値パースの回帰テスト（継続モード・B193）。

旧実装は `if "q=0" in params: continue` で判定していたため:
- `gzip;q=0.9` / `gzip;q=0.5` / `gzip;q=0.001` を「拒否」と誤判定し、
  3.7x 小さく返せる応答を無圧縮で送っていた（性能劣化）。
- `gzip;q=0, *` のように gzip を明示的に拒否しつつワイルドカードだけ残すヘッダで
  逆に gzip を返していた（クライアントが解凍できず壊れる契約違反）。
- `*;q=0.1` も拒否と誤判定していた。

固定する契約: 明示的な `gzip` の q が `*` より優先。q は 0..1 の数値として解釈し、
0 の時だけ拒否。q が無ければ 1。
"""

from starlette.requests import Request

import agent_inbox_bridge.main as M
from test_bridge import _get_auth_headers, client  # noqa: F401
from test_response_compression import _seed_many_sessions


def _request(accept_encoding: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/threads",
            "headers": [(b"accept-encoding", accept_encoding.encode())],
            "query_string": b"",
            "server": ("test", 80),
            "scheme": "http",
        }
    )


def test_accepts_gzip_parses_qvalue_numerically():
    assert M._accepts_gzip(_request("gzip;q=0.9")) is True
    assert M._accepts_gzip(_request("gzip;q=0.5")) is True
    assert M._accepts_gzip(_request("gzip;q=1.0")) is True
    assert M._accepts_gzip(_request("gzip;q=0.001")) is True
    assert M._accepts_gzip(_request("gzip;q=0")) is False
    assert M._accepts_gzip(_request("gzip;q=0.000")) is False
    assert M._accepts_gzip(_request("gzip")) is True
    assert M._accepts_gzip(_request("identity")) is False


def test_accepts_gzip_prefers_explicit_gzip_over_wildcard():
    # gzip を明示的に拒否していれば * があっても返さない
    assert M._accepts_gzip(_request("gzip;q=0, *")) is False
    assert M._accepts_gzip(_request("gzip;q=0.0, deflate, *;q=1")) is False
    # * の q も数値として解釈する
    assert M._accepts_gzip(_request("*;q=0.1")) is True
    assert M._accepts_gzip(_request("*;q=0")) is False
    # gzip の q>0 が *;q=0 より優先
    assert M._accepts_gzip(_request("gzip;q=0.5, *;q=0")) is True


def test_http_gzip_qvalue_09_uses_cached_compression(client, monkeypatch):
    """q=0.9 は gzip 応答の手前（圧縮キャッシュ経路）でも受け入れられる。

    GZipMiddleware が後段で圧縮するため Content-Encoding だけでは判定できないので、
    独自の gzip 本文キャッシュ（`_gzip_compressed_body`）が呼ばれたことを見る。
    旧実装では False になり、ミドルウェア側で毎回再圧縮されていた。
    """
    _seed_many_sessions()
    headers = _get_auth_headers(client)
    identity = client.get(
        "/api/v1/threads",
        headers={**headers, "Accept-Encoding": "identity"},
        params={"limit": "150", "include_archived": "true"},
    )
    assert identity.status_code == 200
    assert len(identity.content) > 1024

    calls = {"count": 0}
    real = M._gzip_compressed_body

    def spy(body):
        calls["count"] += 1
        return real(body)

    monkeypatch.setattr(M, "_gzip_compressed_body", spy)
    packed = client.get(
        "/api/v1/threads",
        headers={**headers, "Accept-Encoding": "gzip;q=0.9"},
        params={"limit": "150", "include_archived": "true"},
    )
    assert packed.status_code == 200
    assert packed.headers.get("content-encoding") == "gzip"
    assert packed.content == identity.content
    assert calls["count"] >= 1


def test_http_explicit_gzip_rejection_overrides_wildcard(client):
    _seed_many_sessions()
    headers = _get_auth_headers(client)
    for accept_encoding in ("gzip;q=0, *", "gzip;q=0", "gzip;q=0.000", "identity"):
        refused = client.get(
            "/api/v1/threads",
            headers={**headers, "Accept-Encoding": accept_encoding},
            params={"limit": "150", "include_archived": "true"},
        )
        assert refused.status_code == 200, accept_encoding
        assert "content-encoding" not in {k.lower() for k in refused.headers}, accept_encoding
        assert len(refused.content) > 1024, accept_encoding
