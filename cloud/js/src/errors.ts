/**
 * Errors thrown by @ionelectricity/cloud. Every one is an IonCloudError.
 *
 * Every error has `status`, the HTTP status of the answer that caused it (null
 * when there was no answer), and `detail`, the API's or the sign-in service's
 * own explanation (null when it gave none). API v4 explains errors in
 * FastAPI's form, {"detail": ...}: usually a string, and for invalid
 * parameters (422) a list of problems.
 */

/** What every error of this library carries. */
export interface ErrorOptions {
  status?: number | null;
  detail?: unknown;
  cause?: unknown;
}

/** Base class of every error this library throws. */
export class IonCloudError extends Error {
  /** The HTTP status of the answer that caused the error, or null. */
  readonly status: number | null;
  /** The API's or the sign-in service's explanation, or null. */
  readonly detail: unknown;

  constructor(message: string, options: ErrorOptions = {}) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause });
    this.name = new.target.name;
    this.status = options.status ?? null;
    this.detail = options.detail ?? null;
  }
}

/** API v4 or the sign-in service can't be reached, or the connection broke or
 * timed out. Often temporary. */
export class CloudConnectionError extends IonCloudError {}

/** API v4 answered with an error this library has no class for, or with
 * something it can't read. The subclasses are the errors it can explain. */
export class ApiError extends IonCloudError {}

/** 401: API v4 refused the access token (missing, expired, revoked or not from
 * the iON user pool). A token provider that can renew its token gets one chance
 * to do so before this is thrown. */
export class AuthenticationError extends ApiError {}

/** 403: the device is not in a site of the signed-in user. */
export class PermissionDeniedError extends ApiError {}

/** 404: the device is unknown or in no site, the device has no such shadow, or
 * there is no such route. */
export class NotFoundError extends ApiError {}

/** 409: the relay is still downloading a timetable sent earlier. */
export class ConflictError extends ApiError {}

/** 429: too many requests. API v4 allows a user 100 requests a minute. */
export class RateLimitError extends ApiError {
  /** Seconds to wait before trying again, when the answer said (a Retry-After
   * header); otherwise null. */
  readonly retryAfter: number | null;

  constructor(message: string, options: ErrorOptions & { retryAfter?: number | null } = {}) {
    super(message, { status: 429, ...options });
    this.retryAfter = options.retryAfter ?? null;
  }
}

/** 400 or 422: API v4 refused the request, such as a timetable file it can't
 * accept or a parameter out of range. `detail` says why. */
export class InvalidRequestError extends ApiError {}

/** 5xx: API v4 failed. 502 means AWS IoT failed (a shadow or a timetable
 * stream); 500 is any other fault. Often temporary. */
export class ServerError extends ApiError {}

/** Signing in, renewing the access token or revoking failed. */
export class OAuthError extends IonCloudError {
  /** The OAuth error code, such as "invalid_grant" or "access_denied", or null
   * when the failure had none. */
  readonly error: string | null;

  constructor(message: string, options: ErrorOptions & { error?: string | null } = {}) {
    super(message, options);
    this.error = options.error ?? null;
  }
}

/** There is no usable sign-in: nobody has signed in yet, or the refresh token
 * was refused, expired or revoked. Call signIn(). */
export class SignInRequiredError extends OAuthError {}

/** The relay didn't report the commanded state in time. It may be offline, or
 * it refused the command: a group that a protection tripped, for example, stays
 * locked. */
export class CommandTimeoutError extends IonCloudError {
  /** The relay's id. */
  readonly relayId: string;
  /** The relay group commanded. */
  readonly group: number;

  constructor(message: string, options: { relayId?: string; group?: number } = {}) {
    super(message);
    this.relayId = options.relayId ?? '';
    this.group = options.group ?? 0;
  }
}

/** A relay group number outside 1 to 4, or a group the relay doesn't have
 * because no channel is in it. */
export class GroupError extends IonCloudError {}

/** The relay would refuse or ignore this command because of the group's mode.
 * Nothing was sent. A locked group (fault or local_control) takes only an
 * unlock; unlock is only for a locked group; a group on the relay's own
 * timetable takes no command. */
export class GroupModeError extends IonCloudError {
  /** The relay group. */
  readonly group: number;
  /** The group's mode as the relay reports it, such as "fault_overvoltage". */
  readonly mode: string;

  constructor(message: string, options: { group?: number; mode?: string } = {}) {
    super(message);
    this.group = options.group ?? 0;
    this.mode = options.mode ?? '';
  }
}
