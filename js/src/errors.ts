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

/** The device has no data for this request yet. */
export class NoDataError extends IonLanError {}

/** The device reported an error, sent an answer this library can't read, or
 * isn't the kind of device the client is for. */
export class DeviceError extends IonLanError {
  /** @internal The error code and message in the device's answer, when it sent them. */
  reported: { code: string | null; message: string | null } = { code: null, message: null };
}

/** A channel number that doesn't exist, or that the relay's variant doesn't allow. */
export class ChannelError extends IonLanError {}

function names(channels: readonly number[]): string {
  const plural = channels.length > 1 ? 's' : '';
  return `Channel${plural} ${channels.join(', ')}`;
}

/** The relay would ignore a switch command because the channels follow their
 * timetable. Put them in manual mode first with setMode('manual', ...). */
export class TimetableModeError extends IonLanError {
  /** The channels that follow their timetable. */
  readonly channels: readonly number[];

  constructor(channels: readonly number[]) {
    const verb = channels.length > 1 ? 'follow' : 'follows';
    super(
      `${names(channels)} ${verb} the timetable, so the relay would ignore this command. ` +
        `Switch to manual mode first: setMode('manual', ...).`,
    );
    this.channels = Object.freeze([...channels]);
  }
}

/** The relay accepted a command but didn't report the change in time. A
 * channel tripped by its protection, for example, stays off. */
export class CommandTimeoutError extends IonLanError {
  /** The channels that didn't switch. */
  readonly channels: readonly number[];

  constructor(message: string, channels: readonly number[] = []) {
    super(message);
    this.channels = Object.freeze([...channels]);
  }
}

/** @internal "Channel 2" or "Channels 1, 3", for messages. */
export const channelNames = names;
