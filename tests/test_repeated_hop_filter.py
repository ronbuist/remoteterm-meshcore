"""Repeated-hop filter: hide channel messages whose route contains a hop hash twice."""

from unittest.mock import patch

import pytest

from app.path_utils import repeated_hop_hashes
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    MessageRepository,
    RawPacketRepository,
)

CHANNEL_KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"
T0 = 1_800_000_000

# 4 Dec spam: 77A8 -> 8888 -> A299 -> 8888 -> 89E3 -> 05DC -> 989A -> 3336 -> CB94
SPAM_PATH = "77a88888a299888889e305dc989a3336cb94"


async def _send(mock_broadcast, text: str, path: str, path_len: int):
    from app.packet_processor import create_message_from_decrypted

    packet_id, _ = await RawPacketRepository.create(f"pkt-{text}".encode(), T0)
    with patch("app.packet_processor.broadcast_event", mock_broadcast):
        return await create_message_from_decrypted(
            packet_id=packet_id,
            channel_key=CHANNEL_KEY,
            sender="Eline",
            message_text=text,
            timestamp=T0,
            received_at=T0,
            path=path,
            path_len=path_len,
            channel_name="Public",
        )


class TestRepeatedHopHashes:
    def test_spam_path(self):
        assert repeated_hop_hashes(SPAM_PATH, 9) == ["8888"]

    def test_ping_pong_reports_each_hash_once(self):
        assert repeated_hop_hashes("66c2a3038888a30388883336", 6) == ["a303", "8888"]

    def test_clean_path(self):
        assert repeated_hop_hashes("c25fa6d73336", 3) == []

    def test_three_byte_hashes(self):
        assert repeated_hop_hashes("aabbccddeeffaabbcc", 3) == ["aabbcc"]

    def test_one_byte_paths_are_ignored(self):
        assert repeated_hop_hashes("abcdab", 3) == []

    def test_direct_message(self):
        assert repeated_hop_hashes("", 0) == []


@pytest.mark.asyncio
async def test_filter_global_and_per_channel(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts

    assert await _send(mock_broadcast, "off by default", SPAM_PATH, 9) is not None

    await AppSettingsRepository.update(repeated_hop_filter=True)
    assert await _send(mock_broadcast, "forged start", SPAM_PATH, 9) is None
    assert await _send(mock_broadcast, "clean route", "c25fa6d73336", 3) is not None
    assert await _send(mock_broadcast, "one byte repeat", "abcdab", 3) is not None
    assert await _send(mock_broadcast, "direct", "", 0) is not None
    counts = await MessageRepository.get_filtered_channel_counts(CHANNEL_KEY)
    assert counts["repeated_hop"]["all_time"] == 1

    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.update_filters(
        CHANNEL_KEY,
        geofence=False,
        replay_hours=None,
        age_minutes=None,
        malformed=None,
        repeated_hop=False,
    )
    assert await _send(mock_broadcast, "shown on this channel", SPAM_PATH, 9) is not None
    channel = await ChannelRepository.get_by_key(CHANNEL_KEY)
    assert channel is not None and channel.filter_repeated_hop is False


@pytest.mark.asyncio
async def test_per_channel_hide_without_global(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.update_filters(
        CHANNEL_KEY,
        geofence=False,
        replay_hours=None,
        age_minutes=None,
        malformed=None,
        repeated_hop=True,
    )
    assert await _send(mock_broadcast, "hidden here", SPAM_PATH, 9) is None


@pytest.mark.asyncio
async def test_settings_and_channel_routers(test_db):
    from app.routers.channels import ChannelFiltersRequest, set_channel_filters
    from app.routers.settings import AppSettingsUpdate, update_settings

    settings = await update_settings(AppSettingsUpdate(repeated_hop_filter=True))
    assert settings.repeated_hop_filter is True

    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    channel = await set_channel_filters(
        CHANNEL_KEY, ChannelFiltersRequest(geofence=False, repeated_hop=False)
    )
    assert channel.filter_repeated_hop is False
