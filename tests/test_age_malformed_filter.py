"""Message-age limit and malformed-message filter for incoming channel messages."""

from unittest.mock import patch

import pytest

from app.repository import AppSettingsRepository, MessageRepository, RawPacketRepository

CHANNEL_KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"
T0 = 1_800_000_000
MINUTE = 60
DAY = 86400


async def _ingest(mock_broadcast, *, text="hello", ts=T0, received=T0, sender="Alice"):
    from app.packet_processor import create_message_from_decrypted

    packet_id, _ = await RawPacketRepository.create(f"pkt-{text}-{ts}".encode(), received)
    with patch("app.packet_processor.broadcast_event", mock_broadcast):
        return await create_message_from_decrypted(
            packet_id=packet_id,
            channel_key=CHANNEL_KEY,
            sender=sender,
            message_text=text,
            timestamp=ts,
            received_at=received,
            path="c25f",
            path_len=1,
            channel_name="Public",
        )


async def _counts() -> dict:
    return await MessageRepository.get_filtered_channel_counts(CHANNEL_KEY)


@pytest.mark.asyncio
async def test_both_off_by_default(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    settings = await AppSettingsRepository.get()
    assert settings.message_age_limit_minutes == 0
    assert settings.malformed_filter is False
    assert await _ingest(mock_broadcast, ts=T0 - 30 * DAY) is not None
    assert await _ingest(mock_broadcast, text="   ", ts=0) is not None


@pytest.mark.asyncio
async def test_age_limit_drops_old_and_future_stamps(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(message_age_limit_minutes=60)

    assert await _ingest(mock_broadcast, text="fresh", ts=T0 - 59 * MINUTE) is not None
    assert await _ingest(mock_broadcast, text="old", ts=T0 - 61 * MINUTE) is None
    assert await _ingest(mock_broadcast, text="future", ts=T0 + 2 * DAY) is None
    assert (await _counts())["age"]["all_time"] == 2


@pytest.mark.asyncio
async def test_age_is_judged_against_receive_time(test_db, captured_broadcasts):
    """Historical decryption of an old packet uses its original receive time."""
    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(message_age_limit_minutes=60)
    assert await _ingest(mock_broadcast, ts=T0 - 10 * DAY, received=T0 - 10 * DAY + 30) is not None


@pytest.mark.asyncio
async def test_malformed(test_db, captured_broadcasts):
    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(malformed_filter=True)

    assert await _ingest(mock_broadcast, text="zero", ts=0) is None
    assert await _ingest(mock_broadcast, text="skewed", ts=T0 - 8 * DAY) is None
    assert await _ingest(mock_broadcast, text="   ", ts=T0) is None
    assert await _ingest(mock_broadcast, text="fine", ts=T0 - 6 * DAY) is not None
    assert (await _counts())["malformed"]["all_time"] == 3


@pytest.mark.asyncio
async def test_fallback_path_is_filtered_too(test_db, captured_broadcasts):
    from app.services.messages import create_fallback_channel_message

    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(message_age_limit_minutes=60)
    result = await create_fallback_channel_message(
        conversation_key=CHANNEL_KEY,
        message_text="hello from the future",
        sender_timestamp=T0 + DAY,
        received_at=T0,
        path=None,
        path_len=None,
        txt_type=0,
        sender_name="Spammer",
        channel_name="Public",
        broadcast_fn=mock_broadcast,
    )
    assert result is None


@pytest.mark.asyncio
async def test_settings_router(test_db):
    from pydantic import ValidationError

    from app.routers.settings import AppSettingsUpdate, update_settings

    result = await update_settings(
        AppSettingsUpdate(message_age_limit_minutes=120, malformed_filter=True)
    )
    assert result.message_age_limit_minutes == 120
    assert result.malformed_filter is True
    with pytest.raises(ValidationError):
        AppSettingsUpdate(message_age_limit_minutes=10081)


@pytest.mark.asyncio
async def test_one_byte_filter_global_and_per_channel(test_db, captured_broadcasts):
    from app.repository import ChannelRepository

    _, mock_broadcast = captured_broadcasts

    async def send(text: str, path: str, path_len: int):
        from app.packet_processor import create_message_from_decrypted

        packet_id, _ = await RawPacketRepository.create(f"pkt-{text}".encode(), T0)
        with patch("app.packet_processor.broadcast_event", mock_broadcast):
            return await create_message_from_decrypted(
                packet_id=packet_id,
                channel_key=CHANNEL_KEY,
                sender="Bob",
                message_text=text,
                timestamp=T0,
                received_at=T0,
                path=path,
                path_len=path_len,
                channel_name="Public",
            )

    assert await send("off by default", "ab", 1) is not None

    await AppSettingsRepository.update(one_byte_filter=True)
    assert await send("one byte", "abcd", 2) is None
    assert await send("two bytes", "abcd", 1) is not None
    assert await send("direct", "", 0) is not None
    assert (await _counts())["one_byte"]["all_time"] == 1

    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.update_filters(
        CHANNEL_KEY,
        geofence=False,
        replay_hours=None,
        age_minutes=None,
        malformed=None,
        one_byte=False,
    )
    assert await send("shown on this channel", "ab", 1) is not None
