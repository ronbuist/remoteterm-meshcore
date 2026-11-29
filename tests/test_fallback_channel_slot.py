"""A fallback channel message whose radio slot now resolves to another channel.

The companion reports CHANNEL_MSG_RECV by slot number. When the slot was
reloaded with a different channel since the message was decrypted (queued
messages drained at startup, TCP slot reloads), the message would be stored
as a copy on the wrong channel, without a path and with a new received time.
"""

from unittest.mock import patch

import pytest

from app.repository import AppSettingsRepository, MessageRepository, RawPacketRepository

TEST_KEY = "9CD8FCF22A47333B591D96A2B848B73F"
GRUNN_KEY = "0123456789ABCDEF0123456789ABCDEF"
T0 = 1_700_000_000


async def _fallback(mock_broadcast, *, key: str, text: str, ts: int, received: int):
    from app.services.messages import create_fallback_channel_message

    return await create_fallback_channel_message(
        conversation_key=key,
        message_text=text,
        sender_timestamp=ts,
        received_at=received,
        path=None,
        path_len=None,
        txt_type=0,
        sender_name="Bot",
        channel_name=None,
        broadcast_fn=mock_broadcast,
    )


@pytest.mark.asyncio
async def test_copy_on_another_channel_is_skipped(test_db, captured_broadcasts):
    from app.packet_processor import create_message_from_decrypted

    _, mock_broadcast = captured_broadcasts
    packet_id, _ = await RawPacketRepository.create(b"pkt-test-ack", T0)
    with patch("app.packet_processor.broadcast_event", mock_broadcast):
        original = await create_message_from_decrypted(
            packet_id=packet_id,
            channel_key=TEST_KEY,
            sender="Bot",
            message_text="ack @[TenBoer]",
            timestamp=T0,
            received_at=T0,
            path="c25f",
            path_len=1,
            channel_name="#test",
        )
    assert original is not None

    # Hours later, the same message comes out of the radio queue on the slot
    # that now holds #grunn.
    copy = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="ack @[TenBoer]", ts=T0, received=T0 + 7200
    )
    assert copy is None
    assert await MessageRepository.get_all(msg_type="CHAN", conversation_key=GRUNN_KEY) == []
    assert len(await MessageRepository.get_all(msg_type="CHAN", conversation_key=TEST_KEY)) == 1


@pytest.mark.asyncio
async def test_new_message_is_still_stored(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    stored = await _fallback(mock_broadcast, key=GRUNN_KEY, text="moi", ts=T0, received=T0)
    assert stored is not None


@pytest.mark.asyncio
async def test_same_text_different_time_is_stored(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await _fallback(mock_broadcast, key=TEST_KEY, text="test", ts=T0, received=T0)
    other = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="test", ts=T0 + 60, received=T0 + 60
    )
    assert other is not None


@pytest.mark.asyncio
async def test_hidden_replay_on_another_channel_is_skipped(test_db, captured_broadcasts):
    """A replay hidden on #test comes back from the queue a day later on #grunn."""
    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(replay_filter_hours=24)
    await _fallback(mock_broadcast, key=TEST_KEY, text="Test", ts=T0, received=T0)

    copy = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="Test", ts=T0 + 600, received=T0 + 30 * 3600
    )
    assert copy is None


@pytest.mark.asyncio
async def test_same_text_elsewhere_kept_without_replay_filter(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await _fallback(mock_broadcast, key=TEST_KEY, text="Test", ts=T0, received=T0)
    other = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="Test", ts=T0 + 600, received=T0 + 600
    )
    assert other is not None


@pytest.mark.asyncio
async def test_same_text_outside_window_is_stored(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(replay_filter_hours=1)
    await _fallback(mock_broadcast, key=TEST_KEY, text="Test", ts=T0, received=T0)
    later = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="Test", ts=T0 + 7200, received=T0 + 7200
    )
    assert later is not None


@pytest.mark.asyncio
async def test_message_hidden_by_a_filter_does_not_come_back(test_db, captured_broadcasts):
    """Geofenced spam replayed from the companion's history, now without a path."""
    _, mock_broadcast = captured_broadcasts
    await MessageRepository.record_filtered_channel_message(
        conversation_key=TEST_KEY,
        reason="geofence",
        text="Bot: buy stuff",
        sender_timestamp=T0,
        received_at=T0,
    )
    copy = await _fallback(
        mock_broadcast, key=GRUNN_KEY, text="buy stuff", ts=T0, received=T0 + 86400
    )
    assert copy is None
    same_channel = await _fallback(
        mock_broadcast, key=TEST_KEY, text="buy stuff", ts=T0, received=T0 + 86400
    )
    assert same_channel is None
