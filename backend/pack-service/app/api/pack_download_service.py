from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Generator, Optional

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from shared.config import get_settings

settings = get_settings()

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _file_chunk_generator(
    path: Path,
    start: int = 0,
    end: Optional[int] = None,
    chunk_size: int = 65536,
) -> Generator[bytes, None, None]:
    """Stream a byte range [start, end] in 64KB chunks to avoid buffering large archives in RAM."""
    with open(path, "rb") as f:
        if start > 0:
            f.seek(start)
        remaining = (end - start + 1) if end is not None else None
        while True:
            to_read = chunk_size if remaining is None else min(chunk_size, remaining)
            if to_read <= 0:
                break
            chunk = f.read(to_read)
            if not chunk:
                break
            yield chunk
            if remaining is not None:
                remaining -= len(chunk)


class PackDownloadService:
    def _resolve_archive_path(self, archive_path: str) -> Path:
        base_dir = Path(os.getenv("PACK_STORAGE_PATH") or settings.pack_storage_path).resolve()
        raw_path = Path(archive_path)
        path = raw_path.resolve() if raw_path.is_absolute() else (base_dir / raw_path).resolve()
        if not path.is_relative_to(base_dir):
            p_str = str(archive_path)
            if p_str.startswith("/shared/packs"):
                path = (base_dir / p_str.removeprefix("/shared/packs").lstrip("/")).resolve()
            else:
                for marker in ("grade_", "pdf_manifests"):
                    if marker in p_str:
                        idx = p_str.find(marker)
                        candidate = (base_dir / p_str[idx:]).resolve()
                        if candidate.exists():
                            path = candidate
                            break
        if not path.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="Access denied: invalid file path outside storage directory")
        return path

    def download(self, record: dict[str, Any], request: Optional[Request] = None) -> StreamingResponse:
        archive_path = record.get("archive_path")
        if not archive_path:
            raise HTTPException(status_code=404, detail="Pack archive not found")

        path = self._resolve_archive_path(str(archive_path))
        if not path.exists():
            raise HTTPException(status_code=404, detail="Pack archive file missing")

        file_size = path.stat().st_size
        checksum = str(record.get("checksum") or "")
        etag = f'"{checksum}"' if checksum else f'"{file_size}-{int(path.stat().st_mtime)}"'

        common_headers = {
            "Content-Disposition": f'attachment; filename="{path.name}"',
            "Accept-Ranges": "bytes",
            "ETag": etag,
        }

        range_header = request.headers.get("range") if request else None
        if range_header and file_size > 0:
            match = _RANGE_RE.match(range_header.strip())
            if not match:
                raise HTTPException(
                    status_code=416,
                    detail="Invalid Range header",
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            start_str, end_str = match.groups()
            if not start_str and not end_str:
                raise HTTPException(
                    status_code=416,
                    detail="Empty Range header",
                    headers={"Content-Range": f"bytes */{file_size}"},
                )
            if start_str:
                start = int(start_str)
                end = int(end_str) if end_str else file_size - 1
            else:
                # Suffix byte range: bytes=-N
                suffix_len = int(end_str)
                start = max(0, file_size - suffix_len)
                end = file_size - 1

            end = min(end, file_size - 1)
            if start < 0 or start >= file_size or start > end:
                raise HTTPException(
                    status_code=416,
                    detail="Requested range not satisfiable",
                    headers={"Content-Range": f"bytes */{file_size}"},
                )

            content_length = end - start + 1
            headers = {
                **common_headers,
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
            }
            return StreamingResponse(
                _file_chunk_generator(path, start=start, end=end),
                status_code=206,
                media_type="application/gzip",
                headers=headers,
            )

        headers = {**common_headers, "Content-Length": str(file_size)}
        return StreamingResponse(
            _file_chunk_generator(path),
            status_code=200,
            media_type="application/gzip",
            headers=headers,
        )
