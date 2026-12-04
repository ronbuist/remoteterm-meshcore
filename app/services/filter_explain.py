"""Explain how the channel spam filters judge a stored channel message.

Re-runs every filter (basic filters, replay, geofence, with their exemptions)
on a message that was stored, using the *current* settings and repeater
locations, and reports each step. Read-only: nothing is recorded or changed.
Used by ``GET /messages/{id}/filter-explain`` and ``scripts/explain_geofence.py``.
"""

from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field

from app.models import Message
from app.path_utils import path_hops
from app.repository import AppSettingsRepository, ChannelRepository, MessageRepository
from app.services.channel_filters import basic_filter_checks, resolve_channel_filters
from app.services.geofence import (
    _current_radio_name,
    classify_path_origin,
    distance_km,
    geofence_active,
    located_repeaters_for_hops,
)

FILTER_LABELS = {
    "malformed": "Malformed",
    "one_byte": "1-byte path",
    "repeated_hop": "Repeated hop",
    "age": "Too old/new",
    "replay": "Replayed",
    "geofence": "Geofence",
}


class ExplainCandidate(BaseModel):
    name: str
    lat: float
    lon: float
    distance_km: float
    inside: bool


class ExplainHop(BaseModel):
    index: int = Field(description="1-based hop number")
    hop: str
    candidates: list[ExplainCandidate]
    repeated: Literal["first", "later"] | None = Field(
        default=None,
        description="first = repeated hash, counts once with inside candidates only; "
        "later = a later occurrence, ignored",
    )
    vote: Literal["in", "out"] | None = None


class ExplainRoute(BaseModel):
    received_at: int
    hop_count: int
    hash_bytes: int
    deciding: bool = Field(description="True for the first route, the one that decided")
    hops: list[ExplainHop]
    inside_votes: int = 0
    votes: int = 0
    verdict: Literal["drop", "keep", "unplaced", "not_judged"]
    note: str = ""


class ExplainCheck(BaseModel):
    reason: str
    label: str
    enabled: bool
    hit: bool
    detail: str = ""


class ExplainGeofence(BaseModel):
    active: bool
    on_for_channel: bool
    lat: float | None
    lon: float | None
    radius_km: float
    map_import: bool


class ExplainExemptions(BaseModel):
    radio_name: str
    mentioned: bool
    reply_window_minutes: int
    minutes_since_own_post: float | None
    within_reply_window: bool


class ExplainReplay(BaseModel):
    window_hours: int
    earlier_message_id: int | None


class FilterExplanation(BaseModel):
    message_id: int
    channel_name: str
    text: str
    received_at: int
    summary: str
    basic: list[ExplainCheck]
    replay: ExplainReplay
    geofence: ExplainGeofence
    exemptions: ExplainExemptions
    routes: list[ExplainRoute]


def _message_body(text: str, sender_name: str | None) -> str:
    """The text after "sender: ", as the basic filters see it."""
    if sender_name and text.startswith(f"{sender_name}: "):
        return text[len(sender_name) + 2 :]
    head, sep, rest = text.partition(": ")
    return rest if sep else text


async def explain_channel_message(message_id: int) -> FilterExplanation | None:
    """Explain the filters for one stored incoming channel message, or None."""
    message = await MessageRepository.get_by_id(message_id)
    if message is None or message.type != "CHAN":
        return None

    settings = await AppSettingsRepository.get()
    channel = await ChannelRepository.get_by_key(message.conversation_key)
    filters = resolve_channel_filters(settings, channel)
    first = message.paths[0] if message.paths else None

    checks = basic_filter_checks(
        filters,
        message_text=_message_body(message.text, message.sender_name),
        sender_timestamp=message.sender_timestamp,
        received_at=message.received_at,
        path=first.path if first else None,
        path_len=first.path_len if first else None,
    )
    basic = [
        ExplainCheck(
            reason=c.reason,
            label=FILTER_LABELS[c.reason],
            enabled=c.enabled,
            hit=c.hit,
            detail=c.detail,
        )
        for c in checks
    ]

    earlier = None
    if filters.replay_hours > 0:
        earlier = await MessageRepository.find_earlier_same_text(
            message.id,
            message.conversation_key,
            message.text,
            message.sender_timestamp,
            message.received_at,
            filters.replay_hours * 3600,
        )
    replay = ExplainReplay(window_hours=filters.replay_hours, earlier_message_id=earlier)

    geofence = ExplainGeofence(
        active=geofence_active(settings),
        on_for_channel=filters.geofence,
        lat=settings.geofence_lat,
        lon=settings.geofence_lon,
        radius_km=settings.geofence_radius_km,
        map_import=settings.map_import_enabled,
    )

    radio_name = _current_radio_name()
    window = settings.geofence_reply_window_minutes
    last_own = await MessageRepository.get_last_outgoing_channel_at(
        message.conversation_key.upper(), message.received_at
    )
    since = (message.received_at - last_own) / 60 if last_own is not None else None
    exemptions = ExplainExemptions(
        radio_name=radio_name,
        mentioned=bool(radio_name) and f"@[{radio_name}]".casefold() in message.text.casefold(),
        reply_window_minutes=window,
        minutes_since_own_post=round(since, 1) if since is not None else None,
        within_reply_window=window > 0 and since is not None and since <= window,
    )

    routes = [
        await _explain_route(path.path, path.path_len, path.received_at, index == 0, settings)
        for index, path in enumerate(message.paths or [])
    ]

    return FilterExplanation(
        message_id=message.id,
        channel_name=channel.name if channel else message.conversation_key,
        text=message.text,
        received_at=message.received_at,
        summary=_summary(message, basic, replay, geofence, exemptions, routes),
        basic=basic,
        replay=replay,
        geofence=geofence,
        exemptions=exemptions,
        routes=routes,
    )


async def _explain_route(
    path: str, path_len: int | None, received_at: int, deciding: bool, settings
) -> ExplainRoute:
    hops = path_hops(path, path_len)
    hash_bytes = len(hops[0]) // 2 if hops else 0
    base = {
        "received_at": received_at,
        "hop_count": len(hops),
        "hash_bytes": hash_bytes,
        "deciding": deciding,
    }
    if not hops:
        return ExplainRoute(**base, hops=[], verdict="not_judged", note="Direct (zero hops)")
    if not geofence_active(settings):
        located: dict = {}
    else:
        use_map = settings.map_import_enabled and len(hops[0]) >= 4
        located = await located_repeaters_for_hops(hops, use_map=use_map)

    counts = Counter(hops)
    seen: set[str] = set()
    explained: list[ExplainHop] = []
    for i, hop in enumerate(hops):
        repeated = None
        if counts[hop] > 1:
            repeated = "later" if hop in seen else "first"
            seen.add(hop)
        candidates = []
        if geofence_active(settings):
            for c in located.get(hop, []):
                if c.lat is None or c.lon is None:
                    continue
                d = distance_km(settings.geofence_lat, settings.geofence_lon, c.lat, c.lon)
                candidates.append(
                    ExplainCandidate(
                        name=c.name or c.public_key[:12],
                        lat=c.lat,
                        lon=c.lon,
                        distance_km=round(d, 1),
                        inside=d <= settings.geofence_radius_km,
                    )
                )
        explained.append(ExplainHop(index=i + 1, hop=hop, candidates=candidates, repeated=repeated))

    if not geofence_active(settings):
        return ExplainRoute(
            **base, hops=explained, verdict="not_judged", note="Geofence not configured"
        )

    origin = classify_path_origin(
        hops,
        located,
        settings.geofence_lat,
        settings.geofence_lon,
        settings.geofence_radius_km,
    )
    if origin is None:
        return ExplainRoute(
            **base, hops=explained, verdict="unplaced", note="No hop could be placed"
        )
    for vote in origin.votes:
        explained[vote.hop_index].vote = "in" if vote.inside else "out"
    return ExplainRoute(
        **base,
        hops=explained,
        inside_votes=origin.inside_votes,
        votes=len(origin.votes),
        verdict="drop" if origin.inside else "keep",
    )


def _summary(
    message: Message,
    basic: list[ExplainCheck],
    replay: ExplainReplay,
    geofence: ExplainGeofence,
    exemptions: ExplainExemptions,
    routes: list[ExplainRoute],
) -> str:
    """One line: what the filters would do with this message now, in ingest order."""
    if message.outgoing:
        return "Our own message: the filters don't apply."
    for check in basic:
        if check.enabled and check.hit:
            return f"Would now be hidden: {check.label.lower()} ({check.detail})."
    if replay.earlier_message_id is not None:
        return f"Would now be hidden: replay of message #{replay.earlier_message_id}."
    if not routes:
        return (
            "No route stored (it came through the radio's message queue), so the "
            "geofence couldn't judge it. No other filter applies."
        )
    if not geofence.active:
        return "No filter applies; the geofence is not configured."
    if not geofence.on_for_channel:
        return "No filter applies; the geofence is off for this channel."
    route = routes[0]
    if route.verdict == "drop":
        votes = f"{route.inside_votes} of {route.votes} inside"
        if exemptions.mentioned:
            return f"Geofence: {votes}, but kept because it mentions this radio."
        if exemptions.within_reply_window:
            return (
                f"Geofence: {votes}, but kept: received "
                f"{exemptions.minutes_since_own_post:g} min after our own post "
                f"(reply window {exemptions.reply_window_minutes} min)."
            )
        return f"Would now be hidden: geofence, {votes}."
    if route.verdict == "keep":
        return f"Kept: geofence {route.inside_votes} of {route.votes} inside."
    if route.verdict == "unplaced":
        return "Kept: no hop of the first route could be placed."
    return "Kept: no filter applies."
