"""Tests for the channel-message geofence filter (geofence_* settings).

A channel message whose first located repeater lies inside the circle is not
stored, broadcast or fanned out, unless it mentions us or arrives within the
reply window after one of our own messages on that channel.
"""

from unittest.mock import patch

import pytest

from app.models import CONTACT_TYPE_REPEATER, ContactUpsert
from app.repository import (
    AppSettingsRepository,
    ContactRepository,
    MessageRepository,
    RawPacketRepository,
)
from app.services.geofence import classify_path_origin, distance_km

CHANNEL_KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"
OTHER_CHANNEL_KEY = "0123456789ABCDEF0123456789ABCDEF"
T0 = 1_700_000_000
MINUTE = 60

AMSTERDAM = (52.37, 4.90)
DIEMEN = (52.34, 4.96)  # ~5 km from the centre
HARDERWIJK = (52.35, 5.62)  # ~49 km
GRONINGEN = (53.22, 6.57)  # ~146 km

AMS_KEY = "77581f" + "11" * 29
GRN_KEY = "c25ff6" + "22" * 29
UNLOCATED_KEY = "e7ce59" + "33" * 29
AMBIG_IN_KEY = "ab" + "01" * 31
AMBIG_OUT_KEY = "ab" + "02" * 31
ZUIVERINGSPARK_KEY = "64d4" + "44" * 30
FLEVO_KEY = "f1e4" + "55" * 30
ALBLASSERDAM_KEY = "b133" + "66" * 30
ETTEN_KEY = "ce3f" + "77" * 30
BREDA_KEY = "ceee" + "88" * 30

ZUIVERINGSPARK = (52.3667, 4.8329)
FLEVO = (52.3661, 4.9566)
ALBLASSERDAM = (51.8970, 4.6833)
ETTEN_LEUR = (51.5694, 4.6360)
BREDA = (51.5726, 4.8182)


async def _geofence_channel(key: str, name: str, *, on: bool = True) -> None:
    from app.repository import ChannelRepository

    await ChannelRepository.upsert(key=key, name=name, is_hashtag=name.startswith("#"))
    await ChannelRepository.update_filters(
        key, geofence=on, replay_hours=None, age_minutes=None, malformed=None
    )


async def _repeater(public_key: str, name: str, loc: tuple[float, float] | None) -> None:
    await ContactRepository.upsert(
        ContactUpsert(
            public_key=public_key,
            name=name,
            type=CONTACT_TYPE_REPEATER,
            lat=loc[0] if loc else None,
            lon=loc[1] if loc else None,
        )
    )


async def _ingest(
    mock_broadcast,
    *,
    path: str,
    path_len: int,
    text: str = "buy cheap stuff",
    sender: str = "Spammer",
    timestamp: int = T0,
    received_at: int = T0,
    channel_key: str = CHANNEL_KEY,
    channel_name: str | None = "Public",
):
    from app.packet_processor import create_message_from_decrypted

    packet_id, _ = await RawPacketRepository.create(
        f"pkt-{channel_key}-{text}-{timestamp}-{path}".encode(), received_at
    )
    with patch("app.packet_processor.broadcast_event", mock_broadcast):
        msg_id = await create_message_from_decrypted(
            packet_id=packet_id,
            channel_key=channel_key,
            sender=sender,
            message_text=text,
            timestamp=timestamp,
            received_at=received_at,
            path=path,
            path_len=path_len,
            channel_name=channel_name,
        )
    return msg_id, packet_id


async def _rows(channel_key: str = CHANNEL_KEY) -> list:
    return await MessageRepository.get_all(msg_type="CHAN", conversation_key=channel_key)


class TestGeofenceFilter:
    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=25,
            geofence_reply_window_minutes=30,
        )
        await _geofence_channel(CHANNEL_KEY, "Public")
        await _repeater(AMS_KEY, "AMS-Diemen", DIEMEN)
        await _repeater(GRN_KEY, "GRN-Stad", GRONINGEN)
        await _repeater(UNLOCATED_KEY, "NoLocation", None)
        await _repeater(AMBIG_IN_KEY, "Ambig-In", DIEMEN)
        await _repeater(AMBIG_OUT_KEY, "Ambig-Out", GRONINGEN)
        await _repeater(ZUIVERINGSPARK_KEY, "NL-AMS-Zuiveringspark", ZUIVERINGSPARK)
        await _repeater(FLEVO_KEY, "NL-AMS-RP-FLEVO", FLEVO)
        await _repeater(ALBLASSERDAM_KEY, "GM Solar Repeater", ALBLASSERDAM)
        await _repeater(ETTEN_KEY, "NL-ETT-Winkelhart", ETTEN_LEUR)
        await _repeater(BREDA_KEY, "nl-nb-brd-wolfslaar2", BREDA)

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    @pytest.mark.asyncio
    async def test_majority_inside_is_dropped(self, test_db, captured_broadcasts):
        broadcasts, mock_broadcast = captured_broadcasts
        msg_id, packet_id = await _ingest(mock_broadcast, path="775864d4f1e4c25f", path_len=4)

        assert msg_id is None
        assert await _rows() == []
        assert [b for b in broadcasts if b["type"] == "message"] == []
        packet = await RawPacketRepository.get_by_id(packet_id)
        assert packet is not None and packet[3] is None  # stays undecrypted

    @pytest.mark.asyncio
    async def test_single_hop_inside_is_dropped(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="77581f", path_len=1)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_one_misplaced_first_hop_is_outvoted(self, test_db, captured_broadcasts):
        """Spam whose hop 1 hash resolves to a repeater far away, then Amsterdam."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="b13364d4abf1e4c25f", path_len=5)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_outside_origin_passing_amsterdam_is_kept(self, test_db, captured_broadcasts):
        """Etten-Leur -> Breda -> ... -> Amsterdam: the first placed hops are outside."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="ce3fceeec25f775864d4", path_len=5)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_tie_is_kept(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="c25ff677581f", path_len=2)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_unlocated_hops_do_not_vote(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="e7ce5977581f64d4f1", path_len=3)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_ambiguous_hop_is_skipped(self, test_db, captured_broadcasts):
        """1-byte 'ab' matches a repeater inside and one outside; '77' votes alone."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="ab77", path_len=2)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_only_ambiguous_or_unknown_hops_keep_message(self, test_db, captured_broadcasts):
        """An ambiguous hop that isn't hop 1 and has no placed neighbour doesn't vote."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="eeab", path_len=2)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_ambiguous_first_hop_without_neighbours_counts_inside(
        self, test_db, captured_broadcasts
    ):
        _, mock_broadcast = captured_broadcasts
        await _repeater("abcd" + "c1" * 30, "Ambig2-In", DIEMEN)
        await _repeater("abcd" + "c2" * 30, "Ambig2-Out", GRONINGEN)
        msg_id, _ = await _ingest(mock_broadcast, path="abcdeeee", path_len=2)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_ambiguous_one_byte_first_hop_does_not_count_inside(
        self, test_db, captured_broadcasts
    ):
        """1-byte: a chance match in Amsterdam is far too likely to count."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="abee", path_len=2)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_ambiguous_hops_resolved_by_neighbours(self, test_db, captured_broadcasts):
        """Spam route of 29 Nov: hops 1 and 4 ambiguous (Amsterdam or Essen/Eindhoven),
        hops 3 and 5 unknown, then out of the circle via Bussum and Hilversum."""
        _, mock_broadcast = captured_broadcasts
        await AppSettingsRepository.update(geofence_radius_km=15)
        for key, name, loc in (
            ("0c1e" + "a1" * 30, "NL-AMS-RP-OOSTENBURG1", (52.3692, 4.9239)),
            ("0c1e" + "a2" * 30, "DE-NW-ME-HaH-TMP2", (51.2175, 7.0127)),
            ("055f" + "a3" * 30, "NL-AMS-RP-LEIPESHITOUWE", (52.3504, 4.8880)),
            ("8888" + "a4" * 30, "Ams Zuidas", (52.3367, 4.8737)),
            ("8888" + "a5" * 30, "NL-EHV-RP-Tube", (51.4221, 5.4763)),
            ("442f" + "a6" * 30, "NL-NH-BSS-ZUID", (52.2653, 5.1824)),
            ("7101" + "a7" * 30, "NL-NH-HVS", (52.2152, 5.1435)),
        ):
            await _repeater(key, name, loc)
        msg_id, _ = await _ingest(mock_broadcast, path="0c1e055ff4cd888889e3442f7101", path_len=7)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_ambiguous_first_hop_resolved_outside(self, test_db, captured_broadcasts):
        """A genuine Eindhoven message whose hop 1 hash also matches Amsterdam Zuidas."""
        _, mock_broadcast = captured_broadcasts
        for key, name, loc in (
            ("8888" + "a4" * 30, "Ams Zuidas", (52.3367, 4.8737)),
            ("8888" + "a5" * 30, "NL-EHV-RP-Tube", (51.4221, 5.4763)),
            ("e1e1" + "a8" * 30, "NL-EHV-Other", (51.4416, 5.4697)),
        ):
            await _repeater(key, name, loc)
        msg_id, _ = await _ingest(mock_broadcast, path="8888e1e1c25f", path_len=3)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_mention_is_kept(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(
            mock_broadcast, path="77581f", path_len=1, text="@[tenboer] hello from Amsterdam"
        )
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_reply_window(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await MessageRepository.create(
            msg_type="CHAN",
            text="TenBoer: test from Groningen",
            conversation_key=CHANNEL_KEY,
            sender_timestamp=T0,
            received_at=T0,
            outgoing=True,
        )
        kept, _ = await _ingest(
            mock_broadcast,
            path="77581f",
            path_len=1,
            text="heard you",
            timestamp=T0 + 10 * MINUTE,
            received_at=T0 + 10 * MINUTE,
        )
        dropped, _ = await _ingest(
            mock_broadcast,
            path="77581f",
            path_len=1,
            text="spam later",
            timestamp=T0 + 40 * MINUTE,
            received_at=T0 + 40 * MINUTE,
        )
        assert kept is not None
        assert dropped is None

    @pytest.mark.asyncio
    async def test_reply_window_zero_disables_it(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await AppSettingsRepository.update(geofence_reply_window_minutes=0)
        await MessageRepository.create(
            msg_type="CHAN",
            text="TenBoer: test",
            conversation_key=CHANNEL_KEY,
            sender_timestamp=T0,
            received_at=T0,
            outgoing=True,
        )
        msg_id, _ = await _ingest(
            mock_broadcast, path="77581f", path_len=1, timestamp=T0 + 60, received_at=T0 + 60
        )
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_unselected_channel_is_not_filtered(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(
            mock_broadcast,
            path="77581f",
            path_len=1,
            channel_key=OTHER_CHANNEL_KEY,
            channel_name="#groningen",
        )
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_channel_with_geofence_switched_on(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await _geofence_channel(OTHER_CHANNEL_KEY, "#whatever")
        msg_id, _ = await _ingest(
            mock_broadcast,
            path="77581f",
            path_len=1,
            channel_key=OTHER_CHANNEL_KEY,
            channel_name="#whatever",
        )
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_radius_zero_is_off(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await AppSettingsRepository.update(geofence_radius_km=0)
        msg_id, _ = await _ingest(mock_broadcast, path="77581f", path_len=1)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_echo_of_stored_message_still_adds_path(self, test_db, captured_broadcasts):
        """A copy that came in by an allowed route keeps collecting echo paths."""
        _, mock_broadcast = captured_broadcasts
        first, _ = await _ingest(mock_broadcast, path="c25ff6", path_len=1)
        echo, _ = await _ingest(mock_broadcast, path="77581fc25ff6", path_len=2)

        assert first is not None and echo is None
        rows = await _rows()
        assert len(rows) == 1
        assert {p.path for p in rows[0].paths or []} == {"c25ff6", "77581fc25ff6"}

    @pytest.mark.asyncio
    async def test_zero_hop_message_is_kept(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="", path_len=0)
        assert msg_id is not None


class TestClassifyPathOrigin:
    def test_distance(self):
        assert distance_km(*AMSTERDAM, *GRONINGEN) == pytest.approx(146, abs=3)

    def test_no_hops(self):
        assert classify_path_origin([], {}, *AMSTERDAM, 25) is None

    def test_only_first_three_placed_hops_vote(self):
        from app.models import Contact

        def located(key: str, loc: tuple[float, float]) -> list[Contact]:
            return [Contact(public_key=key * 32, name=key, type=2, lat=loc[0], lon=loc[1])]

        table = {
            "aa": located("aa", GRONINGEN),
            "bb": located("bb", DIEMEN),
            "cc": located("cc", DIEMEN),
            "dd": located("dd", GRONINGEN),
        }
        origin = classify_path_origin(["aa", "bb", "cc", "dd", "dd"], table, *AMSTERDAM, 25)
        assert origin is not None and origin.inside
        assert [v.hop for v in origin.votes] == ["aa", "bb", "cc"]
        assert origin.inside_votes == 2


class TestGeofenceSettings:
    @pytest.mark.asyncio
    async def test_defaults(self, test_db):
        settings = await AppSettingsRepository.get()
        assert settings.geofence_radius_km == 0
        assert settings.geofence_lat is None
        assert settings.geofence_reply_window_minutes == 10

    @pytest.mark.asyncio
    async def test_router_update_and_validation(self, test_db):
        from pydantic import ValidationError

        from app.routers.settings import AppSettingsUpdate, update_settings

        result = await update_settings(
            AppSettingsUpdate(
                geofence_lat=52.37,
                geofence_lon=4.9,
                geofence_radius_km=20,
                geofence_reply_window_minutes=15,
            )
        )
        assert result.geofence_lat == 52.37
        assert result.geofence_radius_km == 20
        assert result.geofence_reply_window_minutes == 15

        for bad in (
            {"geofence_lat": 91},
            {"geofence_lon": -181},
            {"geofence_radius_km": -1},
            {"geofence_radius_km": 1001},
            {"geofence_reply_window_minutes": 1441},
        ):
            with pytest.raises(ValidationError):
                AppSettingsUpdate(**bad)


class TestFilteredCounts:
    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=25,
            replay_filter_hours=24,
        )
        await _geofence_channel(CHANNEL_KEY, "Public")
        await _repeater(AMS_KEY, "AMS-Diemen", DIEMEN)
        await _repeater(GRN_KEY, "GRN-Stad", GRONINGEN)

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    @pytest.mark.asyncio
    async def test_counts_each_hidden_message_once(self, test_db, captured_broadcasts):
        import time

        from app.routers.channels import get_channel_detail

        _, mock_broadcast = captured_broadcasts
        now = int(time.time())
        # Geofenced spam, heard twice via different Amsterdam routes: one count.
        await _ingest(mock_broadcast, path="77581f", path_len=1, received_at=now, timestamp=now)
        await _ingest(mock_broadcast, path="7758ab", path_len=2, received_at=now + 1, timestamp=now)
        # A message from Groningen, then a replay of it with a new timestamp.
        await _ingest(
            mock_broadcast, path="c25ff6", path_len=1, text="hello", received_at=now, timestamp=now
        )
        await _ingest(
            mock_broadcast,
            path="c25ff6",
            path_len=1,
            text="hello",
            received_at=now + 5,
            timestamp=now + 5,
        )

        detail = await get_channel_detail(CHANNEL_KEY)
        assert detail.filtered_counts.geofence.all_time == 1
        assert detail.filtered_counts.geofence.last_1h == 1
        assert detail.filtered_counts.replay.all_time == 1
        assert detail.message_counts.all_time == 1


class TestPerChannelOverrides:
    """Per-channel filter settings: geofence on/off, replay/age/malformed overrides."""

    TEST_KEY = "9CD8FCF22A47333B591D96A2B848B73F"

    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=25,
            geofence_reply_window_minutes=0,
            replay_filter_hours=24,
            message_age_limit_minutes=60,
            malformed_filter=True,
        )
        await _repeater(AMS_KEY, "AMS-Diemen", DIEMEN)

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    async def _set(self, **filters):
        from app.repository import ChannelRepository

        await ChannelRepository.upsert(key=self.TEST_KEY, name="#test", is_hashtag=True)
        base = {"geofence": False, "replay_hours": None, "age_minutes": None, "malformed": None}
        base.update(filters)
        await ChannelRepository.update_filters(self.TEST_KEY, **base)

    async def _send(self, mock_broadcast, *, text="Bob: test", ts=T0, received=T0, path="c25ff6"):
        msg_id, _ = await _ingest(
            mock_broadcast,
            path=path,
            path_len=1,
            text=text,
            sender="",
            timestamp=ts,
            received_at=received,
            channel_key=self.TEST_KEY,
            channel_name="#test",
        )
        return msg_id

    @pytest.mark.asyncio
    async def test_global_defaults_apply(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await self._set()
        assert await self._send(mock_broadcast) is not None
        # Repeat of the same text later: replay (global 24 h).
        assert await self._send(mock_broadcast, ts=T0 + 600, received=T0 + 600) is None
        # Unset clock: malformed (global on).
        assert await self._send(mock_broadcast, text="New: hi", ts=1_000, received=T0) is None
        # Geofence is off for this channel: Amsterdam origin passes.
        assert await self._send(mock_broadcast, text="A: x", path="77581f") is not None

    @pytest.mark.asyncio
    async def test_channel_switches_filters_off(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await self._set(replay_hours=0, age_minutes=0, malformed=False)
        assert await self._send(mock_broadcast) is not None
        assert await self._send(mock_broadcast, ts=T0 + 600, received=T0 + 600) is not None
        assert await self._send(mock_broadcast, text="New: hi", ts=1_000, received=T0) is not None

    @pytest.mark.asyncio
    async def test_channel_custom_values_and_geofence(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await self._set(geofence=True, replay_hours=1, age_minutes=5)
        assert await self._send(mock_broadcast) is not None
        # Replay window 1 h: a repeat after 2 h is a new message, after 10 min a replay.
        assert await self._send(mock_broadcast, ts=T0 + 600, received=T0 + 600) is None
        assert await self._send(mock_broadcast, ts=T0 + 7200, received=T0 + 7200) is not None
        # Age 5 min.
        assert await self._send(mock_broadcast, text="C: late", ts=T0 - 400, received=T0) is None
        # Geofence on.
        assert await self._send(mock_broadcast, text="A: x", path="77581f") is None

    @pytest.mark.asyncio
    async def test_router(self, test_db):
        from fastapi import HTTPException
        from pydantic import ValidationError

        from app.repository import ChannelRepository
        from app.routers.channels import ChannelFiltersRequest, set_channel_filters

        await ChannelRepository.upsert(key=self.TEST_KEY, name="#test", is_hashtag=True)
        with patch("app.routers.channels.broadcast_event") as mock_bc:
            result = await set_channel_filters(
                self.TEST_KEY.lower(),
                ChannelFiltersRequest(geofence=True, replay_hours=0, malformed=False),
            )
        assert result.filter_geofence is True
        assert result.filter_replay_hours == 0
        assert result.filter_age_minutes is None
        assert result.filter_malformed is False
        assert mock_bc.call_args.args[0] == "channel"

        with pytest.raises(HTTPException):
            await set_channel_filters("00" * 16, ChannelFiltersRequest())
        with pytest.raises(ValidationError):
            ChannelFiltersRequest(age_minutes=10081)


@pytest.mark.asyncio
async def test_migration_moves_geofence_channel_list(test_db):
    """Migration 076 turns the old global channel list into per-channel switches."""
    import json

    from app.migrations._076_channel_filter_overrides import migrate
    from app.repository import ChannelRepository
    from app.repository.channels import db

    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.upsert(key=OTHER_CHANNEL_KEY, name="#nl", is_hashtag=True)
    await ChannelRepository.upsert(key="AB" * 16, name="#test", is_hashtag=True)
    async with db.tx() as conn:
        await conn.execute("UPDATE channels SET filter_geofence = NULL")
        await conn.execute(
            "UPDATE app_settings SET geofence_channels = ?",
            (json.dumps(["public", OTHER_CHANNEL_KEY.lower()]),),
        )
        await migrate(conn)

    assert (await ChannelRepository.get_by_key(CHANNEL_KEY)).filter_geofence is True
    assert (await ChannelRepository.get_by_key(OTHER_CHANNEL_KEY)).filter_geofence is True
    assert (await ChannelRepository.get_by_key("AB" * 16)).filter_geofence is False


class TestThreeByteFirstHop:
    """A 3-byte hop 1 with a single located match decides on its own."""

    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=15,
            geofence_reply_window_minutes=0,
        )
        await _geofence_channel(CHANNEL_KEY, "Public")
        for key, name, loc in (
            ("9a318d" + "b1" * 29, "NL-AMS-SLOTERMEER", (52.3838, 4.8291)),
            ("989aec" + "b2" * 29, "NL-HVS-PI6HVS", (52.2152, 5.1435)),
            ("333643" + "b3" * 29, "Almere Centrum", (52.3760, 5.2190)),
            ("bd252c" + "b4" * 29, "NL-BID-SGS", (52.4635, 5.7093)),
        ):
            await _repeater(key, name, loc)

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    @pytest.mark.asyncio
    async def test_amsterdam_hop1_jumping_to_high_site_is_dropped(
        self, test_db, captured_broadcasts
    ):
        """Spam of 30 Nov: Slotermeer, then Hilversum and Almere (both outside 15 km)."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="9a318d989aec333643bd252c", path_len=4)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_outside_hop1_through_amsterdam_is_kept(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="333643" + "9a318d" * 2, path_len=3)
        assert msg_id is not None

    @pytest.mark.asyncio
    async def test_two_byte_hop1_still_needs_majority(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="9a31989a3336", path_len=3)
        assert msg_id is not None


class TestRepeatedHashes:
    """A repeated hash counts once, and only with its inside candidates."""

    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=15,
            geofence_reply_window_minutes=0,
        )
        await _geofence_channel(CHANNEL_KEY, "Public")
        for key, name, loc in (
            ("b133" + "d1" * 30, "GM Solar Repeater", (51.8970, 4.6833)),
            ("238f" + "d2" * 30, "NL-AMS-Gyroscoopweg", (52.4004, 4.8400)),
            ("a303" + "d3" * 30, "NL-AMS-FSM-01", (52.3701, 4.9247)),
            ("8888" + "d4" * 30, "Ams Zuidas", (52.3367, 4.8737)),
            ("8888" + "d5" * 30, "NL-EHV-RP-Tube", (51.4221, 5.4763)),
            ("989a" + "d6" * 30, "NL-HVS-PI6HVS", (52.2152, 5.1435)),
            ("3336" + "d7" * 30, "Almere Centrum", (52.3760, 5.2190)),
        ):
            await _repeater(key, name, loc)

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    @pytest.mark.asyncio
    async def test_spam_route_of_30_nov_is_dropped(self, test_db, captured_broadcasts):
        """B133 -> Gyroscoopweg -> B133 -> FSM-01 -> 8888 -> ... -> Hilversum -> Almere."""
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(mock_broadcast, path="b133238fb133a3038888989a3336", path_len=7)
        assert msg_id is None

    @pytest.mark.asyncio
    async def test_repeated_three_byte_hop1_does_not_decide_alone(self):
        from app.models import Contact

        outside = Contact(public_key="aabbcc" + "00" * 29, name="Far", type=2, lat=53.2, lon=6.5)
        inside = Contact(public_key="ddeeff" + "00" * 29, name="Ams", type=2, lat=52.36, lon=4.9)
        origin = classify_path_origin(
            ["aabbcc", "ddeeff", "aabbcc"],
            {"aabbcc": [outside], "ddeeff": [inside]},
            *AMSTERDAM,
            15,
        )
        assert origin is not None and origin.inside
        assert [v.hop for v in origin.votes] == ["ddeeff"]

    @pytest.mark.asyncio
    async def test_amsterdam_ping_pong_route_of_3_dec_is_dropped(
        self, test_db, captured_broadcasts
    ):
        """66C2 -> A303 -> 8888 -> A303 -> 8888 -> Almere -> Lelystad: Robin377 spam."""
        await _repeater("66c2" + "d8" * 30, "NL-AMS Westhaven", (52.4170, 4.8260))
        await _repeater("66c2" + "d9" * 30, "Room PT", (53.4, 7.0))
        await _repeater("1d31" + "da" * 30, "Infinity-LOIC", (52.5, 5.47))
        _, mock_broadcast = captured_broadcasts
        msg_id, _ = await _ingest(
            mock_broadcast, path="66c2a3038888a30388883336" + "1d31", path_len=7
        )
        assert msg_id is None

    def test_repeated_hash_votes_once_and_only_inside(self):
        from app.models import Contact

        ams = Contact(public_key="a303" + "00" * 30, name="Ams", type=2, lat=52.37, lon=4.92)
        far = Contact(public_key="a303" + "11" * 30, name="Far", type=2, lat=51.4, lon=5.5)
        alm = Contact(public_key="3336" + "00" * 30, name="Almere", type=2, lat=52.376, lon=5.219)
        origin = classify_path_origin(
            ["a303", "3336", "a303"],
            {"a303": [ams, far], "3336": [alm]},
            *AMSTERDAM,
            15,
        )
        assert origin is not None
        assert [(v.hop_index, v.inside) for v in origin.votes] == [(0, True), (1, False)]
