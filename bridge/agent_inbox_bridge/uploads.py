import os
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import unquote

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB


def get_upload_dir() -> Path:
    env_dir = os.environ.get("AGENT_INBOX_UPLOAD_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".local" / "share" / "agent-inbox" / "uploads"


def sanitize_filename(raw_name: Optional[str]) -> str:
    decoded = unquote(raw_name or "").strip()
    base = os.path.basename(decoded.replace("\\", "/"))
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", "_", base).strip(" .")
    if not cleaned:
        return "upload.bin"
    if len(cleaned) > 120:
        stem, ext = os.path.splitext(cleaned)
        cleaned = f"{stem[:100]}{ext[:20]}"
    return cleaned


async def read_upload_body(request, max_bytes: Optional[int] = None) -> bytes:
    """アップロード本文を上限つきでストリーム読み出しする（B182）。

    旧実装は `await request.body()` で本文全体をメモリへ読み込んでから
    `save_uploaded_bytes()` の長さチェックに渡していた。上限超過のリクエストでも
    全本文をバッファするため、認証済み端末（またはトークン漏洩時）から巨大な
    POST を送るだけで bridge の RAM を枯渇させ、N1 通知・N2 キューを含む全 API を
    巻き込んで落とせた（実測: 25MB 送信で 413 を返すまでに 25.0MB すべてを消費）。
    Content-Length が上限を超える場合は 1 バイトも読まずに拒否し、chunked 等で
    長さが分からない場合は上限を超えた時点で読むのを止める。
    """
    limit = MAX_UPLOAD_BYTES if max_bytes is None else int(max_bytes)
    raw_length = (request.headers.get("content-length") or "").strip()
    if raw_length.isdigit() and int(raw_length) > limit:
        raise OverflowError(f"File exceeds {limit // (1024 * 1024) or 1}MB limit")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise OverflowError(f"File exceeds {limit // (1024 * 1024) or 1}MB limit")
        chunks.append(chunk)
    return b"".join(chunks)


def save_uploaded_bytes(
    data: bytes,
    filename: Optional[str] = None,
    mime_type: Optional[str] = None,
    upload_dir: Optional[Path] = None,
) -> Dict[str, object]:
    if not data:
        raise ValueError("Empty file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise OverflowError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)}MB limit")

    target_dir = upload_dir if upload_dir is not None else get_upload_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_filename(filename)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    token = secrets.token_hex(3)
    dest = target_dir / f"{stamp}_{token}_{safe_name}"
    dest.write_bytes(data)

    clean_mime = (mime_type or "application/octet-stream").split(";", 1)[0].strip() or "application/octet-stream"
    return {
        "path": str(dest),
        "filename": safe_name,
        "mime_type": clean_mime,
        "size": len(data),
    }


def resolve_uploaded_file(
    filename: str,
    upload_dir: Optional[Path] = None,
) -> Path:
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename")
    if os.path.basename(filename) != filename:
        raise ValueError("Invalid filename")
    target_dir = (upload_dir if upload_dir is not None else get_upload_dir()).resolve()
    candidate = (target_dir / filename).resolve()
    if candidate.parent != target_dir or not candidate.is_file():
        raise FileNotFoundError("File not found")
    return candidate


def list_uploaded_files(upload_dir: Optional[Path] = None) -> list[Dict[str, object]]:
    target_dir = upload_dir if upload_dir is not None else get_upload_dir()
    if not target_dir.is_dir():
        return []
    entries = []
    for item in target_dir.iterdir():
        if not item.is_file():
            continue
        stat = item.stat()
        entries.append(
            {
                "filename": item.name,
                "path": str(item.resolve()),
                "size": stat.st_size,
                "updated_at": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "_mtime": stat.st_mtime,
            }
        )
    entries.sort(key=lambda e: e["_mtime"], reverse=True)
    for e in entries:
        e.pop("_mtime", None)
    return entries


def delete_uploaded_file(
    filename: str,
    upload_dir: Optional[Path] = None,
) -> Dict[str, object]:
    target = resolve_uploaded_file(filename, upload_dir=upload_dir)
    size = target.stat().st_size
    target.unlink()
    return {
        "filename": target.name,
        "deleted": True,
        "freed_bytes": size,
    }


def cleanup_uploaded_files(
    older_than_days: int = 30,
    dry_run: bool = False,
    upload_dir: Optional[Path] = None,
) -> Dict[str, object]:
    if older_than_days < 0:
        raise ValueError("older_than_days must be >= 0")
    target_dir = upload_dir if upload_dir is not None else get_upload_dir()
    if not target_dir.is_dir():
        return {
            "dry_run": dry_run,
            "older_than_days": older_than_days,
            "deleted_files": [],
            "deleted_count": 0,
            "freed_bytes": 0,
        }
    cutoff = datetime.now().timestamp() - (older_than_days * 86400)
    deleted_files: list[str] = []
    freed_bytes = 0
    for item in sorted(target_dir.iterdir(), key=lambda p: p.name):
        if not item.is_file():
            continue
        stat = item.stat()
        if stat.st_mtime <= cutoff:
            deleted_files.append(item.name)
            freed_bytes += stat.st_size
            if not dry_run:
                item.unlink()
    return {
        "dry_run": dry_run,
        "older_than_days": older_than_days,
        "deleted_files": deleted_files,
        "deleted_count": len(deleted_files),
        "freed_bytes": freed_bytes,
    }