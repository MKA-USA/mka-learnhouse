"""Test helper: record which tables a session locks with ``SELECT ... FOR UPDATE`` (SQLite ignores the clause when it
renders SQL, so concurrency fixes are verified by inspecting the statements the session was asked to run)."""

from sqlalchemy import event


def watch_row_locks(db) -> list:
    """Return a live list of ``("lock", {table names})`` entries, one per FOR UPDATE select ``db`` executes. Tests
    may append their own markers (``log.append("x")``) to check ordering."""
    log: list = []

    def on_execute(state) -> None:
        stmt = state.statement
        if getattr(stmt, "_for_update_arg", None) is not None:
            log.append(("lock", {getattr(f, "name", str(f)) for f in stmt.get_final_froms()}))

    event.listen(db.sync_session, "do_orm_execute", on_execute)
    return log
