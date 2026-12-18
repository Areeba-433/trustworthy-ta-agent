"""
File storage for uploaded course files.

Services never touch folders directly: they call a FileStorage. Today that is
LocalFileStorage (a folder under UPLOADS_DIR); later an S3-compatible storage
(MinIO, Cloudflare R2, Amazon S3) can implement the same three methods without
any change to the services that use it.

Keys look like "courses/<course_id>/resources/<resource_id>/original.pdf".
They are built by the service from ids only, never from the uploaded file name.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

CHUNK_SIZE = 1024 * 1024  # copy 1 MB at a time, never the whole file in memory


class SizeLimitExceeded(Exception):
    """The stream was longer than max_bytes. Nothing is left in storage."""


@dataclass(frozen=True)
class StoredFile:
    size_bytes: int
    sha256: str


class FileStorage(Protocol):
    def save(self, key: str, stream: BinaryIO, max_bytes: int) -> StoredFile: ...

    def delete(self, key: str) -> None: ...

    def exists(self, key: str) -> bool: ...

    def local_path(self, key: str) -> Path: ...


class LocalFileStorage:
    """Stores files in a folder. Used for development and the demo."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):       # blocks keys like "../../x"
            raise ValueError(f"unsafe storage key: {key!r}")
        return path

    def save(self, key: str, stream: BinaryIO, max_bytes: int) -> StoredFile:
        """Copy the stream to the key, counting bytes and hashing as it goes."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("wb") as out:
                while chunk := stream.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        raise SizeLimitExceeded()
                    digest.update(chunk)
                    out.write(chunk)
        except BaseException:
            self.delete(key)                          # never leave a half-written file
            raise
        return StoredFile(size_bytes=size, sha256=digest.hexdigest())

    def local_path(self, key: str) -> Path:
        """Where the file is on this machine: the ingestion pipeline reads files from disk. (An S3 storage would
        download the file to a temporary folder here.)"""
        return self._path(key)

    def delete(self, key: str) -> None:
        """Remove the file, then every folder above it that is now empty. Missing is fine."""
        path = self._path(key)
        path.unlink(missing_ok=True)
        folder = path.parent
        while folder != self.root:                    # never remove the uploads root itself
            try:
                folder.rmdir()                        # only succeeds when the folder is empty
            except OSError:
                break                                 # not empty (other files) or already gone
            folder = folder.parent

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()