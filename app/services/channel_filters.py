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
