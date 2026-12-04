"""Explaining how the channel spam filters judge a stored message."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.models import CONTACT_TYPE_REPEATER, ContactUpsert
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    ContactRepository,
    MessageRepository,
)
from app.services.filter_explain import explain_channel_message

CHANNEL_KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"
T0 = 1_800_000_000
AMSTERDAM = (52.37, 4.90)

# 4 Dec spam: 77A8 -> 8888 -> A299 -> 8888 -> 89E3 -> 05DC -> 989A -> 3336 -> CB94
SPAM_PATH = "77a88888a299888889e305dc989a3336cb94"


@pytest.fixture(autouse=True)
async def _setup(test_db):
    await AppSettingsRepository.update(
        geofence_lat=AMSTERDAM[0],
        geofence_lon=AMSTERDAM[1],
        geofence_radius_km=15,
        geofence_reply_window_minutes=5,
    )
    await ChannelRepository.upsert(key=CHANNEL_KEY, name="Public")
    await ChannelRepository.update_filters(
        CHANNEL_KEY, geofence=True, replay_hours=None, age_minutes=None, malformed=None
    )
    for key, name, loc in (
        ("8888" + "d4" * 30, "Ams Zuidas", (52.3367, 4.8737)),
        ("8888" + "d5" * 30, "NL-EHV-RP-Tube", (51.4221, 5.4763)),
        ("989a" + "d6" * 30, "NL-HVS-PI6HVS", (52.2152, 5.1435)),
        ("3336" + "d7" * 30, "Almere Centrum", (52.3760, 5.2190)),
        ("cb94" + "d8" * 30, "PE1HTB-RAK", (52.9263, 5.8207)),
        ("a303" + "d9" * 30, "NL-AMS-FSM-01", (52.3701, 4.9247)),
    ):
        await ContactRepository.upsert(
            ContactUpsert(
                public_key=key, name=name, type=CONTACT_TYPE_REPEATER, lat=loc[0], lon=loc[1]
            )
        )
    with patch("app.services.filter_explain._current_radio_name", return_value="TenBoer"):
        yield


async def _store(text: str, *, path: str | None, path_len: int | None, **kwargs) -> int:
    msg_id = await MessageRepository.create(
        msg_type="CHAN",
        text=text,
        received_at=kwargs.pop("received_at", T0),
        conversation_key=CHANNEL_KEY,
        sender_timestamp=kwargs.pop("sender_timestamp", T0),
        path=path,
        path_len=path_len,
        sender_name=text.split(": ")[0],
        **kwargs,
    )
    assert msg_id is not None
    return msg_id


@pytest.mark.asyncio
async def test_spam_of_4_dec_kept_by_geofence():
    msg_id = await _store("Eline: hallo", path=SPAM_PATH, path_len=9)
    e = await explain_channel_message(msg_id)
    assert e is not None
    assert e.summary == "Kept: geofence 1 of 3 inside."

    route = e.routes[0]
    assert route.deciding and route.verdict == "keep" and route.hash_bytes == 2
    assert [h.hop for h in route.hops][:4] == ["77a8", "8888", "a299", "8888"]
    assert route.hops[1].repeated == "first" and route.hops[1].vote == "in"
    assert route.hops[3].repeated == "later" and route.hops[3].vote is None
    assert {c.name for c in route.hops[1].candidates} == {"Ams Zuidas", "NL-EHV-RP-Tube"}
    assert [h.index for h in route.hops if h.vote == "out"] == [7, 8]

    repeated = next(c for c in e.basic if c.reason == "repeated_hop")
    assert repeated.hit and not repeated.enabled and "8888" in repeated.detail


@pytest.mark.asyncio
async def test_repeated_hop_filter_on_reports_hide():
    await AppSettingsRepository.update(repeated_hop_filter=True)
    msg_id = await _store("Eline: hallo", path=SPAM_PATH, path_len=9)
    e = await explain_channel_message(msg_id)
    assert e is not None
    assert e.summary.startswith("Would now be hidden: repeated hop")


@pytest.mark.asyncio
async def test_inside_route_kept_by_reply_window():
    await MessageRepository.create(
        msg_type="CHAN",
        text="TenBoer: hoi",
        received_at=T0 - 120,
        conversation_key=CHANNEL_KEY,
        sender_timestamp=T0 - 120,
        outgoing=True,
    )
    msg_id = await _store("Bob: hoi terug", path="a3038888", path_len=2)
    e = await explain_channel_message(msg_id)
    assert e is not None
    assert e.exemptions.within_reply_window and e.exemptions.minutes_since_own_post == 2
    assert "reply window 5 min" in e.summary


@pytest.mark.asyncio
async def test_inside_route_kept_by_mention():
    msg_id = await _store("Bob: @[TenBoer] hoi", path="a3038888", path_len=2)
    e = await explain_channel_message(msg_id)
    assert e is not None and e.exemptions.mentioned
    assert "mentions this radio" in e.summary


@pytest.mark.asyncio
async def test_inside_route_without_exemption_would_be_hidden():
    msg_id = await _store("Bob: spam", path="a3038888", path_len=2)
    e = await explain_channel_message(msg_id)
    assert e is not None
    assert e.summary == "Would now be hidden: geofence, 2 of 2 inside."


@pytest.mark.asyncio
async def test_replay_of_earlier_message():
    await ChannelRepository.update_filters(
        CHANNEL_KEY, geofence=True, replay_hours=24, age_minutes=None, malformed=None
    )
    first = await _store("Ann: zelfde tekst", path="989a", path_len=1, received_at=T0 - 600)
    msg_id = await _store(
        "Ann: zelfde tekst", path="989a", path_len=1, sender_timestamp=T0 + 5, received_at=T0
    )
    e = await explain_channel_message(msg_id)
    assert e is not None
    assert e.replay.earlier_message_id == first
    assert e.summary == f"Would now be hidden: replay of message #{first}."


@pytest.mark.asyncio
async def test_queue_copy_without_route():
    msg_id = await _store("Bob: via queue", path=None, path_len=None)
    e = await explain_channel_message(msg_id)
    assert e is not None and e.routes == []
    assert "message queue" in e.summary


@pytest.mark.asyncio
async def test_router_404_for_unknown_message():
    from app.routers.messages import get_filter_explanation

    with pytest.raises(HTTPException) as exc:
        await get_filter_explanation(999999)
    assert exc.value.status_code == 404

    msg_id = await _store("Bob: ok", path="989a", path_len=1)
    result = await get_filter_explanation(msg_id)
    assert result.message_id == msg_id
