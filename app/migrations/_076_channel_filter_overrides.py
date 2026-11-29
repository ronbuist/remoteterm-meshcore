import json

import aiosqlite

_COLUMNS = {
    # 1 = geofence this channel; NULL/0 = don't
    "filter_geofence": "INTEGER DEFAULT NULL",
    # NULL = global default; 0 = off; N = custom value
    "filter_replay_hours": "INTEGER DEFAULT NULL",
    "filter_age_minutes": "INTEGER DEFAULT NULL",
    # NULL = global default; 0 = off; 1 = on
    "filter_malformed": "INTEGER DEFAULT NULL",
}


async def migrate(conn: aiosqlite.Connection) -> None:
    """Per-channel spam filter overrides.

    The geofence channel list (app_settings.geofence_channels, names or keys)
    moves to channels.filter_geofence.
    """
    tables_cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in await tables_cursor.fetchall()}
    if "channels" not in tables:
        await conn.commit()
        return

    col_cursor = await conn.execute("PRAGMA table_info(channels)")
    columns = {row[1] for row in await col_cursor.fetchall()}
    for name, definition in _COLUMNS.items():
        if name not in columns:
            await conn.execute(f"ALTER TABLE channels ADD COLUMN {name} {definition}")

    if "app_settings" in tables:
        settings_cols_cursor = await conn.execute("PRAGMA table_info(app_settings)")
        settings_cols = {row[1] for row in await settings_cols_cursor.fetchall()}
        if "geofence_channels" in settings_cols:
            cursor = await conn.execute("SELECT geofence_channels FROM app_settings LIMIT 1")
            row = await cursor.fetchone()
            try:
                entries = json.loads(row[0]) if row and row[0] else []
            except (TypeError, ValueError):
                entries = []
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, str) or not entry.strip():
                    continue
                value = entry.strip()
                await conn.execute(
                    "UPDATE channels SET filter_geofence = 1 "
                    "WHERE UPPER(key) = UPPER(?) OR LOWER(name) = LOWER(?)",
                    (value, value),
                )
    await conn.commit()
