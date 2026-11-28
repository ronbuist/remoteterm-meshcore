import { useEffect, useState } from 'react';
import { api } from '../api';
import type { MapRepeaterLocation } from '../types';

const CACHE_MS = 10 * 60 * 1000;
let cache: { at: number; data: MapRepeaterLocation[] } | null = null;
let inflight: Promise<MapRepeaterLocation[]> | null = null;

function load(): Promise<MapRepeaterLocation[]> {
  if (cache && Date.now() - cache.at < CACHE_MS) return Promise.resolve(cache.data);
  inflight ??= api
    .getMapRepeaterLocations()
    .then((data) => {
      cache = { at: Date.now(), data };
      return data;
    })
    .catch(() => cache?.data ?? [])
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

/**
 * Repeater locations imported from the MeshCore map (empty when the import is
 * off). Fetched when `enabled` turns true and cached for ten minutes.
 */
export function useImportedRepeaterLocations(enabled: boolean): MapRepeaterLocation[] {
  const [locations, setLocations] = useState<MapRepeaterLocation[]>(cache?.data ?? []);
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    void load().then((data) => {
      if (!cancelled) setLocations(data);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled]);
  return locations;
}

export function clearImportedRepeaterLocationsCache(): void {
  cache = null;
}
