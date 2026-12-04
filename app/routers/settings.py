import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.models import (
    CONTACT_TYPE_REPEATER,
    MAX_GEOFENCE_RADIUS_KM,
    MAX_GEOFENCE_REPLY_WINDOW_MINUTES,
    MAX_MAP_IMPORT_RADIUS_KM,
    MAX_MESSAGE_AGE_LIMIT_MINUTES,
    MAX_REPLAY_FILTER_HOURS,
    MAX_SEND_GAP_SECONDS,
    AppSettings,
    MapRepeaterLocation,
    TelemetryHistoryEntry,
)
from app.path_utils import normalize_repeater_prefixes
from app.region_scope import normalize_region_scope
from app.repository import (
    AppSettingsRepository,
    ChannelRepository,
    ContactRepository,
    MapRepeaterLocationRepository,
    RepeaterTelemetryRepository,
)
from app.services.ollama_summary import OllamaConfigError, normalize_ollama_base_url
from app.telemetry_interval import (
    DEFAULT_TELEMETRY_INTERVAL_HOURS,
    TELEMETRY_INTERVAL_OPTIONS_HOURS,
    clamp_telemetry_interval,
    legal_interval_options,
    next_run_timestamp_utc,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])

MAX_TRACKED_TELEMETRY_REPEATERS = 8
MAX_TRACKED_TELEMETRY_CONTACTS = 8


class AppSettingsUpdate(BaseModel):
    max_radio_contacts: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description=(
            "Configured radio contact capacity used for maintenance thresholds and "
            "background refill behavior"
        ),
    )
    auto_decrypt_dm_on_advert: bool | None = Field(
        default=None,
        description="Whether to attempt historical DM decryption on new contact advertisement",
    )
    advert_interval: int | None = Field(
        default=None,
        ge=0,
        description="Periodic advertisement interval in seconds (0 = disabled, minimum 3600)",
    )
    flood_scope: str | None = Field(
        default=None,
        description="Outbound flood scope / region name (empty = disabled)",
    )
    known_regions: list[str] | None = Field(
        default=None,
        description=(
            "Region scope names used to decode incoming transport-scoped packets "
            "(stored without a leading '#')"
        ),
    )
    blocked_keys: list[str] | None = Field(
        default=None,
        description="Public keys whose messages are hidden from the UI",
    )
    blocked_names: list[str] | None = Field(
        default=None,
        description="Display names whose messages are hidden from the UI",
    )
    discovery_blocked_types: list[int] | None = Field(
        default=None,
        description=(
            "Contact type codes (1=Client, 2=Repeater, 3=Room, 4=Sensor) whose "
            "advertisements should not create new contacts"
        ),
    )
    auto_resend_channel: bool | None = Field(
        default=None,
        description="Auto-resend channel messages once if no echo heard within 2 seconds",
    )
    auto_resend_ignore_repeaters: list[str] | None = Field(
        default=None,
        description=(
            "Repeater public-key prefixes (hex, 1-32 bytes) whose echoes don't count "
            "as heard for auto-resend"
        ),
    )
    telemetry_interval_hours: int | None = Field(
        default=None,
        description=(
            "Preferred tracked-repeater telemetry interval in hours. "
            f"Must be one of {list(TELEMETRY_INTERVAL_OPTIONS_HOURS)}. "
            "Effective interval is clamped up to the shortest legal value "
            "based on the current tracked-repeater count."
        ),
    )
    telemetry_routed_hourly: bool | None = Field(
        default=None,
        description=(
            "When enabled, tracked repeaters with a direct or routed (non-flood) "
            "path are polled every hour instead of on the normal scheduled interval."
        ),
    )
    ollama_enabled: bool | None = Field(
        default=None, description="Enable Ollama unread-summary banners for channels"
    )
    ollama_base_url: str | None = Field(
        default=None, description="Base URL of the Ollama server (e.g. http://localhost:11434)"
    )
    ollama_model: str | None = Field(
        default=None, description="Ollama model for unread summaries (e.g. phi3:mini)"
    )
    send_gap_seconds: float | None = Field(
        default=None,
        ge=0,
        le=MAX_SEND_GAP_SECONDS,
        description="Longest wait between outgoing sends when no echo is heard (0 = no wait)",
    )
    replay_filter_hours: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REPLAY_FILTER_HOURS,
        description=(
            "Hide channel messages whose text repeats one from the last N hours "
            "with a different timestamp (0 = off)"
        ),
    )
    geofence_lat: float | None = Field(
        default=None, ge=-90, le=90, description="Latitude of the geofence centre"
    )
    geofence_lon: float | None = Field(
        default=None, ge=-180, le=180, description="Longitude of the geofence centre"
    )
    geofence_radius_km: float | None = Field(
        default=None,
        ge=0,
        le=MAX_GEOFENCE_RADIUS_KM,
        description=(
            "Drop channel messages whose first located repeater is within this many km "
            "of the geofence centre (0 = off)"
        ),
    )
    geofence_channels: list[str] | None = Field(
        default=None,
        description="Channels the geofence applies to, by name or 32-hex channel key",
    )
    geofence_reply_window_minutes: int | None = Field(
        default=None,
        ge=0,
        le=MAX_GEOFENCE_REPLY_WINDOW_MINUTES,
        description=(
            "Let geofenced messages through for this many minutes after our own "
            "message on that channel (0 = off)"
        ),
    )
    message_age_limit_minutes: int | None = Field(
        default=None,
        ge=0,
        le=MAX_MESSAGE_AGE_LIMIT_MINUTES,
        description="Hide channel messages stamped more than this many minutes off (0 = off)",
    )
    malformed_filter: bool | None = Field(
        default=None,
        description="Hide channel messages with a bad timestamp or no text",
    )
    one_byte_filter: bool | None = Field(
        default=None,
        description="Hide channel messages whose path uses 1-byte hop hashes",
    )
    repeated_hop_filter: bool | None = Field(
        default=None,
        description="Hide channel messages whose route contains the same hop hash twice",
    )
    map_import_enabled: bool | None = Field(
        default=None,
        description="Import repeater locations from the MeshCore map once a day",
    )
    map_import_radius_km: float | None = Field(
        default=None,
        gt=0,
        le=MAX_MAP_IMPORT_RADIUS_KM,
        description="Only import map repeaters within this many km of the geofence centre",
    )


class BlockKeyRequest(BaseModel):
    key: str = Field(description="Public key to toggle block status")


class BlockNameRequest(BaseModel):
    name: str = Field(description="Display name to toggle block status")


class FavoriteRequest(BaseModel):
    type: Literal["channel", "contact"] = Field(description="'channel' or 'contact'")
    id: str = Field(description="Channel key or contact public key")


class FavoriteToggleResponse(BaseModel):
    type: Literal["channel", "contact"]
    id: str
    favorite: bool


class MuteChannelRequest(BaseModel):
    key: str = Field(description="Channel key to toggle mute status")


class MuteChannelToggleResponse(BaseModel):
    key: str
    muted: bool


class TrackedTelemetryRequest(BaseModel):
    public_key: str = Field(description="Public key of the repeater to toggle tracking")


class TelemetrySchedule(BaseModel):
    """Surface of telemetry scheduling derivations for the UI.

    ``preferred_hours`` is the stored user choice. ``effective_hours`` is the
    value the scheduler actually uses (preferred, clamped up to the shortest
    legal interval given the current tracked-repeater count). ``options``
    lists the subset of the menu that is legal at the current count; the UI
    should hide anything not in this list. ``next_run_at`` is the Unix
    timestamp (seconds, UTC) of the next scheduled cycle, or ``None`` when
    no repeaters are tracked (nothing to schedule).
    """

    preferred_hours: int = Field(description="User's saved telemetry interval preference")
    effective_hours: int = Field(description="Scheduler's clamped interval")
    options: list[int] = Field(description="Legal interval choices at the current count")
    tracked_count: int = Field(description="Number of repeaters currently tracked")
    max_tracked: int = Field(description="Maximum number of repeaters that can be tracked")
    next_run_at: int | None = Field(
        default=None,
        description="Unix timestamp (UTC seconds) of the next scheduled flood cycle",
    )
    routed_hourly: bool = Field(
        default=False,
        description="Whether hourly routed/direct-path telemetry is enabled",
    )
    next_routed_run_at: int | None = Field(
        default=None,
        description=(
            "Unix timestamp (UTC seconds) of the next hourly routed/direct check, "
            "or None when routed_hourly is off or no repeaters are tracked"
        ),
    )


class TrackedTelemetryResponse(BaseModel):
    tracked_telemetry_repeaters: list[str] = Field(
        description="Current list of tracked repeater public keys"
    )
    names: dict[str, str] = Field(
        description="Map of public key to display name for tracked repeaters"
    )
    schedule: TelemetrySchedule = Field(description="Current scheduling state")


def _build_schedule(
    tracked_count: int,
    preferred_hours: int | None,
    routed_hourly: bool = False,
) -> TelemetrySchedule:
    pref = (
        preferred_hours
        if preferred_hours in TELEMETRY_INTERVAL_OPTIONS_HOURS
        else DEFAULT_TELEMETRY_INTERVAL_HOURS
    )
    effective = clamp_telemetry_interval(pref, tracked_count)
    has_tracked = tracked_count > 0
    return TelemetrySchedule(
        preferred_hours=pref,
        effective_hours=effective,
        options=legal_interval_options(tracked_count),
        tracked_count=tracked_count,
        max_tracked=MAX_TRACKED_TELEMETRY_REPEATERS,
        next_run_at=next_run_timestamp_utc(effective) if has_tracked else None,
        routed_hourly=routed_hourly,
        next_routed_run_at=(next_run_timestamp_utc(1) if has_tracked and routed_hourly else None),
    )


@router.get("", response_model=AppSettings)
async def get_settings() -> AppSettings:
    """Get current application settings."""
    return await AppSettingsRepository.get()


@router.patch("", response_model=AppSettings)
async def update_settings(update: AppSettingsUpdate) -> AppSettings:
    """Update application settings.

    Settings are persisted to the database and survive restarts.
    """
    kwargs = {}
    if update.max_radio_contacts is not None:
        logger.info("Updating max_radio_contacts to %d", update.max_radio_contacts)
        kwargs["max_radio_contacts"] = update.max_radio_contacts

    if update.auto_decrypt_dm_on_advert is not None:
        logger.info("Updating auto_decrypt_dm_on_advert to %s", update.auto_decrypt_dm_on_advert)
        kwargs["auto_decrypt_dm_on_advert"] = update.auto_decrypt_dm_on_advert

    if update.advert_interval is not None:
        # Enforce minimum 1-hour interval; 0 means disabled
        interval = update.advert_interval
        if 0 < interval < 3600:
            interval = 3600
        logger.info("Updating advert_interval to %d", interval)
        kwargs["advert_interval"] = interval

    # Known regions for scope decoding. Normalize to user-facing form (no leading
    # '#'), trim blanks, and dedupe case-insensitively while preserving order.
    known_regions_changed = False
    if update.known_regions is not None:
        cleaned_regions: list[str] = []
        seen_regions: set[str] = set()
        for raw_name in update.known_regions:
            name = (raw_name or "").strip()
            if name.startswith("#"):
                name = name[1:].strip()
            if name and name.lower() not in seen_regions:
                seen_regions.add(name.lower())
                cleaned_regions.append(name)
        current = await AppSettingsRepository.get()
        known_regions_changed = cleaned_regions != current.known_regions
        kwargs["known_regions"] = cleaned_regions

    # Block lists
    if update.blocked_keys is not None:
        kwargs["blocked_keys"] = [k.lower() for k in update.blocked_keys]
    if update.blocked_names is not None:
        kwargs["blocked_names"] = update.blocked_names

    # Discovery blocked types
    if update.discovery_blocked_types is not None:
        # Only allow valid contact type codes (1-4)
        valid = [t for t in update.discovery_blocked_types if t in (1, 2, 3, 4)]
        kwargs["discovery_blocked_types"] = sorted(set(valid))

    # Auto-resend channel
    if update.auto_resend_channel is not None:
        kwargs["auto_resend_channel"] = update.auto_resend_channel
    if update.auto_resend_ignore_repeaters is not None:
        try:
            cleaned_prefixes = normalize_repeater_prefixes(update.auto_resend_ignore_repeaters)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        logger.info("Updating auto_resend_ignore_repeaters to %s", cleaned_prefixes)
        kwargs["auto_resend_ignore_repeaters"] = cleaned_prefixes

    # Telemetry interval preference. Invalid values fall back to default
    # rather than 400-ing so a stale client can't brick settings saves.
    if update.telemetry_interval_hours is not None:
        raw_interval = update.telemetry_interval_hours
        if raw_interval not in TELEMETRY_INTERVAL_OPTIONS_HOURS:
            logger.warning(
                "telemetry_interval_hours=%r is not in the menu; defaulting to %d",
                raw_interval,
                DEFAULT_TELEMETRY_INTERVAL_HOURS,
            )
            raw_interval = DEFAULT_TELEMETRY_INTERVAL_HOURS
        logger.info("Updating telemetry_interval_hours to %d", raw_interval)
        kwargs["telemetry_interval_hours"] = raw_interval

    # Telemetry routed hourly
    if update.telemetry_routed_hourly is not None:
        logger.info("Updating telemetry_routed_hourly to %s", update.telemetry_routed_hourly)
        kwargs["telemetry_routed_hourly"] = update.telemetry_routed_hourly

    if update.ollama_enabled is not None:
        logger.info("Updating ollama_enabled to %s", update.ollama_enabled)
        kwargs["ollama_enabled"] = update.ollama_enabled

    if update.ollama_base_url is not None:
        try:
            kwargs["ollama_base_url"] = normalize_ollama_base_url(update.ollama_base_url)
        except OllamaConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        logger.info("Updating ollama_base_url to %s", kwargs["ollama_base_url"])

    if update.ollama_model is not None:
        kwargs["ollama_model"] = update.ollama_model.strip()
        logger.info("Updating ollama_model to %r", kwargs["ollama_model"])

    if update.send_gap_seconds is not None:
        logger.info("Updating send_gap_seconds to %s", update.send_gap_seconds)
        kwargs["send_gap_seconds"] = update.send_gap_seconds
    if update.replay_filter_hours is not None:
        logger.info("Updating replay_filter_hours to %s", update.replay_filter_hours)
        kwargs["replay_filter_hours"] = update.replay_filter_hours
    if update.geofence_lat is not None:
        kwargs["geofence_lat"] = update.geofence_lat
    if update.geofence_lon is not None:
        kwargs["geofence_lon"] = update.geofence_lon
    if update.geofence_radius_km is not None:
        kwargs["geofence_radius_km"] = update.geofence_radius_km
    if update.geofence_channels is not None:
        cleaned_channels: list[str] = []
        for entry in update.geofence_channels:
            name = (entry or "").strip()
            if name and name.casefold() not in {c.casefold() for c in cleaned_channels}:
                cleaned_channels.append(name)
        kwargs["geofence_channels"] = cleaned_channels
    if update.geofence_reply_window_minutes is not None:
        kwargs["geofence_reply_window_minutes"] = update.geofence_reply_window_minutes
    if update.message_age_limit_minutes is not None:
        kwargs["message_age_limit_minutes"] = update.message_age_limit_minutes
    if update.malformed_filter is not None:
        kwargs["malformed_filter"] = update.malformed_filter
    if update.one_byte_filter is not None:
        kwargs["one_byte_filter"] = update.one_byte_filter
    if update.repeated_hop_filter is not None:
        kwargs["repeated_hop_filter"] = update.repeated_hop_filter
    if update.map_import_enabled is not None:
        kwargs["map_import_enabled"] = update.map_import_enabled
    if update.map_import_radius_km is not None:
        kwargs["map_import_radius_km"] = update.map_import_radius_km
    geofence_changes = {
        k: v for k, v in kwargs.items() if k.startswith(("geofence_", "map_import_"))
    }
    if geofence_changes:
        logger.info("Updating geofence settings: %s", geofence_changes)

    # Flood scope
    flood_scope_changed = False
    if update.flood_scope is not None:
        kwargs["flood_scope"] = normalize_region_scope(update.flood_scope)
        flood_scope_changed = True

    if kwargs:
        result = await AppSettingsRepository.update(**kwargs)

        # Apply flood scope to radio immediately if changed
        if flood_scope_changed:
            from app.services.flood_scope import set_radio_flood_scope
            from app.services.radio_runtime import radio_runtime as radio_manager

            if radio_manager.is_connected:
                try:
                    scope = result.flood_scope
                    async with radio_manager.radio_operation("set_flood_scope") as mc:
                        await set_radio_flood_scope(
                            mc, scope, fw_ver=radio_manager.firmware_ver_code
                        )
                        logger.info("Applied flood_scope=%r to radio", scope or "(disabled)")
                except Exception as e:
                    logger.warning("Failed to apply flood_scope to radio: %s", e)

        # Retroactively tag stored messages when the region list changed. Runs in
        # the background since it walks every channel message with a retained raw
        # packet; clients refetch conversations to see updated badges.
        if known_regions_changed:
            from app.services.messages import backfill_message_regions

            logger.info("known_regions changed; scheduling region backfill")
            asyncio.create_task(backfill_message_regions(result.known_regions))

        # Re-import map locations straight away when the import was switched on
        # or its area moved, instead of waiting for the daily run.
        import_area_keys = {
            "map_import_enabled",
            "map_import_radius_km",
            "geofence_lat",
            "geofence_lon",
        }
        if (
            result.map_import_enabled
            and result.geofence_lat is not None
            and result.geofence_lon is not None
            and import_area_keys & kwargs.keys()
        ):
            asyncio.create_task(_background_map_import())

        return result

    return await AppSettingsRepository.get()


async def _background_map_import() -> None:
    from app.services.map_import import run_map_import

    try:
        await run_map_import()
    except Exception as exc:
        logger.warning("Map import failed: %s", exc)


@router.get("/map-import/locations", response_model=list[MapRepeaterLocation])
async def get_map_import_locations() -> list[MapRepeaterLocation]:
    """Imported map repeater locations, for placing hops on the route map.

    Empty while the import is switched off, matching the geofence, which also
    ignores the table then.
    """
    settings = await AppSettingsRepository.get()
    if not settings.map_import_enabled:
        return []
    return await MapRepeaterLocationRepository.get_all()


@router.post("/map-import", response_model=AppSettings)
async def run_map_import_now() -> AppSettings:
    """Fetch repeater locations from the MeshCore map now (for the geofence filter)."""
    from app.services.map_import import run_map_import

    try:
        await run_map_import()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Map import failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Map import failed: {exc}") from exc
    return await AppSettingsRepository.get()


@router.post("/favorites/toggle", response_model=FavoriteToggleResponse)
async def toggle_favorite(request: FavoriteRequest) -> FavoriteToggleResponse:
    """Toggle a conversation's favorite status."""
    if request.type == "contact":
        contact = await ContactRepository.get_by_key(request.id)
        if not contact:
            raise HTTPException(status_code=404, detail="Contact not found")
        new_value = not contact.favorite
        await ContactRepository.set_favorite(request.id, new_value)
        logger.info("%s contact favorite: %s", "Added" if new_value else "Removed", request.id[:12])
        # When newly favorited, load to radio immediately for DM ACK support
        if new_value:
            from app.radio_sync import ensure_contact_on_radio

            asyncio.create_task(ensure_contact_on_radio(request.id, force=True))
    else:
        channel = await ChannelRepository.get_by_key(request.id)
        if not channel:
            raise HTTPException(status_code=404, detail="Channel not found")
        new_value = not channel.favorite
        await ChannelRepository.set_favorite(request.id, new_value)
        logger.info("%s channel favorite: %s", "Added" if new_value else "Removed", request.id[:12])

    return FavoriteToggleResponse(type=request.type, id=request.id, favorite=new_value)


@router.post("/muted-channels/toggle", response_model=MuteChannelToggleResponse)
async def toggle_muted_channel(request: MuteChannelRequest) -> MuteChannelToggleResponse:
    """Toggle a channel's muted status."""
    channel = await ChannelRepository.get_by_key(request.key)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    new_value = not channel.muted
    await ChannelRepository.set_muted(request.key, new_value)
    logger.info("%s channel mute: %s", "Muted" if new_value else "Unmuted", request.key[:12])

    refreshed = await ChannelRepository.get_by_key(request.key)
    if refreshed:
        from app.websocket import broadcast_event

        broadcast_event("channel", refreshed.model_dump())

    return MuteChannelToggleResponse(key=request.key, muted=new_value)


@router.post("/blocked-keys/toggle", response_model=AppSettings)
async def toggle_blocked_key(request: BlockKeyRequest) -> AppSettings:
    """Toggle a public key's blocked status."""
    logger.info("Toggling blocked key: %s", request.key[:12])
    return await AppSettingsRepository.toggle_blocked_key(request.key)


@router.post("/blocked-names/toggle", response_model=AppSettings)
async def toggle_blocked_name(request: BlockNameRequest) -> AppSettings:
    """Toggle a display name's blocked status."""
    logger.info("Toggling blocked name: %s", request.name)
    return await AppSettingsRepository.toggle_blocked_name(request.name)


async def _resolve_names(keys: list[str]) -> dict[str, str]:
    """Display names for tracked keys, falling back to the 12-char key prefix."""
    names: dict[str, str] = {}
    for k in keys:
        contact = await ContactRepository.get_by_key(k)
        names[k] = contact.name if contact and contact.name else k[:12]
    return names


@router.post("/tracked-telemetry/toggle", response_model=TrackedTelemetryResponse)
async def toggle_tracked_telemetry(request: TrackedTelemetryRequest) -> TrackedTelemetryResponse:
    """Toggle periodic telemetry collection for a repeater.

    Max 8 repeaters may be tracked. Returns 409 if the limit is reached and
    the requested repeater is not already tracked.
    """
    key = request.public_key.lower()
    settings = await AppSettingsRepository.get()
    current = settings.tracked_telemetry_repeaters

    if key in current:
        # Remove
        new_list = [k for k in current if k != key]
        logger.info("Removing repeater %s from tracked telemetry", key[:12])
        await AppSettingsRepository.update(tracked_telemetry_repeaters=new_list)
        return TrackedTelemetryResponse(
            tracked_telemetry_repeaters=new_list,
            names=await _resolve_names(new_list),
            schedule=_build_schedule(
                len(new_list),
                settings.telemetry_interval_hours,
                settings.telemetry_routed_hourly,
            ),
        )

    # Validate it's a repeater
    contact = await ContactRepository.get_by_key(key)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    if contact.type != CONTACT_TYPE_REPEATER:
        raise HTTPException(status_code=400, detail="Contact is not a repeater")

    if len(current) >= MAX_TRACKED_TELEMETRY_REPEATERS:
        names = await _resolve_names(current)
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"Limit of {MAX_TRACKED_TELEMETRY_REPEATERS} tracked repeaters reached",
                "tracked_telemetry_repeaters": current,
                "names": names,
            },
        )

    new_list = current + [key]
    logger.info("Adding repeater %s to tracked telemetry", key[:12])
    await AppSettingsRepository.update(tracked_telemetry_repeaters=new_list)
    return TrackedTelemetryResponse(
        tracked_telemetry_repeaters=new_list,
        names=await _resolve_names(new_list),
        schedule=_build_schedule(
            len(new_list),
            settings.telemetry_interval_hours,
            settings.telemetry_routed_hourly,
        ),
    )


@router.get("/tracked-telemetry/schedule", response_model=TelemetrySchedule)
async def get_telemetry_schedule() -> TelemetrySchedule:
    """Return the current telemetry scheduling derivation.

    The UI uses this to render the interval dropdown (legal options),
    surface saved-vs-effective when they differ, and show the next-run-at
    timestamp so users know when the next cycle will fire.

    """
    app_settings = await AppSettingsRepository.get()
    return _build_schedule(
        len(app_settings.tracked_telemetry_repeaters),
        app_settings.telemetry_interval_hours,
        app_settings.telemetry_routed_hourly,
    )


@router.get("/tracked-telemetry/latest", response_model=dict[str, TelemetryHistoryEntry])
async def get_tracked_telemetry_latest() -> dict[str, TelemetryHistoryEntry]:
    """Return the newest stored telemetry snapshot for each tracked repeater.

    Keyed by public key. Repeaters with no recorded snapshot are omitted.
    """
    app_settings = await AppSettingsRepository.get()
    latest: dict[str, TelemetryHistoryEntry] = {}
    for key in app_settings.tracked_telemetry_repeaters:
        row = await RepeaterTelemetryRepository.get_latest(key)
        if row is not None:
            latest[key] = TelemetryHistoryEntry(**row)
    return latest


# ---------------------------------------------------------------------------
# Tracked contact telemetry (non-repeater LPP telemetry collection)
# ---------------------------------------------------------------------------


class TrackedTelemetryContactsResponse(BaseModel):
    tracked_telemetry_contacts: list[str] = Field(
        description="Current list of tracked contact public keys"
    )
    names: dict[str, str] = Field(
        description="Map of public key to display name for tracked contacts"
    )
    schedule: TelemetrySchedule = Field(description="Current scheduling state")


@router.post("/tracked-telemetry-contacts/toggle", response_model=TrackedTelemetryContactsResponse)
async def toggle_tracked_telemetry_contact(
    request: TrackedTelemetryRequest,
) -> TrackedTelemetryContactsResponse:
    """Toggle periodic LPP telemetry collection for any contact.

    Max 8 contacts may be tracked. The daily check ceiling is shared with
    tracked repeaters.
    """
    key = request.public_key.lower()
    settings = await AppSettingsRepository.get()
    current = settings.tracked_telemetry_contacts

    if key in current:
        # Remove
        new_list = [k for k in current if k != key]
        logger.info("Removing contact %s from tracked telemetry", key[:12])
        await AppSettingsRepository.update(tracked_telemetry_contacts=new_list)
        return TrackedTelemetryContactsResponse(
            tracked_telemetry_contacts=new_list,
            names=await _resolve_names(new_list),
            schedule=_build_schedule(
                len(new_list),
                settings.telemetry_interval_hours,
                settings.telemetry_routed_hourly,
            ),
        )

    # Validate contact exists and is not a repeater (repeaters use tracked_telemetry_repeaters)
    contact = await ContactRepository.get_by_key(key)
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    if contact.type == CONTACT_TYPE_REPEATER:
        raise HTTPException(
            status_code=400,
            detail="Repeaters use the dedicated repeater telemetry tracking list",
        )

    if len(current) >= MAX_TRACKED_TELEMETRY_CONTACTS:
        names = await _resolve_names(current)
        raise HTTPException(
            status_code=409,
            detail={
                "message": f"Limit of {MAX_TRACKED_TELEMETRY_CONTACTS} tracked contacts reached",
                "tracked_telemetry_contacts": current,
                "names": names,
            },
        )

    new_list = current + [key]
    logger.info("Adding contact %s to tracked telemetry", key[:12])
    await AppSettingsRepository.update(tracked_telemetry_contacts=new_list)
    return TrackedTelemetryContactsResponse(
        tracked_telemetry_contacts=new_list,
        names=await _resolve_names(new_list),
        schedule=_build_schedule(
            len(new_list),
            settings.telemetry_interval_hours,
            settings.telemetry_routed_hourly,
        ),
    )


@router.get("/tracked-telemetry-contacts/schedule", response_model=TelemetrySchedule)
async def get_contact_telemetry_schedule() -> TelemetrySchedule:
    """Return the current telemetry scheduling derivation for contacts."""
    app_settings = await AppSettingsRepository.get()
    return _build_schedule(
        len(app_settings.tracked_telemetry_contacts),
        app_settings.telemetry_interval_hours,
        app_settings.telemetry_routed_hourly,
    )
