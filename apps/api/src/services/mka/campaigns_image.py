"""MKA fork: the course picture on a campaign card.

Mail clients fetch it without signing in, and the stored thumbnails are about 2 MB PNGs, so this serves a 16:9 JPEG of
at most 1200x675. Only a published course with a due date has one; every other case, and every failure, is ``None``
(the route answers 404). The storage path is built from database values only.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import time
import weakref
from collections import OrderedDict

from PIL import Image, ImageOps
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.mka_campaigns import MkaCourseDue
from src.db.organizations import Organization
from src.services.courses.transfer.storage_utils import (
    _validate_local_path,  # upstream's containment check; its reader loads the whole file, so we open it ourselves
    get_content_delivery_type,
    get_s3_bucket_name,
    get_storage_client,
)
from src.services.mka.compliance_scope import uuid_candidates

logger = logging.getLogger(__name__)

MAX_SOURCE_BYTES = 15 * 1024 * 1024
MAX_SOURCE_PIXELS = 40_000_000
WIDTH, HEIGHT = 1200, 675
QUALITY = 82
CACHE_SIZE = 32
DECODES_AT_ONCE = 2
FAILURE_SECONDS = 60
FAILURES_SIZE = 256
_cache: OrderedDict[str, bytes] = OrderedDict()  # keyed by the stored file's path (which ends in its unique name)
_failures: OrderedDict[str, float] = OrderedDict()  # path -> when to try it again
_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


def safe_id(value: str) -> bool:
    """A course or campaign id from a URL that may go to the database (asyncpg answers a NUL with a 500)."""
    return _SAFE_ID.fullmatch(value) is not None


def _now() -> float:
    return time.monotonic()


def usable_name(name: str | None) -> bool:
    """A thumbnail stored by us: a plain file name, not a link or a path."""
    return bool(name) and not name.startswith(("http:", "https:")) and not any(c in name for c in "/\\\x00") and name not in (".", "..")  # type: ignore[union-attr, operator]


def _read_bounded(path: str) -> bytes | None:
    """The file's bytes, or ``None`` when it is missing or over the cap (a thumbnail name can point at a huge video).
    The size is checked first and never more than cap + 1 bytes are read."""
    cap = MAX_SOURCE_BYTES
    if get_content_delivery_type() == "s3api":
        client = get_storage_client()
        if client is None:
            return None
        response = client.get_object(Bucket=get_s3_bucket_name(), Key=path)
        body = response["Body"]
        try:
            if response.get("ContentLength", cap + 1) > cap:
                return None
            data = body.read(cap + 1)
        finally:
            body.close()
    else:
        safe = _validate_local_path(path)
        if safe is None or not os.path.isfile(safe) or os.path.getsize(safe) > cap:
            return None
        with open(safe, "rb") as handle:
            data = handle.read(cap + 1)
    return data if len(data) <= cap else None


def _card_jpeg(path: str) -> bytes | None:
    data = _read_bounded(path)
    if not data:
        return None
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as source:
        if source.width * source.height > MAX_SOURCE_PIXELS:  # read from the header, before any decoding
            return None
        image = ImageOps.exif_transpose(source).convert("RGBA")
    flat = Image.new("RGB", image.size, "white")
    flat.paste(image, mask=image.getchannel("A"))
    # The largest centred 16:9 area, never enlarged.
    width = max(1, min(flat.width, round(flat.height * 16 / 9)))
    height = max(1, min(flat.height, round(flat.width * 9 / 16)))
    size = (WIDTH, HEIGHT) if width >= WIDTH and height >= HEIGHT else (width, height)
    out = io.BytesIO()
    ImageOps.fit(flat, size).save(out, "JPEG", quality=QUALITY, optimize=True)
    return out.getvalue()


def _known(path: str) -> tuple[bool, bytes | None]:
    """(whether the answer is cached, the answer)."""
    if (hit := _cache.get(path)) is not None:
        _cache.move_to_end(path)
        return True, hit
    return _failures.get(path, 0.0) > _now(), None


async def _picture(path: str) -> bytes | None:
    known, jpeg = _known(path)
    if known:
        return jpeg
    loop = asyncio.get_running_loop()
    async with _slots.setdefault(loop, asyncio.Semaphore(DECODES_AT_ONCE)):
        known, jpeg = _known(path)  # someone may have done it while we waited
        if known:
            return jpeg
        try:
            jpeg = await asyncio.to_thread(_card_jpeg, path)
        except Exception as exc:  # noqa: BLE001 - an unreadable picture is a missing picture, never a 500
            logger.warning("campaign course image failed: %s", type(exc).__name__)
            jpeg = None
        if jpeg is None:
            _failures[path] = _now() + FAILURE_SECONDS
            while len(_failures) > FAILURES_SIZE:
                _failures.popitem(last=False)
        else:
            _failures.pop(path, None)
            _cache[path] = jpeg
            while len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)
    return jpeg


async def course_image(db: AsyncSession, course_uuid: str) -> bytes | None:
    if not safe_id(course_uuid):
        return None
    row = (
        await db.execute(
            select(Course.thumbnail_image, Course.course_uuid, Organization.org_uuid)
            .join(Organization, Organization.id == Course.org_id)  # type: ignore[arg-type]
            .join(MkaCourseDue, (MkaCourseDue.course_id == Course.id) & (MkaCourseDue.org_id == Course.org_id))  # type: ignore[arg-type]
            .where(Course.course_uuid.in_(uuid_candidates(course_uuid)), Course.published.is_(True))  # type: ignore[attr-defined]
        )
    ).first()
    await db.close()  # gives the connection back: waiting for a decode slot can take a while
    if row is None or not usable_name(row[0]):
        return None
    name, uuid, org_uuid = row
    return await _picture(f"content/orgs/{org_uuid}/courses/{uuid}/thumbnails/{name}")
