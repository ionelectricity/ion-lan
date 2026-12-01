// Not run: compiled by `npm run check-types` against the built typings in dist/, to check
// that they work as the README shows, and refuse what they should (the @ts-expect-error lines).

import {
  FileTokenStore,
  GroupModeError,
  IonCloud,
  IonCloudError,
  OAuthSession,
  RateLimitError,
  SCOPE_CONTROL,
  SCOPE_READ,
  StaticToken,
  decodeRelayEvents,
  version,
} from '@ionelectricity/cloud';
import type { MeterReading, RelayEvent, RelayGroups, RelayReading, TimetableStatus, Tokens } from '@ionelectricity/cloud';

export async function usage(): Promise<void> {
  const session = new OAuthSession('client-id', {
    scopes: ['openid', SCOPE_READ, SCOPE_CONTROL],
    store: new FileTokenStore('~/.config/ion/tokens.json'),
    redirectPort: 8765,
    openBrowser: true,
  });
  if (!(await session.signedIn())) {
    const tokens: Tokens = await session.signIn({ timeoutSeconds: 120 });
    const expires: number | null = tokens.expiresAt;
    void expires;
  }
  const cloud = new IonCloud(session, { timeoutSeconds: 20 });
  const start = new Date('2026-11-01T00:00:00Z');
  for await (const reading of cloud.telemetry('smart-relay', 'HB4-59D9D8', start, new Date(), { order: 'desc', limit: 500 })) {
    const relay: RelayReading = reading;
    const watts: number | null = relay.channels[0]?.activePower ?? null;
    void watts;
  }
  for await (const reading of cloud.telemetry('hanblue', 'A0B1C2D3E4F5', '2026-11-01T00:00:00Z', '2026-11-02T00:00:00Z')) {
    const meter: MeterReading = reading;
    void meter.energyImported;
  }
  const latest: RelayReading | null = await cloud.latestTelemetry('smart-relay', 'HB4-59D9D8');
  void latest;
  for await (const event of cloud.events('smart-relay', 'HB4-59D9D8', start, new Date())) {
    const e: RelayEvent = event;
    if (e.type === 'power_quality_event') void e.voltage;
    if (e.type === 'relay_changed') void e.changes;
  }
  const groups: RelayGroups | null = await cloud.setGroup('HB4-59D9D8', 2, true, { wait: true });
  await cloud.setGroupMode('HB4-59D9D8', 2, 'schedule');
  // @ts-expect-error: a reported-only mode is not a command
  await cloud.setGroupMode('HB4-59D9D8', 2, 'timetable');
  // @ts-expect-error: the shadow is main or relays
  await cloud.state('smart-relay', 'HB4-59D9D8', 'ota');
  const status: TimetableStatus = await cloud.timetable('HB4-59D9D8');
  await cloud.uploadTimetable('HB4-59D9D8', 'week.ndjson', '{"UTC":[2026,11,30,8,0,0,0],"groupOn":[1,0,0,0]}\n');
  const desired: Record<string, unknown> = await cloud.updateState('hanblue', 'A0B1C2D3E4F5', 'main', {
    device_config: { publication_frequency_sec: 30 },
  });
  void [groups, status, desired, decodeRelayEvents({}), version];
  try {
    await new IonCloud(new StaticToken('token')).relayGroups('HB4-59D9D8');
    await new IonCloud(() => 'token').relayGroups('HB4-59D9D8');
    await new IonCloud(async () => 'token').relayGroups('HB4-59D9D8');
  } catch (error) {
    if (error instanceof RateLimitError) void error.retryAfter;
    if (error instanceof GroupModeError) void error.mode;
    if (error instanceof IonCloudError) void [error.status, error.detail];
  }
  await session.revoke();
}
