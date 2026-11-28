import aiosqlite


async def migrate(conn: aiosqlite.Connection) -> None:
    """Record channel messages hidden by the replay filter or the geofence.

    One row per distinct hidden message (``message_hash`` covers text + sender
    timestamp), so echoes of the same message via other routes count once.
    Only used for the counts in the channel info pane.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_filtered_messages (
            conversation_key TEXT NOT NULL,
            reason TEXT NOT NULL,
            message_hash TEXT NOT NULL,
            received_at INTEGER NOT NULL,
            PRIMARY KEY (conversation_key, reason, message_hash)
        )
        """
    )
    await conn.commit()
