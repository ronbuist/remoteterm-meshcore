import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ChannelFiltersModal } from '../components/ChannelFiltersModal';
import type { Channel } from '../types';

const mockSetChannelFilters = vi.fn();
const mockGetSettings = vi.fn();

vi.mock('../api', () => ({
  api: {
    setChannelFilters: (...args: unknown[]) => mockSetChannelFilters(...args),
    getSettings: (...args: unknown[]) => mockGetSettings(...args),
  },
}));

vi.mock('../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

const channel: Channel = {
  key: '9CD8FCF22A47333B591D96A2B848B73F',
  name: '#test',
  is_hashtag: true,
  on_radio: false,
  last_read_at: null,
  favorite: false,
  muted: false,
  filter_geofence: false,
  filter_replay_hours: null,
  filter_age_minutes: null,
  filter_malformed: null,
  filter_one_byte: null,
  filter_repeated_hop: null,
};

describe('ChannelFiltersModal', () => {
  beforeEach(() => {
    mockSetChannelFilters.mockReset().mockResolvedValue(channel);
    mockGetSettings.mockReset().mockResolvedValue({
      replay_filter_hours: 24,
      message_age_limit_minutes: 60,
      malformed_filter: true,
      one_byte_filter: false,
      repeated_hop_filter: false,
      geofence_radius_km: 15,
      geofence_lat: 52.37,
      geofence_lon: 4.9,
    });
  });

  it('shows the global defaults and saves per-channel overrides', async () => {
    const onClose = vi.fn();
    render(<ChannelFiltersModal open onClose={onClose} channel={channel} />);

    expect(await screen.findByRole('radio', { name: 'Default (24 h)' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Default (hide)' })).toBeInTheDocument();
    expect(screen.getAllByRole('radio', { name: 'Default (show)' })).toHaveLength(2);

    fireEvent.click(screen.getByLabelText('Geofence this channel'));
    fireEvent.click(
      screen.getAllByRole('radio', { name: 'Off' })[0] // replay
    );
    const ageGroup = screen.getByRole('radiogroup', { name: 'Message age limit' });
    fireEvent.click(ageGroup.querySelectorAll('[role="radio"]')[2]); // custom
    fireEvent.change(screen.getByLabelText('Age limit in minutes'), { target: { value: '120' } });
    const malformedGroup = screen.getByRole('radiogroup', { name: 'Malformed messages' });
    fireEvent.click(malformedGroup.querySelectorAll('[role="radio"]')[2]); // show
    const oneByteGroup = screen.getByRole('radiogroup', { name: 'Messages with 1-byte paths' });
    fireEvent.click(oneByteGroup.querySelectorAll('[role="radio"]')[1]); // hide
    const repeatedGroup = screen.getByRole('radiogroup', { name: 'Messages with a repeated hop' });
    fireEvent.click(repeatedGroup.querySelectorAll('[role="radio"]')[1]); // hide
    fireEvent.click(screen.getByRole('button', { name: 'Save filters for #test' }));

    await waitFor(() => {
      expect(mockSetChannelFilters).toHaveBeenCalledWith(channel.key, {
        geofence: true,
        replay_hours: 0,
        age_minutes: 120,
        malformed: false,
        one_byte: true,
        repeated_hop: true,
      });
    });
    expect(onClose).toHaveBeenCalled();
  });

  it('rejects an empty custom value', async () => {
    render(<ChannelFiltersModal open onClose={vi.fn()} channel={channel} />);
    await screen.findByRole('radio', { name: 'Default (24 h)' });
    const replayGroup = screen.getByRole('radiogroup', { name: 'Replay filter' });
    fireEvent.click(replayGroup.querySelectorAll('[role="radio"]')[2]);
    fireEvent.click(screen.getByRole('button', { name: 'Save filters for #test' }));

    expect(
      await screen.findByText('Replay window (hours) must be a whole number between 1 and 168')
    ).toBeInTheDocument();
    expect(mockSetChannelFilters).not.toHaveBeenCalled();
  });
});
