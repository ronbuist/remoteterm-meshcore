import aiosqlite

_COLUMNS = {
    "message_age_limit_minutes": "INTEGER DEFAULT 0",
    "malformed_filter": "INTEGER DEFAULT 0",
}


async def migrate(conn: aiosqlite.Connection) -> None:
    """Add the message-age limit (0 = off) and malformed-message filter (off)."""
    tables_cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    if "app_settings" not in {row[0] for row in await tables_cursor.fetchall()}:
        await conn.commit()
        return
    col_cursor = await conn.execute("PRAGMA table_info(app_settings)")
    columns = {row[1] for row in await col_cursor.fetchall()}
    for name, definition in _COLUMNS.items():
        if name not in columns:
            await conn.execute(f"ALTER TABLE app_settings ADD COLUMN {name} {definition}")
    await conn.commit()
