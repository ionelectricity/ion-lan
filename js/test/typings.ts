// Not run: compiled by `npm run check-types` against the built typings in dist/, to check
// that they work as the README shows, and refuse what they should (the @ts-expect-error lines).

import { HANblue, IonLanError, RelayMode, SmartRelay, TimetableModeError, version } from '@ionelectricity/lan';
import type {
  ChannelHarmonics,
  EventCursor,
  HANblueInfo,
  MeterReading,
  Monitor,
  RelayEvent,
  RelayHarmonics,
  RelayInfo,
  RelayMonitorEvents,
  RelayReading,
} from '@ionelectricity/lan';

export async function relayUsage(saved?: EventCursor): Promise<void> {
  const relay = new SmartRelay('192.168.1.50', {
    passcode: '01234567',
    caCert: 'ca.pem',
    clientCert: 'client.pem',
    clientKey: 'client.key',
    timeoutSeconds: 5,
    logger: console,
  });
  const info: RelayInfo = await relay.info();
  const serial: string = info.serialNumber;
  const reading: RelayReading = await relay.read();
  const harmonics: RelayHarmonics = await relay.readHarmonics();
  const spectrum: ChannelHarmonics | undefined = harmonics.channels[0];
  const fundamental: number | undefined = spectrum?.voltage[1];
  void [harmonics.stale, fundamental];
  const power: number = reading.channels[0].activePower;
  const neutral: number | null = reading.neutralCurrent;

  await relay.setMode(RelayMode.MANUAL, 2);
  await relay.setMode('manual', [1, 3]);
  await relay.turnOn(2);
  await relay.turnOff([1, 3], { timeoutSeconds: 5 });
  await relay.switch({ 1: true, 4: false });
  await relay.switch(new Map([[2, false]]));
  try {
    await relay.turnOn();
  } catch (error) {
    if (error instanceof TimetableModeError) {
      const channels: readonly number[] = error.channels;
      console.log(channels);
    } else if (error instanceof IonLanError) {
      console.log(error.message);
    }
  }

  for await (const latest of relay.watch({ intervalSeconds: 5 })) {
    const time: Date = latest.time;
    console.log(time);
    break;
  }
  let cursor: EventCursor | undefined = saved;
  for await (const event of relay.events({ start: cursor })) {
    cursor = event.cursor;
    if (event.type === 'relay_changed') {
      const on: boolean = event.changes[0].on;
      console.log(on);
    } else if (event.type === 'power_quality_event') {
      const volts: number = event.voltage;
      console.log(volts);
    } else {
      const kind: 'power_up' | 'clock_changed' | 'clock_synchronized' | 'other' = event.kind;
      console.log(kind);
    }
  }

  const monitor: Monitor<RelayMonitorEvents> = relay.monitor({ events: true, start: cursor });
  monitor.on('relayChanged', (event) => console.log(event.changes));
  monitor.on('reading', (latest) => console.log(latest.activePower));
  monitor.once('event', (event: RelayEvent) => console.log(event.time));
  monitor.on('error', (error) => console.log(error.message));
  // @ts-expect-error: there is no such event
  monitor.on('readings', () => undefined);
  // @ts-expect-error: a reading is not an event
  monitor.on('reading', (event: RelayEvent) => console.log(event));
  await monitor.stop();
  relay.close();

  // @ts-expect-error: the mode is 'manual' or 'timetable'
  await relay.setMode('automatic');
  // @ts-expect-error: a passcode is a string, so its leading zeros are kept
  new SmartRelay('10.0.0.2', { passcode: 1234567 });
  // @ts-expect-error: the wire protocol is private
  relay.call(['GET', '/api/deviceInfo', undefined]);
  console.log(serial, power, neutral, version.length);
}

export async function hanblueUsage(): Promise<void> {
  const hanblue = new HANblue('192.168.1.60', { port: 80, logger: null });
  const info: HANblueInfo = await hanblue.info();
  const interval: number | null = info.readInterval;
  const reading: MeterReading = await hanblue.read();
  const power: number | null = reading.activePower;
  // @ts-expect-error: a meter may not report it
  const sure: number = reading.activePower;
  for await (const latest of hanblue.watch({ intervalSeconds: 60 })) {
    console.log(latest.phases.map((phase) => phase.voltage));
    break;
  }
  const monitor = hanblue.monitor();
  monitor.on('reading', (latest) => console.log(latest.energyImported));
  // @ts-expect-error: a HANblue has no events
  monitor.on('event', () => undefined);
  await monitor.stop();
  hanblue.close();
  // @ts-expect-error: the HANblue asks for no passcode
  new HANblue('10.0.0.3', { passcode: '01234567' });
  console.log(interval, power, sure);
}
