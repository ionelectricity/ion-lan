/**
 * Local-network clients for iON devices: the iON Smart Relay and the HANblue meter reader.
 *
 * They read measurements and events and switch relay groups over the device's
 * LAN API, and return typed results in SI units. The guide is at
 * https://github.com/ionelectricity/ion-lan.
 */

export {
  AuthenticationError,
  ChannelError,
  CommandTimeoutError,
  DeviceBusyError,
  DeviceConnectionError,
  DeviceError,
  DeviceNotReadyError,
  GroupError,
  IonLanError,
  NoDataError,
  NotSupportedError,
  RelayLockedError,
  RelayModeError,
  TLSError,
} from './errors';
export { DeviceEventKind, EventLog, PowerQualityKind, RelayMode } from './models';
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
  RelayGroup,
  RelayHarmonics,
  RelayInfo,
  RelayReading,
  TariffReading,
} from './models';
export { COMMAND_TIMEOUT_SECONDS, MIN_INTERVAL_SECONDS, SmartRelay } from './relay';
export type { CommandOptions, EventsOptions, Groups, MonitorOptions, RelayMonitorEvents } from './relay';
export { discover } from './discovery';
export type { DiscoverOptions } from './discovery';
export { HANBLUE_DEFAULT_INTERVAL_SECONDS, HANBLUE_MIN_INTERVAL_SECONDS, HANblue } from './hanblue';
export type { HANblueMonitorEvents, HANblueOptions } from './hanblue';
export type { Monitor } from './monitor';
export type { ClientOptions, Logger, WatchOptions } from './polling';
export type { CertSource, ConnectionOptions } from './transport';

export { VERSION as version } from './version';
