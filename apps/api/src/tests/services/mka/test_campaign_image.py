"""MKA fork: the campaign course picture reads a bounded amount and decodes a bounded number at a time."""

import asyncio
import io
import threading
import time

import pytest

from src.services.mka import campaigns_image as ci


@pytest.fixture(autouse=True)
def empty_caches():
    ci._cache.clear()
    getattr(ci, "_failures", {}).clear()


def local_file(tmp_path, monkeypatch, size):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "f.png").write_bytes(b"x" * size)
    monkeypatch.setattr(ci, "get_content_delivery_type", lambda: "filesystem")
    return "content/f.png"


def test_oversized_local_file_is_not_opened(tmp_path, monkeypatch):
    path = local_file(tmp_path, monkeypatch, 101)
    monkeypatch.setattr(ci, "MAX_SOURCE_BYTES", 100)

    def refuse(*args, **kwargs):
        raise AssertionError("opened an oversized file")

    monkeypatch.setattr(ci, "open", refuse, raising=False)
    assert ci._read_bounded(path) is None


def test_local_read_is_capped_even_if_the_file_grew(tmp_path, monkeypatch):
    path = local_file(tmp_path, monkeypatch, 101)
    monkeypatch.setattr(ci, "MAX_SOURCE_BYTES", 100)
    monkeypatch.setattr(ci.os.path, "getsize", lambda _p: 1)
    assert ci._read_bounded(path) is None
    monkeypatch.setattr(ci, "MAX_SOURCE_BYTES", 101)
    assert ci._read_bounded(path) == b"x" * 101


def test_local_path_outside_content_is_refused(tmp_path, monkeypatch):
    local_file(tmp_path, monkeypatch, 1)
    (tmp_path / "secret").write_bytes(b"s")
    assert ci._read_bounded("content/../secret") is None


class Body(io.BytesIO):
    reads: list

    def read(self, amount=None):
        self.reads.append(amount)
        return super().read(amount)


def s3(monkeypatch, length, data):
    body = Body(data)
    body.reads = []

    class Client:
        def get_object(self, **kwargs):
            return {"ContentLength": length, "Body": body}

    monkeypatch.setattr(ci, "get_content_delivery_type", lambda: "s3api")
    monkeypatch.setattr(ci, "get_storage_client", Client)
    monkeypatch.setattr(ci, "MAX_SOURCE_BYTES", 100)
    return body


def test_s3_object_over_the_cap_is_never_read(monkeypatch):
    body = s3(monkeypatch, 5_000_000_000, b"")
    assert ci._read_bounded("content/x") is None
    assert body.reads == [] and body.closed


def test_s3_read_is_capped(monkeypatch):
    body = s3(monkeypatch, 3, b"abc")
    assert ci._read_bounded("content/x") == b"abc"
    assert body.reads == [101] and body.closed


def slow_decoder(monkeypatch, result=b"jpeg"):
    seen = {"calls": 0, "active": 0, "peak": 0}
    lock = threading.Lock()

    def decode(path):
        with lock:
            seen["calls"] += 1
            seen["active"] += 1
            seen["peak"] = max(seen["peak"], seen["active"])
        time.sleep(0.05)
        with lock:
            seen["active"] -= 1
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(ci, "_card_jpeg", decode)
    return seen


async def test_at_most_two_decodes_at_a_time(monkeypatch):
    seen = slow_decoder(monkeypatch)
    assert await asyncio.gather(*(ci._picture(f"p{i}") for i in range(6))) == [b"jpeg"] * 6
    assert seen["calls"] == 6 and seen["peak"] == 2


async def test_cache_is_checked_again_after_waiting(monkeypatch):
    seen = slow_decoder(monkeypatch)
    await asyncio.gather(*(ci._picture("same") for _ in range(6)))
    assert seen["calls"] == 2  # the two that got a slot first; the four that waited found it cached


@pytest.mark.parametrize("result", [None, OSError("unreadable")])
async def test_a_failure_is_remembered_briefly(monkeypatch, result):
    seen = slow_decoder(monkeypatch, result)
    assert await ci._picture("bad") is None and await ci._picture("bad") is None
    assert seen["calls"] == 1
    later = time.monotonic() + ci.FAILURE_SECONDS + 1
    monkeypatch.setattr(ci, "_now", lambda: later)
    assert await ci._picture("bad") is None
    assert seen["calls"] == 2


async def test_the_database_connection_is_released_before_decoding(monkeypatch):
    order = []

    class Db:
        async def execute(self, _query):
            order.append("read")
            return type("Result", (), {"first": lambda _self: ("t.png", "course_x", "org_x")})()

        async def close(self):
            order.append("closed")

    async def picture(_path):
        order.append("picture")
        return b"jpeg"

    monkeypatch.setattr(ci, "_picture", picture)
    assert await ci.course_image(Db(), "course_x") == b"jpeg"
    assert order == ["read", "closed", "picture"]
