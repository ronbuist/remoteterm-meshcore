"""Tests for importing repeater locations from the MeshCore map (map_import_* settings)."""

from unittest.mock import AsyncMock, patch

import pytest

from app.models import CONTACT_TYPE_REPEATER, ContactUpsert
from app.repository import (
    AppSettingsRepository,
    ContactRepository,
    MapRepeaterLocationRepository,
    MessageRepository,
    RawPacketRepository,
)
from app.services.map_import import run_map_import, select_nodes

AMSTERDAM = (52.37, 4.90)
DIEMEN = (52.34, 4.96)
GRONINGEN = (53.22, 6.57)
MUNICH = (48.07, 11.49)
EU_FREQ = 869.618

CHANNEL_KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"
T0 = 1_700_000_000


def _node(key: str, loc, *, type_: int = 2, freq: float = EU_FREQ, updated: str | None = None):
    return {
        "public_key": key,
        "type": type_,
        "adv_name": f"node-{key[:4]}",
        "adv_lat": loc[0],
        "adv_lon": loc[1],
        "params": {"freq": freq, "bw": 62.5, "cr": 8, "sf": 8},
        "updated_date": updated or "2026-11-20T10:00:00.000Z",
    }


AMS_KEY = "77581f" + "11" * 29
GRN_KEY = "c25ff6" + "22" * 29


class TestSelectNodes:
    def test_filters_type_area_frequency_and_missing_location(self):
        nodes = [
            _node(AMS_KEY, DIEMEN),  # kept
            _node("aa" * 32, DIEMEN, type_=3),  # room server: kept
            _node("bb" * 32, DIEMEN, type_=1),  # companion: dropped
            _node("cc" * 32, MUNICH),  # too far: dropped
            _node("dd" * 32, DIEMEN, freq=910.525),  # other band: dropped
            _node("ee" * 32, (0, 0)),  # no location: dropped
            {"public_key": "short", "type": 2, "adv_lat": 52.0, "adv_lon": 5.0},
            "garbage",
        ]
        rows = select_nodes(nodes, *AMSTERDAM, 300, EU_FREQ)
        assert sorted(r[0] for r in rows) == sorted([AMS_KEY, "aa" * 32])
        row = next(r for r in rows if r[0] == AMS_KEY)
        assert row[2] == 2 and row[3] == DIEMEN[0] and row[5] is not None

    def test_unknown_radio_frequency_keeps_all_bands(self):
        rows = select_nodes([_node("dd" * 32, DIEMEN, freq=910.525)], *AMSTERDAM, 300, None)
        assert len(rows) == 1

    def test_duplicate_key_keeps_newest(self):
        rows = select_nodes(
            [
                _node(AMS_KEY, DIEMEN, updated="2026-11-01T00:00:00.000Z"),
                _node(AMS_KEY.upper(), GRONINGEN, updated="2026-11-20T00:00:00.000Z"),
            ],
            *AMSTERDAM,
            300,
            EU_FREQ,
        )
        assert len(rows) == 1 and rows[0][3] == GRONINGEN[0]


class TestRunMapImport:
    @pytest.mark.asyncio
    async def test_needs_geofence_centre(self, test_db):
        with pytest.raises(ValueError):
            await run_map_import()

    @pytest.mark.asyncio
    async def test_replaces_table_and_records_stats(self, test_db):
        await AppSettingsRepository.update(geofence_lat=AMSTERDAM[0], geofence_lon=AMSTERDAM[1])
        fetch = AsyncMock(return_value=[_node(AMS_KEY, DIEMEN), _node(GRN_KEY, GRONINGEN)])
        with (
            patch("app.services.map_import.fetch_map_nodes", fetch),
            patch("app.services.map_import._radio_freq_mhz", return_value=EU_FREQ),
        ):
            assert await run_map_import() == 2
            fetch.return_value = [_node(GRN_KEY, GRONINGEN)]
            assert await run_map_import() == 1

        assert await MapRepeaterLocationRepository.count() == 1
        settings = await AppSettingsRepository.get()
        assert settings.map_import_count == 1
        assert settings.map_import_last_at is not None

    @pytest.mark.asyncio
    async def test_router_endpoint(self, test_db):
        from fastapi import HTTPException

        from app.routers.settings import run_map_import_now

        with pytest.raises(HTTPException) as no_centre:
            await run_map_import_now()
        assert no_centre.value.status_code == 400

        await AppSettingsRepository.update(geofence_lat=AMSTERDAM[0], geofence_lon=AMSTERDAM[1])
        with patch(
            "app.services.map_import.fetch_map_nodes", AsyncMock(side_effect=OSError("offline"))
        ):
            with pytest.raises(HTTPException) as failed:
                await run_map_import_now()
        assert failed.value.status_code == 502

        with (
            patch(
                "app.services.map_import.fetch_map_nodes",
                AsyncMock(return_value=[_node(AMS_KEY, DIEMEN)]),
            ),
            patch("app.services.map_import._radio_freq_mhz", return_value=None),
        ):
            result = await run_map_import_now()
        assert result.map_import_count == 1


class TestGeofenceUsesImportedLocations:
    @pytest.fixture(autouse=True)
    async def _setup(self, test_db):
        await AppSettingsRepository.update(
            geofence_lat=AMSTERDAM[0],
            geofence_lon=AMSTERDAM[1],
            geofence_radius_km=25,
            map_import_enabled=True,
        )
        from app.repository import ChannelRepository

        await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
        await ChannelRepository.update_filters(
            CHANNEL_KEY, geofence=True, replay_hours=None, age_minutes=None, malformed=None
        )
        # Heard by our radio, but its advert carried no location.
        await ContactRepository.upsert(
            ContactUpsert(public_key=AMS_KEY, name="AMS", type=CONTACT_TYPE_REPEATER)
        )
        await MapRepeaterLocationRepository.replace_all(
            [(AMS_KEY, "AMS (map)", 2, DIEMEN[0], DIEMEN[1], T0)]
        )

    @pytest.fixture(autouse=True)
    def _radio_name(self):
        with patch("app.services.geofence._current_radio_name", return_value="TenBoer"):
            yield

    async def _ingest(self, mock_broadcast, text: str):
        from app.packet_processor import create_message_from_decrypted

        packet_id, _ = await RawPacketRepository.create(f"pkt-{text}".encode(), T0)
        with patch("app.packet_processor.broadcast_event", mock_broadcast):
            return await create_message_from_decrypted(
                packet_id=packet_id,
                channel_key=CHANNEL_KEY,
                sender="Spammer",
                message_text=text,
                timestamp=T0,
                received_at=T0,
                path="77581f",
                path_len=1,
                channel_name="Public",
            )

    @pytest.mark.asyncio
    async def test_imported_location_places_the_hop(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        assert await self._ingest(mock_broadcast, "spam") is None
        assert await MessageRepository.get_all(msg_type="CHAN", conversation_key=CHANNEL_KEY) == []

    @pytest.mark.asyncio
    async def test_import_disabled_ignores_table(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await AppSettingsRepository.update(map_import_enabled=False)
        assert await self._ingest(mock_broadcast, "spam") is not None

    @pytest.mark.asyncio
    async def test_heard_location_wins_over_map(self, test_db, captured_broadcasts):
        _, mock_broadcast = captured_broadcasts
        await ContactRepository.upsert(
            ContactUpsert(
                public_key=AMS_KEY,
                name="AMS",
                type=CONTACT_TYPE_REPEATER,
                lat=GRONINGEN[0],
                lon=GRONINGEN[1],
            )
        )
        assert await self._ingest(mock_broadcast, "hello") is not None


class TestLocationsEndpoint:
    @pytest.mark.asyncio
    async def test_returns_locations_only_when_enabled(self, test_db):
        from app.routers.settings import get_map_import_locations

        await MapRepeaterLocationRepository.replace_all(
            [(AMS_KEY, "AMS (map)", 2, DIEMEN[0], DIEMEN[1], T0)]
        )
        assert await get_map_import_locations() == []

        await AppSettingsRepository.update(map_import_enabled=True)
        result = await get_map_import_locations()
        assert [(r.public_key, r.name, r.lat) for r in result] == [
            (AMS_KEY, "AMS (map)", DIEMEN[0])
        ]


@pytest.mark.asyncio
async def test_one_byte_paths_do_not_use_the_map_import(test_db, captured_broadcasts):
    """Against hundreds of imported repeaters a 1-byte hash is noise."""
    from app.packet_processor import create_message_from_decrypted
    from app.repository import ChannelRepository

    _, mock_broadcast = captured_broadcasts
    await AppSettingsRepository.update(
        geofence_lat=AMSTERDAM[0],
        geofence_lon=AMSTERDAM[1],
        geofence_radius_km=25,
        map_import_enabled=True,
    )
    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.update_filters(
        CHANNEL_KEY, geofence=True, replay_hours=None, age_minutes=None, malformed=None
    )
    await MapRepeaterLocationRepository.replace_all(
        [(AMS_KEY, "AMS (map)", 2, DIEMEN[0], DIEMEN[1], T0)]
    )
    packet_id, _ = await RawPacketRepository.create(b"pkt-1byte", T0)
    with (
        patch("app.packet_processor.broadcast_event", mock_broadcast),
        patch("app.services.geofence._current_radio_name", return_value="TenBoer"),
    ):
        msg_id = await create_message_from_decrypted(
            packet_id=packet_id,
            channel_key=CHANNEL_KEY,
            sender="Someone",
            message_text="hi",
            timestamp=T0,
            received_at=T0,
            path="77",
            path_len=1,
            channel_name="Public",
        )
    assert msg_id is not None
