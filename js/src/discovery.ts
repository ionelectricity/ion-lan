/** Finding iON devices on the local network. */

import { NotSupportedError } from './errors';
import type { HANblue } from './hanblue';
import type { SmartRelay } from './relay';

// UNPLANNED: the devices don't announce themselves over mDNS under a service type this
// library can look for yet (firmware issue #104 asks for one, with TXT records).
const NOT_SUPPORTED = "The relay's firmware doesn't offer this over the local network yet.";

/** Options of discover(). */
export interface DiscoverOptions {
  /** Seconds to listen for answers. 5 by default. */
  timeoutSeconds?: number;
}

/**
 * Find the iON Smart Relays and HANblues on the local network by mDNS, and
 * resolve to a client for each. Not available yet: the devices don't announce
 * themselves in a way this library can look for, so it rejects with
 * NotSupportedError. Until then, give each device's IP address.
 */
export async function discover(options: DiscoverOptions = {}): Promise<Array<SmartRelay | HANblue>> {
  void options;
  throw new NotSupportedError(NOT_SUPPORTED);
}
