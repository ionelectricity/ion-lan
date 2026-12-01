/** Errors thrown by @ionelectricity/lan. Every one is an IonLanError. */

/** Base class of every error this library throws. */
export class IonLanError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = new.target.name;
  }
}

/** The device can't be reached or the connection broke. Often temporary:
 * the device is off, on another network or restarting. */
export class DeviceConnectionError extends IonLanError {}

/** The HTTPS connection could not be set up, for example because the device's
 * certificate is not trusted. Retrying won't help: a setting has to change. */
export class TLSError extends IonLanError {}

/** The device refused the passcode or the client certificate. */
export class AuthenticationError extends IonLanError {}

/** The device was still busy after a few retries. */
export class DeviceBusyError extends IonLanError {}

/** The relay is still starting: it hasn't read its relays since it powered up.
 * It was asked again a few times; try again in a few seconds. */
export class DeviceNotReadyError extends DeviceBusyError {}

/** The device has no data for this request yet. */
export class NoDataError extends IonLanError {}

/** The device reported an error, sent an answer this library can't read, or
 * isn't the kind of device the client is for. */
export class DeviceError extends IonLanError {
  /** @internal The error code and message in the device's answer, when it sent them. */
  reported: { code: string | null; message: string | null } = { code: null, message: null };
  /** @internal The answer's HTTP status, when the device answered. */
  status: number | null = null;
}

/** The relay's firmware doesn't offer this over the local network yet. */
export class NotSupportedError extends IonLanError {}

/** A channel number that doesn't exist: channels are numbered 1 to 4. */
export class ChannelError extends IonLanError {}

/** A relay group that doesn't exist: groups are numbered 1 to 4, and a group
 * exists while at least one channel is in it. */
export class GroupError extends IonLanError {}

/** The groups' modes don't allow the command: a group that follows its schedule
 * or demand management ignores switch commands, for example, and the relay
 * refuses some mode changes. Nothing was sent, or the relay refused it. */
export class RelayModeError extends IonLanError {
  /** The groups concerned. */
  readonly groups: readonly number[];

  constructor(message: string, groups: readonly number[] = []) {
    super(message);
    this.groups = Object.freeze([...groups]);
  }
}

/** A group is locked: a protection tripped (fault), or someone switched it by
 * hand on the panel (local control). It takes no command until it is released
 * with setMode(RelayMode.MANUAL_OVERRIDE, group). */
export class RelayLockedError extends RelayModeError {}

/** The relay accepted a command but didn't report the change in time. */
export class CommandTimeoutError extends IonLanError {
  /** The groups that didn't get there. */
  readonly groups: readonly number[];

  constructor(message: string, groups: readonly number[] = []) {
    super(message);
    this.groups = Object.freeze([...groups]);
  }
}

/** @internal "Group 2" or "Groups 1, 3", for messages. */
export function groupNames(groups: readonly number[]): string {
  return `Group${groups.length > 1 ? 's' : ''} ${groups.join(', ')}`;
}
