import { useEffect, useState } from 'react';

import { api } from '../api';
import type { FilterExplainHop, FilterExplainRoute, FilterExplanation } from '../types';
import { cn } from '../lib/utils';

interface FilterExplainPanelProps {
  messageId: number;
}

/** "Why was this kept?": the channel spam filters re-run on one stored message. */
export function FilterExplainPanel({ messageId }: FilterExplainPanelProps) {
  const [data, setData] = useState<FilterExplanation | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setData(null);
    setError(null);
    api
      .getFilterExplanation(messageId)
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [messageId]);

  if (error) {
    return <p className="text-sm text-destructive">Could not explain this message: {error}</p>;
  }
  if (!data) {
    return <p className="text-sm text-muted-foreground">Checking the filters…</p>;
  }

  const ex = data.exemptions;
  const sinceOwnPost =
    ex.minutes_since_own_post == null ? 'no own post yet' : `${ex.minutes_since_own_post} min ago`;

  return (
    <div className="space-y-3 rounded-md border border-border bg-muted/30 p-3 text-sm">
      <p className="font-medium" data-testid="filter-explain-summary">
        {data.summary}
      </p>
      <p className="text-xs text-muted-foreground">
        Recalculated with the current settings and repeater locations; the outcome can differ from
        when the message came in.
      </p>

      <table className="w-full text-xs">
        <tbody>
          {data.basic.map((check) => (
            <FilterRow
              key={check.reason}
              label={check.label}
              enabled={check.enabled}
              hit={check.hit}
              detail={check.detail}
            />
          ))}
          <FilterRow
            label="Replayed"
            enabled={data.replay.window_hours > 0}
            hit={data.replay.earlier_message_id != null}
            detail={
              data.replay.earlier_message_id != null
                ? `same text as #${data.replay.earlier_message_id}`
                : data.replay.window_hours > 0
                  ? `${data.replay.window_hours} h window`
                  : ''
            }
          />
          <tr>
            <td className="py-0.5 pr-2 text-muted-foreground">Mention</td>
            <td colSpan={3} className="py-0.5">
              {ex.mentioned ? `mentions @[${ex.radio_name}]: always kept` : 'no'}
            </td>
          </tr>
          <tr>
            <td className="py-0.5 pr-2 text-muted-foreground">Reply window</td>
            <td colSpan={3} className="py-0.5">
              {ex.reply_window_minutes > 0
                ? `${ex.reply_window_minutes} min; ${sinceOwnPost}${ex.within_reply_window ? ': always kept' : ''}`
                : 'off'}
            </td>
          </tr>
        </tbody>
      </table>

      <div className="space-y-1">
        <p className="text-xs text-muted-foreground">
          Geofence:{' '}
          {!data.geofence.active
            ? 'not configured'
            : `${data.geofence.radius_km} km around ${data.geofence.lat}, ${data.geofence.lon}; ${
                data.geofence.on_for_channel ? 'on' : 'off'
              } for ${data.channel_name}${data.geofence.map_import ? ', map import on' : ''}`}
        </p>
        {data.routes.length === 0 && (
          <p className="text-xs">
            No stored route: it came through the radio&apos;s message queue.
          </p>
        )}
        {data.routes.map((route, index) => (
          <RouteExplanation key={index} route={route} number={index + 1} />
        ))}
      </div>
    </div>
  );
}

function FilterRow({
  label,
  enabled,
  hit,
  detail,
}: {
  label: string;
  enabled: boolean;
  hit: boolean;
  detail: string;
}) {
  const hides = enabled && hit;
  return (
    <tr>
      <td className="py-0.5 pr-2 text-muted-foreground">{label}</td>
      <td className="py-0.5 pr-2">{enabled ? 'on' : 'off'}</td>
      <td className={cn('py-0.5 pr-2', hides && 'font-medium text-destructive')}>
        {hit ? (enabled ? 'hides' : 'would hide') : 'ok'}
      </td>
      <td className="py-0.5 text-muted-foreground">{detail}</td>
    </tr>
  );
}

function verdictText(route: FilterExplainRoute): string {
  if (route.verdict === 'drop' || route.verdict === 'keep') {
    return `${route.inside_votes} of ${route.votes} inside → ${route.verdict}`;
  }
  return route.note || 'no hop could be placed';
}

function RouteExplanation({ route, number }: { route: FilterExplainRoute; number: number }) {
  return (
    <div className="rounded border border-border/60 p-2">
      <p className="text-xs font-medium">
        Route {number} · {route.hop_count} hops · {route.hash_bytes}-byte ·{' '}
        {route.deciding ? 'decided' : 'echo'} ·{' '}
        <span className={cn(route.verdict === 'drop' && 'text-destructive')}>
          {verdictText(route)}
        </span>
      </p>
      <ul className="mt-1 space-y-0.5">
        {route.hops.map((hop) => (
          <HopLine key={hop.index} hop={hop} />
        ))}
      </ul>
    </div>
  );
}

function HopLine({ hop }: { hop: FilterExplainHop }) {
  return (
    <li className={cn('text-xs', hop.repeated === 'later' && 'opacity-60')}>
      <span className="inline-block w-6 text-right text-muted-foreground">{hop.index}</span>{' '}
      <code className="font-mono">{hop.hop.toUpperCase()}</code>{' '}
      {hop.candidates.length === 0 ? (
        <span className="text-muted-foreground">unknown</span>
      ) : (
        hop.candidates.map((c, i) => (
          <span key={i}>
            {i > 0 && ' | '}
            <span className={c.inside ? 'text-destructive' : 'text-muted-foreground'}>
              {c.inside ? 'in' : 'out'} {c.distance_km} km
            </span>{' '}
            {c.name}
          </span>
        ))
      )}
      {hop.repeated === 'first' && <span className="text-warning"> · repeated: inside only</span>}
      {hop.repeated === 'later' && <span className="text-warning"> · repeated: ignored</span>}
      {hop.vote && (
        <span className={cn('font-medium', hop.vote === 'in' && 'text-destructive')}>
          {' '}
          ← votes {hop.vote}
        </span>
      )}
    </li>
  );
}
