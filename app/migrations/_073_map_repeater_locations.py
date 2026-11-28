import logging

import aiosqlite

logger = logging.getLogger(__name__)

_SETTINGS_COLUMNS = {
    "map_import_enabled": "INTEGER DEFAULT 0",
    "map_import_radius_km": "REAL DEFAULT 300",
    "map_import_last_at": "INTEGER DEFAULT NULL",
    "map_import_count": "INTEGER DEFAULT 0",
}


async def migrate(conn: aiosqlite.Connection) -> None:
    """Repeater locations imported from the MeshCore map, plus import settings.

    Kept apart from ``contacts``: these repeaters were never heard by our radio,
    so they must not show up as contacts or be synced to the radio. They only
    fill in locations for path hops (geofence filter).
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS map_repeater_locations (
            public_key TEXT PRIMARY KEY,
            name TEXT,
            type INTEGER NOT NULL,
            lat REAL NOT NULL,
            lon REAL NOT NULL,
            updated_at INTEGER
        )
        """
    )
    tables_cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    if "app_settings" in {row[0] for row in await tables_cursor.fetchall()}:
        col_cursor = await conn.execute("PRAGMA table_info(app_settings)")
        columns = {row[1] for row in await col_cursor.fetchall()}
        for name, definition in _SETTINGS_COLUMNS.items():
            if name not in columns:
                await conn.execute(f"ALTER TABLE app_settings ADD COLUMN {name} {definition}")
    await conn.commit()
