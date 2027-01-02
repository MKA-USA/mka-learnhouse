"""MKA fork: the course picture on a campaign card.

Mail clients fetch it without signing in, and the stored thumbnails are about 2 MB PNGs, so this serves a 16:9 JPEG of
at most 1200x675. Only a published course with a due date has one; every other case, and every failure, is ``None``
(the route answers 404). The storage path is built from database values only.
"""

from __future__ import annotations

import asyncio
import io
import logging
from collections import OrderedDict

from PIL import Image, ImageOps
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.mka_campaigns import MkaCourseDue
from src.db.organizations import Organization
from src.services.courses.transfer.storage_utils import read_file_content
from src.services.mka.compliance_scope import uuid_candidates

logger = logging.getLogger(__name__)

MAX_SOURCE_BYTES = 15 * 1024 * 1024
MAX_SOURCE_PIXELS = 40_000_000
WIDTH, HEIGHT = 1200, 675
QUALITY = 82
CACHE_SIZE = 32
_cache: OrderedDict[str, bytes] = OrderedDict()  # keyed by the stored file's path (which ends in its unique name)


def usable_name(name: str | None) -> bool:
    """A thumbnail stored by us: a plain file name, not a link or a path."""
    return bool(name) and not name.startswith(("http:", "https:")) and not any(c in name for c in "/\\\x00") and name not in (".", "..")  # type: ignore[union-attr, operator]


def _card_jpeg(path: str) -> bytes | None:
    data = read_file_content(path)
    if not data or len(data) > MAX_SOURCE_BYTES:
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


async def course_image(db: AsyncSession, course_uuid: str) -> bytes | None:
    row = (
        await db.execute(
            select(Course.thumbnail_image, Course.course_uuid, Organization.org_uuid)
            .join(Organization, Organization.id == Course.org_id)  # type: ignore[arg-type]
            .join(MkaCourseDue, (MkaCourseDue.course_id == Course.id) & (MkaCourseDue.org_id == Course.org_id))  # type: ignore[arg-type]
            .where(Course.course_uuid.in_(uuid_candidates(course_uuid)), Course.published.is_(True))  # type: ignore[attr-defined]
        )
    ).first()
    if row is None or not usable_name(row[0]):
        return None
    name, uuid, org_uuid = row
    path = f"content/orgs/{org_uuid}/courses/{uuid}/thumbnails/{name}"
    if (hit := _cache.get(path)) is not None:
        _cache.move_to_end(path)
        return hit
    try:
        jpeg = await asyncio.to_thread(_card_jpeg, path)
    except Exception as exc:  # noqa: BLE001 - an unreadable picture is a missing picture, never a 500
        logger.warning("campaign course image failed: %s", type(exc).__name__)
        return None
    if jpeg is not None:
        _cache[path] = jpeg
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return jpeg
