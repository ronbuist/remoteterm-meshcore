"""Explain how the channel spam filters judge a stored channel message.

Command-line view of ``GET /api/messages/{id}/filter-explain`` (the "Why was
this kept?" button in the route dialog): re-runs every filter with the current
settings and repeater locations and prints each step. Read-only.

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
from app.services.filter_explain import explain_channel_message  # noqa: E402

MAX_HOPS_SHOWN = 12


async def _find_ids(text_pattern: str) -> list[int]:
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT id FROM messages WHERE type = 'CHAN' AND text LIKE ? ORDER BY id DESC LIMIT 5",
            (text_pattern,),
        ) as cursor:
            return [int(row["id"]) for row in await cursor.fetchall()]


def _time(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


async def explain(message_id: int) -> None:
    e = await explain_channel_message(message_id)
    if e is None:
        print(f"Message {message_id}: not found or not a channel message")
        return

    print(f"Message {e.message_id} on {e.channel_name}, received {_time(e.received_at)}")
    print(f"  {e.text[:70]}")
    print(f"  => {e.summary}")

    print("\n  Basic filters:")
    for c in e.basic:
        state = "on " if c.enabled else "off"
        result = "HIT" if c.hit else "ok "
        print(f"    {c.label:<13} {state} {result} {c.detail}")
    if e.replay.window_hours:
        found = (
            f"earlier copy #{e.replay.earlier_message_id}"
            if e.replay.earlier_message_id
            else "no earlier copy"
        )
        print(f"    Replay        on  {e.replay.window_hours} h window, {found}")
    else:
        print("    Replay        off")

    g = e.geofence
    print(
        f"\n  Geofence: centre {g.lat}, {g.lon}, radius {g.radius_km} km, "
        f"active={g.active}, on this channel={g.on_for_channel}, map import={g.map_import}"
    )
    x = e.exemptions
    since = "never" if x.minutes_since_own_post is None else f"{x.minutes_since_own_post:g} min"
    mention = (
        f"mentions @[{x.radio_name}]={x.mentioned}"
        if x.radio_name
        else "mention check: radio name unknown here (use the UI)"
    )
    print(
        f"  Exemptions: {mention}; "
        f"our last post {since} before, reply window {x.reply_window_minutes} min "
        f"-> within={x.within_reply_window}"
    )

    if not e.routes:
        print("\n  No stored route (came through the radio's message queue)")
    for n, r in enumerate(e.routes, start=1):
        deciding = ", decided" if r.deciding else ", echo"
        print(
            f"\n  Route {n} (received {_time(r.received_at)[11:]}, {r.hop_count} hops, "
            f"{r.hash_bytes}-byte hashes{deciding})"
        )
        for hop in r.hops[:MAX_HOPS_SHOWN]:
            note = {"first": "  [repeated: inside only]", "later": "  [repeated: ignored]"}.get(
                hop.repeated or "", ""
            )
            vote = f"  <- votes {hop.vote}" if hop.vote else ""
            if not hop.candidates:
                print(f"    hop {hop.index:>2} {hop.hop}: unknown{note}{vote}")
                continue
            parts = [
                f"{'IN ' if c.inside else 'out'} {c.distance_km:5.1f} km {c.name}"
                for c in hop.candidates
            ]
            print(f"    hop {hop.index:>2} {hop.hop}: " + " | ".join(parts) + note + vote)
        if r.hop_count > MAX_HOPS_SHOWN:
            print(f"    ... {r.hop_count - MAX_HOPS_SHOWN} more hops")
        if r.verdict in ("drop", "keep"):
            word = "DROP" if r.verdict == "drop" else "keep"
            print(f"    geofence: {r.inside_votes} of {r.votes} inside -> {word}")
        else:
            print(f"    geofence: {r.note or r.verdict}")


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
