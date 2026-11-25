from pathlib import Path

import pytest

from app.storage.local_disk import LocalDiskStorage


def test_local_disk_storage_compressed_roundtrip_and_checksum(tmp_path: Path) -> None:
    storage = LocalDiskStorage(tmp_path)
    payload = b"Subject: Test\r\n\r\nHello Personal AI Mail OS! " * 20

    stored = storage.put_bytes("raw/2026/11/msg-1.eml.zst", payload, compress=True)
    assert stored.compressed is True
    assert stored.size_bytes == len(payload)
    assert stored.stored_size_bytes < len(payload)
    assert storage.exists("raw/2026/11/msg-1.eml.zst")

    recovered = storage.get_bytes("raw/2026/11/msg-1.eml.zst", decompress=True)
    assert recovered == payload
    assert storage.verify_checksum(
        "raw/2026/11/msg-1.eml.zst", stored.checksum_sha256, decompress=True
    )
    assert not storage.verify_checksum(
        "raw/2026/11/msg-1.eml.zst", "0" * 64, decompress=True
    )

    storage.delete("raw/2026/11/msg-1.eml.zst")
    assert not storage.exists("raw/2026/11/msg-1.eml.zst")


def test_local_disk_storage_uncompressed_roundtrip(tmp_path: Path) -> None:
    storage = LocalDiskStorage(tmp_path)
    payload = b"plain-attachment-bytes"

    stored = storage.put_bytes("attachments/a.bin", payload, compress=False)
    assert stored.compressed is False
    assert storage.get_bytes("attachments/a.bin", decompress=False) == payload
    assert storage.verify_checksum(
        "attachments/a.bin", stored.checksum_sha256, decompress=False
    )


def test_local_disk_storage_rejects_path_traversal(tmp_path: Path) -> None:
    storage = LocalDiskStorage(tmp_path)
    with pytest.raises(ValueError):
        storage.put_bytes("../escape.txt", b"bad")
