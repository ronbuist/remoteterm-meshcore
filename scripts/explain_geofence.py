"""Explain how the geofence judges the stored routes of one channel message.

Re-runs the current geofence logic, with the current settings and location
data, on every route stored for a message, and prints each hop's candidates
and the votes. Read-only: nothing in the database changes.

Usage, from the RemoteTerm folder (the service can keep running):

    uv run python scripts/explain_geofence.py 22662
    uv run python scripts/explain_geofence.py --text 'Robin377:%'
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import db  # noqa: E402
from app.path_utils import path_hops, repeated_hop_hashes  # noqa: E402
from app.repository import (  # noqa: E402
    AppSettingsRepository,
    ChannelRepository,
    MessageRepository,
)
from app.services.channel_filters import resolve_channel_filters  # noqa: E402
from app.services.geofence import (  # noqa: E402
    classify_path_origin,
    distance_km,
    geofence_active,
    located_repeaters_for_hops,
)


async def _find_ids(text_pattern: str) -> list[int]:
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT id FROM messages WHERE type = 'CHAN' AND text LIKE ? ORDER BY id DESC LIMIT 5",
            (text_pattern,),
        ) as cursor:
            return [int(row["id"]) for row in await cursor.fetchall()]


async def explain(message_id: int) -> None:
    message = await MessageRepository.get_by_id(message_id)
    if message is None or message.type != "CHAN":
        print(f"Message {message_id}: not found or not a channel message")
        return
    settings = await AppSettingsRepository.get()
    channel = await ChannelRepository.get_by_key(message.conversation_key)
    filters = resolve_channel_filters(settings, channel)
    received = datetime.fromtimestamp(message.received_at).strftime("%Y-%m-%d %H:%M:%S")

    print(f"Message {message_id} on {channel.name if channel else message.conversation_key}")
    print(f"  received {received}: {message.text[:70]}")
    print(
        f"  geofence centre {settings.geofence_lat}, {settings.geofence_lon}, "
        f"radius {settings.geofence_radius_km} km, active={geofence_active(settings)}, "
        f"on this channel={filters.geofence}, map import={settings.map_import_enabled}"
    )
    print(f"  repeated-hop filter on this channel={filters.repeated_hop}")
    if not message.paths:
        print("  no stored routes")
        return

    for n, path in enumerate(message.paths, start=1):
        hops = path_hops(path.path, path.path_len)
        at = datetime.fromtimestamp(path.received_at).strftime("%H:%M:%S")
        width = len(hops[0]) // 2 if hops else 0
        print(f"\n  Route {n} (received {at}, {len(hops)} hops, {width}-byte hashes)")
        if not hops:
            print("    zero-hop: nothing to judge")
            continue
        repeated = repeated_hop_hashes(path.path, path.path_len)
        if repeated:
            verdict = "hidden" if filters.repeated_hop else "would be hidden if switched on"
            print(f"    repeated-hop filter: {', '.join(repeated)} occurs twice -> {verdict}")
        use_map = settings.map_import_enabled and len(hops[0]) >= 4
        located = await located_repeaters_for_hops(hops, use_map=use_map)
        counts: dict[str, int] = {}
        for hop in hops:
            counts[hop] = counts.get(hop, 0) + 1
        seen: set[str] = set()
        for i, hop in enumerate(hops[:12]):
            candidates = located.get(hop, [])
            note = ""
            if counts[hop] > 1:
                note = "  [repeated: ignored]" if hop in seen else "  [repeated: inside only]"
                seen.add(hop)
            if not candidates:
                print(f"    hop {i + 1:>2} {hop}: unknown{note}")
                continue
            parts = []
            for c in candidates:
                d = distance_km(settings.geofence_lat, settings.geofence_lon, c.lat, c.lon)
                side = "IN " if d <= settings.geofence_radius_km else "out"
                parts.append(f"{side} {d:5.1f} km {c.name}")
            print(f"    hop {i + 1:>2} {hop}: " + " | ".join(parts) + note)
        if len(hops) > 12:
            print(f"    ... {len(hops) - 12} more hops")
        origin = classify_path_origin(
            hops,
            located,
            settings.geofence_lat,
            settings.geofence_lon,
            settings.geofence_radius_km,
        )
        if origin is None:
            print("    verdict: no hop could be placed -> kept")
        else:
            verdict = "DROPPED" if origin.inside else "kept"
            print(f"    votes: {origin.describe()}")
            print(f"    verdict: {origin.inside_votes} of {len(origin.votes)} inside -> {verdict}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("message_id", nargs="?", type=int)
    parser.add_argument("--text", help="SQL LIKE pattern on the message text, e.g. 'Robin377:%%'")
    args = parser.parse_args()
    if args.message_id is None and not args.text:
        parser.error("give a message id or --text")

    await db.connect()
    try:
        ids = [args.message_id] if args.message_id is not None else await _find_ids(args.text)
        if not ids:
            print("No matching channel messages")
        for message_id in ids:
            await explain(message_id)
            print()
    finally:
        await db.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
