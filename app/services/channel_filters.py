"""Per-channel spam filter settings, resolved against the global defaults.

Each channel can override the global filter settings (``channels.filter_*``):

- geofence: on for this channel or not (centre and radius stay global)
- replay window (hours), message age limit (minutes): null = global default,
  0 = off, N = custom value
- malformed, 1-byte path and repeated-hop filters: null = global default,
  or explicitly on / off
"""

from dataclasses import dataclass

from app.models import AppSettings, Channel
from app.path_utils import repeated_hop_hashes
from app.repository import AppSettingsRepository, ChannelRepository


@dataclass(frozen=True)
class ChannelFilters:
    geofence: bool
    replay_hours: int
    age_minutes: int
    malformed: bool
    one_byte: bool
    repeated_hop: bool = False


def resolve_channel_filters(settings: AppSettings, channel: Channel | None) -> ChannelFilters:
    if channel is None:
        return ChannelFilters(
            geofence=False,
            replay_hours=settings.replay_filter_hours or 0,
            age_minutes=settings.message_age_limit_minutes or 0,
            malformed=bool(settings.malformed_filter),
            one_byte=bool(settings.one_byte_filter),
            repeated_hop=bool(settings.repeated_hop_filter),
        )
    return ChannelFilters(
        geofence=channel.filter_geofence,
        replay_hours=(
            settings.replay_filter_hours or 0
            if channel.filter_replay_hours is None
            else channel.filter_replay_hours
        ),
        age_minutes=(
            settings.message_age_limit_minutes or 0
            if channel.filter_age_minutes is None
            else channel.filter_age_minutes
        ),
        malformed=(
            bool(settings.malformed_filter)
            if channel.filter_malformed is None
            else channel.filter_malformed
        ),
        one_byte=(
            bool(settings.one_byte_filter)
            if channel.filter_one_byte is None
            else channel.filter_one_byte
        ),
        repeated_hop=(
            bool(settings.repeated_hop_filter)
            if channel.filter_repeated_hop is None
            else channel.filter_repeated_hop
        ),
    )


async def channel_filters(conversation_key: str) -> ChannelFilters:
    settings = await AppSettingsRepository.get()
    channel = await ChannelRepository.get_by_key(conversation_key)
    return resolve_channel_filters(settings, channel)


MALFORMED_MAX_SKEW_SECONDS = 7 * 86400


@dataclass(frozen=True)
class BasicFilterCheck:
    """One basic filter applied to a channel message.

    ``hit`` says whether the message matches the filter's rule, ``enabled``
    whether the filter is on for the channel; the message is hidden only when
    both hold. Checks are listed in the order the filters are applied.
    """

    reason: str
    enabled: bool
    hit: bool
    detail: str = ""

    @property
    def hides(self) -> bool:
        return self.enabled and self.hit


def basic_filter_checks(
    filters: ChannelFilters,
    *,
    message_text: str,
    sender_timestamp: int | None,
    received_at: int,
    path: str | None,
    path_len: int | None,
) -> list[BasicFilterCheck]:
    """Evaluate the malformed, 1-byte path, repeated-hop and age filters.

    Every rule is evaluated whether its filter is on or not, so an explanation
    can also say what a switched-off filter would do. The sender timestamp is
    compared with ``received_at`` (the time we heard the packet).
    """
    malformed = ""
    if not sender_timestamp:
        malformed = "zero timestamp"
    elif abs(received_at - sender_timestamp) > MALFORMED_MAX_SKEW_SECONDS:
        malformed = "timestamp more than a week off"
    elif not message_text.strip():
        malformed = "no text"

    one_byte = bool(path and path_len and path_len > 0 and len(path) == 2 * path_len)
    repeated = repeated_hop_hashes(path, path_len) if path and path_len else []

    limit = filters.age_minutes
    age_detail = ""
    age_hit = False
    if sender_timestamp:
        skew = received_at - sender_timestamp
        if limit > 0 and abs(skew) > limit * 60:
            age_hit = True
        age_detail = f"stamped {abs(skew) // 60} min {'early' if skew >= 0 else 'ahead'}"

    return [
        BasicFilterCheck("malformed", filters.malformed, bool(malformed), malformed),
        BasicFilterCheck(
            "one_byte",
            filters.one_byte,
            one_byte,
            f"{path_len} hops with 1-byte hashes" if one_byte else "",
        ),
        BasicFilterCheck(
            "repeated_hop",
            filters.repeated_hop,
            bool(repeated),
            f"hop {', '.join(repeated)} occurs more than once" if repeated else "",
        ),
        BasicFilterCheck("age", limit > 0, age_hit, age_detail),
    ]
