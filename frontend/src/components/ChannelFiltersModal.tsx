import { useEffect, useState } from 'react';

import { api } from '../api';
import type { AppSettings, Channel } from '../types';
import { Button } from './ui/button';
import { Checkbox } from './ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from './ui/dialog';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { toast } from './ui/sonner';

type Mode = 'default' | 'off' | 'custom';

function modeOf(value: number | null | undefined): Mode {
  if (value == null) return 'default';
  return value === 0 ? 'off' : 'custom';
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
  label: string;
}) {
  return (
    <div
      className="inline-flex rounded-md border border-border"
      role="radiogroup"
      aria-label={label}
    >
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          role="radio"
          aria-checked={value === opt.value}
          className={`px-3 py-1 text-sm first:rounded-l-md last:rounded-r-md ${
            value === opt.value ? 'bg-primary/15 text-foreground font-medium' : 'hover:bg-accent'
          }`}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

interface ChannelFiltersModalProps {
  open: boolean;
  onClose: () => void;
  channel: Channel;
}

export function ChannelFiltersModal({ open, onClose, channel }: ChannelFiltersModalProps) {
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [geofence, setGeofence] = useState(false);
  const [replayMode, setReplayMode] = useState<Mode>('default');
  const [replayValue, setReplayValue] = useState('');
  const [ageMode, setAgeMode] = useState<Mode>('default');
  const [ageValue, setAgeValue] = useState('');
  const [malformed, setMalformed] = useState<'default' | 'on' | 'off'>('default');
  const [oneByte, setOneByte] = useState<'default' | 'on' | 'off'>('default');
  const [repeatedHop, setRepeatedHop] = useState<'default' | 'on' | 'off'>('default');
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setGeofence(channel.filter_geofence ?? false);
    setReplayMode(modeOf(channel.filter_replay_hours));
    setReplayValue(channel.filter_replay_hours ? String(channel.filter_replay_hours) : '');
    setAgeMode(modeOf(channel.filter_age_minutes));
    setAgeValue(channel.filter_age_minutes ? String(channel.filter_age_minutes) : '');
    setMalformed(
      channel.filter_malformed == null ? 'default' : channel.filter_malformed ? 'on' : 'off'
    );
    setOneByte(
      channel.filter_one_byte == null ? 'default' : channel.filter_one_byte ? 'on' : 'off'
    );
    setRepeatedHop(
      channel.filter_repeated_hop == null ? 'default' : channel.filter_repeated_hop ? 'on' : 'off'
    );
    api.getSettings().then(setSettings).catch(console.error);
  }, [open, channel]);

  const globalReplay = settings?.replay_filter_hours ?? 0;
  const globalAge = settings?.message_age_limit_minutes ?? 0;
  const globalMalformed = settings?.malformed_filter ?? false;
  const globalOneByte = settings?.one_byte_filter ?? false;
  const globalRepeatedHop = settings?.repeated_hop_filter ?? false;
  const geofenceConfigured =
    !!settings &&
    settings.geofence_radius_km > 0 &&
    settings.geofence_lat != null &&
    settings.geofence_lon != null;

  const handleSave = async () => {
    const parse = (mode: Mode, raw: string, max: number, what: string): number | null | false => {
      if (mode === 'default') return null;
      if (mode === 'off') return 0;
      const n = Number(raw);
      if (!Number.isInteger(n) || n < 1 || n > max) {
        setError(`${what} must be a whole number between 1 and ${max}`);
        return false;
      }
      return n;
    };
    const replayHours = parse(replayMode, replayValue, 168, 'Replay window (hours)');
    if (replayHours === false) return;
    const ageMinutes = parse(ageMode, ageValue, 10080, 'Age limit (minutes)');
    if (ageMinutes === false) return;

    setSaving(true);
    try {
      await api.setChannelFilters(channel.key, {
        geofence,
        replay_hours: replayHours,
        age_minutes: ageMinutes,
        malformed: malformed === 'default' ? null : malformed === 'on',
        one_byte: oneByte === 'default' ? null : oneByte === 'on',
        repeated_hop: repeatedHop === 'default' ? null : repeatedHop === 'on',
      });
      toast.success(`Filters saved for ${channel.name}`);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save');
    } finally {
      setSaving(false);
    }
  };

  const modeOptions = (defaultLabel: string) => [
    { value: 'default' as Mode, label: defaultLabel },
    { value: 'off' as Mode, label: 'Off' },
    { value: 'custom' as Mode, label: 'Custom' },
  ];

  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogContent className="sm:max-w-[520px]">
        <DialogHeader>
          <DialogTitle>Spam Filters</DialogTitle>
          <DialogDescription>
            Filters for incoming messages on {channel.name}. &quot;Default&quot; follows the global
            setting in Radio settings.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5">
          <div className="flex items-start gap-3">
            <Checkbox
              id="channel-filter-geofence"
              checked={geofence}
              onCheckedChange={(checked) => setGeofence(checked === true)}
              className="mt-0.5"
            />
            <div className="space-y-1">
              <Label htmlFor="channel-filter-geofence">Geofence this channel</Label>
              <p className="text-xs text-muted-foreground">
                {geofenceConfigured
                  ? `Hide messages that enter the mesh within ${settings?.geofence_radius_km} km of the geofence centre.`
                  : 'The geofence has no centre or radius yet; set those in Radio settings.'}
              </p>
            </div>
          </div>

          <div className="space-y-1.5">
            <Label>Replay filter</Label>
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                label="Replay filter"
                value={replayMode}
                options={modeOptions(`Default (${globalReplay > 0 ? `${globalReplay} h` : 'off'})`)}
                onChange={setReplayMode}
              />
              {replayMode === 'custom' && (
                <>
                  <Input
                    type="number"
                    min="1"
                    max="168"
                    step="1"
                    value={replayValue}
                    onChange={(e) => setReplayValue(e.target.value)}
                    className="w-20"
                    aria-label="Replay window in hours"
                  />
                  <span className="text-sm text-muted-foreground">hours</span>
                </>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <Label>Message age limit</Label>
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                label="Message age limit"
                value={ageMode}
                options={modeOptions(`Default (${globalAge > 0 ? `${globalAge} min` : 'off'})`)}
                onChange={setAgeMode}
              />
              {ageMode === 'custom' && (
                <>
                  <Input
                    type="number"
                    min="1"
                    max="10080"
                    step="1"
                    value={ageValue}
                    onChange={(e) => setAgeValue(e.target.value)}
                    className="w-24"
                    aria-label="Age limit in minutes"
                  />
                  <span className="text-sm text-muted-foreground">minutes</span>
                </>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <Label>Malformed messages</Label>
            <Segmented
              label="Malformed messages"
              value={malformed}
              options={[
                { value: 'default', label: `Default (${globalMalformed ? 'hide' : 'show'})` },
                { value: 'on', label: 'Hide' },
                { value: 'off', label: 'Show' },
              ]}
              onChange={setMalformed}
            />
          </div>

          <div className="space-y-1.5">
            <Label>Messages with 1-byte paths</Label>
            <Segmented
              label="Messages with 1-byte paths"
              value={oneByte}
              options={[
                { value: 'default', label: `Default (${globalOneByte ? 'hide' : 'show'})` },
                { value: 'on', label: 'Hide' },
                { value: 'off', label: 'Show' },
              ]}
              onChange={setOneByte}
            />
          </div>

          <div className="space-y-1.5">
            <Label>Messages with a repeated hop</Label>
            <Segmented
              label="Messages with a repeated hop"
              value={repeatedHop}
              options={[
                { value: 'default', label: `Default (${globalRepeatedHop ? 'hide' : 'show'})` },
                { value: 'on', label: 'Hide' },
                { value: 'off', label: 'Show' },
              ]}
              onChange={setRepeatedHop}
            />
          </div>

          {error && <p className="text-sm text-destructive">{error}</p>}
        </div>

        <DialogFooter>
          <Button type="button" className="w-full" disabled={saving} onClick={handleSave}>
            {saving ? 'Saving…' : `Save filters for ${channel.name}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
