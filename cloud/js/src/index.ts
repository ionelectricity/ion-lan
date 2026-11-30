/**
 * A client for the iON cloud API (API v4): telemetry, events and relay control
 * of iON devices (the iON Smart Relay and the HANblue Central) through the
 * user's iON account, with OAuth 2.1 sign-in.
 *
 * Results are typed and in SI units. The guide is at
 * https://github.com/ion-intelligent-electricity/ion-lan/tree/main/cloud.
 */

export {
  ApiError,
  AuthenticationError,
  CloudConnectionError,
  CommandTimeoutError,
  ConflictError,
  GroupError,
  GroupModeError,
  InvalidRequestError,
  IonCloudError,
  NotFoundError,
  OAuthError,
  PermissionDeniedError,
  RateLimitError,
  ServerError,
  SignInRequiredError,
} from './errors';
export type { ErrorOptions } from './errors';
export { ChannelMode, DeviceEventKind, DeviceType, GroupMode, PowerQualityKind } from './models';
export type {
  ChannelReading,
  CommandMode,
  DeviceEvent,
  GroupChange,
  GroupState,
  MeterReading,
  PhaseReading,
  PowerQualityEvent,
  Raw,
  RawEvent,
  RelayChanged,
  RelayEvent,
  RelayGroup,
  RelayGroups,
  RelayReading,
  TariffReading,
  TimetableStatus,
  TimetableUpload,
} from './models';
export { IonCloud } from './client';
export type { CloudOptions, CommandOptions, TokenProvider, TokenSource, UploadOptions } from './client';
export { COMMAND_TIMEOUT_SECONDS, DEFAULT_BASE_URL, DEFAULT_LIMIT, DEFAULT_TIMEOUT_SECONDS } from './api';
export type { RowsOptions, Telemetry, TimeArg } from './api';
export { decodeMeterReading, decodeRelayEvents, decodeRelayGroups, decodeRelayReading } from './decode';
export {
  DEFAULT_REDIRECT_PORT,
  DEFAULT_SCOPES,
  FileTokenStore,
  ISSUER,
  MemoryTokenStore,
  OAuthSession,
  REDIRECT_PATH,
  RESOURCE_SERVER,
  SCOPE_CONFIGURE,
  SCOPE_CONTROL,
  SCOPE_EMAIL,
  SCOPE_OPENID,
  SCOPE_READ,
  StaticToken,
  Tokens,
} from './auth';
export type { Endpoints, OAuthSessionOptions, TokenStore } from './auth';

export { VERSION as version } from './version';
