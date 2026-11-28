"""Import repeater locations from the public MeshCore map (map.meshcore.io).

Many repeaters in a packet's path were never heard advertising by our radio
(their adverts don't reach us, or they don't flood far), so the geofence filter
cannot place them. The MeshCore map knows most of them. Once a day, when
``map_import_enabled`` is on, we fetch the map's node list and keep the
repeaters and room servers within ``map_import_radius_km`` of the geofence
centre in ``map_repeater_locations``.

Only nodes on our own radio frequency are kept when the frequency is known:
a repeater on another band can never appear in a path we hear, and leaving it
out reduces short-hash collisions. Locations from adverts our radio heard
itself always win over imported ones (see ``services/geofence.py``).
"""

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import httpx

from app.repository import AppSettingsRepository, MapRepeaterLocationRepository
from app.services.geofence import distance_km

logger = logging.getLogger(__name__)

MAP_NODES_URL = "https://map.meshcore.io/api/v1/nodes"
IMPORT_INTERVAL_SECONDS = 24 * 3600
STARTUP_DELAY_SECONDS = 60
CHECK_INTERVAL_SECONDS = 3600
FREQ_TOLERANCE_MHZ = 0.05
IMPORTED_TYPES = {2, 3}  # repeater, room server (both can forward floods)

_import_task: asyncio.Task | None = None
_import_lock = asyncio.Lock()


def _radio_freq_mhz() -> float | None:
    from app.services.radio_runtime import radio_runtime

    mc = radio_runtime.meshcore
    info = mc.self_info if mc and mc.self_info else {}
    try:
        freq = float(info.get("radio_freq") or 0)
    except (TypeError, ValueError):
        return None
    return freq if freq > 0 else None


def _parse_time(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def select_nodes(
    nodes: list[dict[str, Any]],
    center_lat: float,
    center_lon: float,
    radius_km: float,
    radio_freq: float | None,
) -> list[tuple[str, str | None, int, float, float, int | None]]:
    """Pick the forwarding nodes near the centre (and on our frequency) from the map list."""
    rows: dict[str, tuple[str, str | None, int, float, float, int | None]] = {}
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") not in IMPORTED_TYPES:
            continue
        key = node.get("public_key")
        lat, lon = node.get("adv_lat"), node.get("adv_lon")
        if not isinstance(key, str) or len(key) != 64:
            continue
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            continue
        if lat == 0 and lon == 0:
            continue
        if distance_km(center_lat, center_lon, lat, lon) > radius_km:
            continue
        if radio_freq is not None:
            freq = (node.get("params") or {}).get("freq")
            if (
                isinstance(freq, int | float)
                and freq > 0
                and abs(freq - radio_freq) > FREQ_TOLERANCE_MHZ
            ):
                continue
        updated = _parse_time(node.get("updated_date")) or _parse_time(node.get("last_advert"))
        key = key.lower()
        previous = rows.get(key)
        if previous is None or (updated or 0) > (previous[5] or 0):
            rows[key] = (
                key,
                node.get("adv_name"),
                int(node["type"]),
                float(lat),
                float(lon),
                updated,
            )
    return list(rows.values())


async def fetch_map_nodes() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
        response = await client.get(MAP_NODES_URL)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, list):
        raise ValueError("map API did not return a list of nodes")
    return data


async def run_map_import() -> int:
    """Fetch the map and replace the stored locations. Returns the number stored."""
    async with _import_lock:
        settings = await AppSettingsRepository.get()
        if settings.geofence_lat is None or settings.geofence_lon is None:
            raise ValueError("Set the geofence centre first; the import is limited to its area")
        nodes = await fetch_map_nodes()
        radio_freq = _radio_freq_mhz()
        rows = select_nodes(
            nodes,
            settings.geofence_lat,
            settings.geofence_lon,
            settings.map_import_radius_km,
            radio_freq,
        )
        await MapRepeaterLocationRepository.replace_all(rows)
        await AppSettingsRepository.update(
            map_import_last_at=int(time.time()), map_import_count=len(rows)
        )
        logger.info(
            "Map import: stored %d repeater locations from %d map nodes "
            "(within %.0f km, frequency %s)",
            len(rows),
            len(nodes),
            settings.map_import_radius_km,
            f"{radio_freq:.3f} MHz" if radio_freq else "unknown, not filtered",
        )
        return len(rows)


async def _import_loop() -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            settings = await AppSettingsRepository.get()
            due = (
                settings.map_import_last_at is None
                or time.time() - settings.map_import_last_at >= IMPORT_INTERVAL_SECONDS
            )
            if settings.map_import_enabled and due:
                await run_map_import()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Map import failed: %s", exc)
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


def start_map_import_loop() -> None:
    global _import_task
    if _import_task is None or _import_task.done():
        _import_task = asyncio.create_task(_import_loop())


async def stop_map_import_loop() -> None:
    global _import_task
    if _import_task and not _import_task.done():
        _import_task.cancel()
        try:
            await _import_task
        except asyncio.CancelledError:
            pass
    _import_task = None
