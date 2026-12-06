import hashlib
import io

import pytest

from app.services.file_storage import LocalFileStorage, SizeLimitExceeded

KEY = "courses/c1/resources/r1/original.pdf"


def test_save_counts_hashes_and_writes(tmp_path):
    s = LocalFileStorage(tmp_path)
    data = b"x" * 3_000_000
    stored = s.save(KEY, io.BytesIO(data), max_bytes=10_000_000)
    assert stored.size_bytes == len(data)
    assert stored.sha256 == hashlib.sha256(data).hexdigest()
    assert (tmp_path / KEY).read_bytes() == data
    assert s.exists(KEY)


def test_too_large_leaves_nothing(tmp_path):
    s = LocalFileStorage(tmp_path)
    with pytest.raises(SizeLimitExceeded):
        s.save(KEY, io.BytesIO(b"x" * 2_500_000), max_bytes=2_000_000)
    assert not s.exists(KEY)
    assert not (tmp_path / "courses/c1/resources/r1").exists()


def test_delete_removes_file_and_empty_folders_and_missing_is_fine(tmp_path):
    s = LocalFileStorage(tmp_path)
    s.save(KEY, io.BytesIO(b"abc"), max_bytes=10)
    s.delete(KEY)
    assert not (tmp_path / "courses").exists()
    assert tmp_path.exists()
    s.delete(KEY)


def test_delete_keeps_folders_still_in_use(tmp_path):
    s = LocalFileStorage(tmp_path)
    other = "courses/c1/resources/r2/original.pdf"
    s.save(KEY, io.BytesIO(b"abc"), max_bytes=10)
    s.save(other, io.BytesIO(b"def"), max_bytes=10)
    s.delete(KEY)
    assert not (tmp_path / "courses/c1/resources/r1").exists()
    assert s.exists(other)

def test_unsafe_key_refused(tmp_path):
    s = LocalFileStorage(tmp_path / "root")
    with pytest.raises(ValueError):
        s.save("../escape.pdf", io.BytesIO(b"abc"), max_bytes=10)


def test_empty_stream(tmp_path):
    s = LocalFileStorage(tmp_path)
    assert s.save(KEY, io.BytesIO(b""), max_bytes=10).size_bytes == 0