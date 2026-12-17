"""MKA fork: mask AMC IDs already stored in roster audit reasons (issue #74)

Revision ID: mka_20261217_mask_audit_amc
Revises: mka_20261217_view_audit
Create Date: 2026-12-17

Data-only. The writers formatted audit reasons as ``... amc=<id>`` (optionally followed by `` (revived)``) or, for
``amc_reassigned``, ``amc <id> moved to user <n>``. Each ``<id>`` becomes ``***`` + its last 4 characters (``***`` for
4 or fewer), the same as ``member_link.mask_amc``. Already masked values (``***...``) and ``None`` are left alone, so a
re-run changes nothing. The downgrade is a no-op: the raw values are deliberately not recoverable.
"""
import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "mka_20261217_mask_audit_amc"  # <= 32 chars
down_revision: Union[str, None] = "mka_20261217_view_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "mka_member_audit"
BATCH = 2000
_TYPED = re.compile(r"amc=(.*?)( \(revived\))?$", re.DOTALL)
_MOVED = re.compile(r"^amc (.+) moved to user (\d+)$", re.DOTALL)


def _mask(value: str) -> str:
    text = value.strip()
    return f"***{text[-4:]}" if len(text) > 4 else "***"


def mask_reason(reason: str) -> str:
    """The reason with its AMC ID masked, or the reason unchanged when it holds none / is already masked."""
    moved = _MOVED.match(reason)
    if moved:
        raw = moved.group(1)
        if raw.startswith("***") or raw == "None":
            return reason
        return f"amc {_mask(raw)} moved to user {moved.group(2)}"
    typed = _TYPED.search(reason)
    if typed:
        raw = typed.group(1)
        if raw.startswith("***") or raw == "None":
            return reason
        return reason[: typed.start(1)] + _mask(raw) + (typed.group(2) or "")
    return reason


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    table = sa.table(TABLE, sa.column("id", sa.Integer), sa.column("reason", sa.String))
    last_id = 0
    while True:
        rows = bind.execute(
            sa.select(table.c.id, table.c.reason)
            .where(table.c.id > last_id, sa.or_(table.c.reason.like("%amc=%"), table.c.reason.like("amc % moved to user %")))
            .order_by(table.c.id)
            .limit(BATCH)
        ).all()
        if not rows:
            break
        for row_id, reason in rows:
            masked = mask_reason(reason)
            if masked != reason:
                bind.execute(table.update().where(table.c.id == row_id).values(reason=masked))
        last_id = rows[-1][0]


def downgrade() -> None:
    pass  # the raw AMC IDs are gone on purpose
