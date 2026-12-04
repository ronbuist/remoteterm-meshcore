import aiosqlite


async def migrate(conn: aiosqlite.Connection) -> None:
    """Filter for channel messages whose route contains the same hop hash twice.

    A repeater forwards a packet only once, so a repeated 2+ byte hash points
    to a forged path (spam). Global default in app_settings.repeated_hop_filter
    (off); per channel channels.filter_repeated_hop (NULL = global, 0 = show,
    1 = hide).
    """
    tables_cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in await tables_cursor.fetchall()}
    for table, column, definition in (
        ("app_settings", "repeated_hop_filter", "INTEGER DEFAULT 0"),
        ("channels", "filter_repeated_hop", "INTEGER DEFAULT NULL"),
    ):
        if table not in tables:
            continue
        col_cursor = await conn.execute(f"PRAGMA table_info({table})")
        if column not in {row[1] for row in await col_cursor.fetchall()}:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    await conn.commit()
