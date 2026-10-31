/**
 * Local-network clients for iON devices: the iON Smart Relay and the HANblue meter reader.
 *
 * They read measurements and events and switch relays over the device's LAN API,
 * and return typed results in SI units. The guide is at
 * https://github.com/ionelectricity/ion-lan.
 */

export {
  AuthenticationError,
  ChannelError,
  CommandTimeoutError,
  DeviceBusyError,
  DeviceConnectionError,
  DeviceError,
  IonLanError,
  NoDataError,
  TimetableModeError,
  TLSError,
} from './errors';
export {
  DeviceEventKind,
  EventLog,
  PowerQualityKind,
  RelayMode,
  RelayVariant,
} from './models';
export type {
  ChannelHarmonics,
  ChannelReading,
  DeviceEvent,
  EventCursor,
  HANblueInfo,
  MeterReading,
  PhaseReading,
  PowerQualityEvent,
  RelayChange,
  RelayChanged,
  RelayEvent,
  RelayHarmonics,
  RelayInfo,
  RelayReading,
  TariffReading,
} from './models';
export { COMMAND_TIMEOUT_SECONDS, MIN_INTERVAL_SECONDS, SmartRelay } from './relay';
export type { Channels, CommandOptions, EventsOptions, MonitorOptions, RelayMonitorEvents } from './relay';
export { HANBLUE_DEFAULT_INTERVAL_SECONDS, HANBLUE_MIN_INTERVAL_SECONDS, HANblue } from './hanblue';
export type { HANblueMonitorEvents, HANblueOptions } from './hanblue';
export type { Monitor } from './monitor';
export type { ClientOptions, Logger, WatchOptions } from './polling';
export type { CertSource, ConnectionOptions } from './transport';

export { VERSION as version } from './version';
