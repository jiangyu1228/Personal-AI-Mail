import hashlib
import os
import tempfile
from pathlib import Path

import zstandard as zstd

from app.storage.base import StorageBackend, StoredObject


class LocalDiskStorage(StorageBackend):
    """Local filesystem storage backend with zstd compression and SHA-256 verification."""

    def __init__(self, base_dir: str | Path, compression_level: int = 3) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.compression_level = compression_level

    def _resolve_path(self, key: str) -> Path:
        clean_key = key.lstrip("/\\")
        if not clean_key:
            raise ValueError("Storage key cannot be empty")
        target = (self.base_dir / clean_key).resolve()
        if target != self.base_dir and self.base_dir not in target.parents:
            raise ValueError(f"Invalid storage key escaping base_dir: {key}")
        return target

    @staticmethod
    def sha256_hex(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def put_bytes(self, key: str, data: bytes, compress: bool = True) -> StoredObject:
        target = self._resolve_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        checksum = self.sha256_hex(data)
        payload = (
            zstd.ZstdCompressor(level=self.compression_level).compress(data)
            if compress
            else data
        )

        fd, tmp_path = tempfile.mkstemp(dir=target.parent, prefix=".tmp_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            os.replace(tmp_path, target)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

        return StoredObject(
            key=key,
            size_bytes=len(data),
            stored_size_bytes=len(payload),
            checksum_sha256=checksum,
            compressed=compress,
        )

    def get_bytes(self, key: str, decompress: bool = True) -> bytes:
        target = self._resolve_path(key)
        if not target.is_file():
            raise FileNotFoundError(f"Storage object not found: {key}")

        raw = target.read_bytes()
        if decompress:
            return zstd.ZstdDecompressor().decompress(raw)
        return raw

    def delete(self, key: str) -> None:
        target = self._resolve_path(key)
        if target.is_file():
            target.unlink()

    def exists(self, key: str) -> bool:
        target = self._resolve_path(key)
        return target.is_file()

    def verify_checksum(
        self, key: str, expected_sha256: str, decompress: bool = True
    ) -> bool:
        data = self.get_bytes(key, decompress=decompress)
        return self.sha256_hex(data) == expected_sha256.lower()
