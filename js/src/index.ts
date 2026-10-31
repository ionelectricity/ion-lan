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
  RelayInfo,
  RelayReading,
  TariffReading,
} from './models';

export { VERSION as version } from './version';
