import time

from app.database import db
from app.models import Channel


def _row_to_channel(row) -> Channel:
    malformed = row["filter_malformed"]
    return Channel(
        key=row["key"],
        name=row["name"],
        is_hashtag=bool(row["is_hashtag"]),
        on_radio=bool(row["on_radio"]),
        flood_scope_override=row["flood_scope_override"],
        path_hash_mode_override=row["path_hash_mode_override"],
        last_read_at=row["last_read_at"],
        favorite=bool(row["favorite"]),
        muted=bool(row["muted"]),
        filter_geofence=bool(row["filter_geofence"]),
        filter_replay_hours=row["filter_replay_hours"],
        filter_age_minutes=row["filter_age_minutes"],
        filter_malformed=None if malformed is None else bool(malformed),
        filter_one_byte=None if row["filter_one_byte"] is None else bool(row["filter_one_byte"]),
        filter_repeated_hop=(
            None if row["filter_repeated_hop"] is None else bool(row["filter_repeated_hop"])
        ),
    )


class ChannelRepository:
    @staticmethod
    async def upsert(key: str, name: str, is_hashtag: bool = False, on_radio: bool = False) -> None:
        """Upsert a channel. Key is 32-char hex string."""
        async with db.tx() as conn:
            async with conn.execute(
                """
                INSERT INTO channels (key, name, is_hashtag, on_radio, flood_scope_override)
                VALUES (?, ?, ?, ?, NULL)
                ON CONFLICT(key) DO UPDATE SET
                    name = excluded.name,
                    is_hashtag = excluded.is_hashtag,
                    on_radio = excluded.on_radio
                """,
                (key.upper(), name, is_hashtag, on_radio),
            ):
                pass

    @staticmethod
    async def get_by_key(key: str) -> Channel | None:
        """Get a channel by its key (32-char hex string)."""
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT key, name, is_hashtag, on_radio, flood_scope_override, path_hash_mode_override, last_read_at, favorite, muted,
                       filter_geofence, filter_replay_hours, filter_age_minutes, filter_malformed, filter_one_byte,
                       filter_repeated_hop
                FROM channels
                WHERE key = ?
                """,
                (key.upper(),),
            ) as cursor:
                row = await cursor.fetchone()
        return _row_to_channel(row) if row else None

    @staticmethod
    async def get_all() -> list[Channel]:
        async with db.readonly() as conn:
            async with conn.execute(
                """
                SELECT key, name, is_hashtag, on_radio, flood_scope_override, path_hash_mode_override, last_read_at, favorite, muted,
                       filter_geofence, filter_replay_hours, filter_age_minutes, filter_malformed, filter_one_byte,
                       filter_repeated_hop
                FROM channels
                ORDER BY name
                """
            ) as cursor:
                rows = await cursor.fetchall()
        return [_row_to_channel(row) for row in rows]

    @staticmethod
    async def set_favorite(key: str, value: bool) -> bool:
        """Set or clear the favorite flag for a channel. Returns True if row was found."""
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE channels SET favorite = ? WHERE key = ?",
                (1 if value else 0, key.upper()),
            ) as cursor:
                rowcount = cursor.rowcount
        return rowcount > 0

    @staticmethod
    async def set_muted(key: str, value: bool) -> bool:
        """Set or clear the muted flag for a channel. Returns True if row was found."""
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE channels SET muted = ? WHERE key = ?",
                (1 if value else 0, key.upper()),
            ) as cursor:
                rowcount = cursor.rowcount
        return rowcount > 0

    @staticmethod
    async def delete(key: str) -> None:
        """Delete a channel by key."""
        async with db.tx() as conn:
            async with conn.execute(
                "DELETE FROM channels WHERE key = ?",
                (key.upper(),),
            ):
                pass

    @staticmethod
    async def update_last_read_at(key: str, timestamp: int | None = None) -> bool:
        """Update the last_read_at timestamp for a channel.

        Returns True if a row was updated, False if channel not found.
        """
        ts = timestamp if timestamp is not None else int(time.time())
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE channels SET last_read_at = ? WHERE key = ?",
                (ts, key.upper()),
            ) as cursor:
                rowcount = cursor.rowcount
        return rowcount > 0

    @staticmethod
    async def update_flood_scope_override(key: str, flood_scope_override: str | None) -> bool:
        """Set or clear a channel's flood-scope override."""
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE channels SET flood_scope_override = ? WHERE key = ?",
                (flood_scope_override, key.upper()),
            ) as cursor:
                rowcount = cursor.rowcount
        return rowcount > 0

    @staticmethod
    async def update_filters(
        key: str,
        *,
        geofence: bool,
        replay_hours: int | None,
        age_minutes: int | None,
        malformed: bool | None,
        one_byte: bool | None = None,
        repeated_hop: bool | None = None,
    ) -> bool:
        """Set the per-channel spam filter overrides. Returns True if the row exists."""
        async with db.tx() as conn:
            cursor = await conn.execute(
                "UPDATE channels SET filter_geofence = ?, filter_replay_hours = ?, "
                "filter_age_minutes = ?, filter_malformed = ?, filter_one_byte = ?, "
                "filter_repeated_hop = ? WHERE key = ?",
                (
                    1 if geofence else 0,
                    replay_hours,
                    age_minutes,
                    None if malformed is None else (1 if malformed else 0),
                    None if one_byte is None else (1 if one_byte else 0),
                    None if repeated_hop is None else (1 if repeated_hop else 0),
                    key.upper(),
                ),
            )
            return cursor.rowcount > 0

    @staticmethod
    async def update_path_hash_mode_override(key: str, path_hash_mode_override: int | None) -> bool:
        """Set or clear a channel's path hash mode override."""
        async with db.tx() as conn:
            async with conn.execute(
                "UPDATE channels SET path_hash_mode_override = ? WHERE key = ?",
                (path_hash_mode_override, key.upper()),
            ) as cursor:
                rowcount = cursor.rowcount
        return rowcount > 0

    @staticmethod
    async def mark_all_read(timestamp: int) -> None:
        """Mark all channels as read at the given timestamp."""
        async with db.tx() as conn:
            async with conn.execute("UPDATE channels SET last_read_at = ?", (timestamp,)):
                pass
