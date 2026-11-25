from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class StoredObject:
    """Metadata returned after storing an object."""

    key: str
    size_bytes: int
    stored_size_bytes: int
    checksum_sha256: str
    compressed: bool


class StorageBackend(ABC):
    """Abstract interface for object/blob storage (local disk, S3/MinIO, etc.)."""

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, compress: bool = True) -> StoredObject:
        """Persist raw bytes under key, optionally compressing them."""

    @abstractmethod
    def get_bytes(self, key: str, decompress: bool = True) -> bytes:
        """Retrieve bytes for key, optionally decompressing."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete object if it exists."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if object exists."""

    @abstractmethod
    def verify_checksum(
        self, key: str, expected_sha256: str, decompress: bool = True
    ) -> bool:
        """Verify stored object content matches expected SHA-256 hex digest."""
