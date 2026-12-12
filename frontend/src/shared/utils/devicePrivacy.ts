import { readStorage } from "./storage";

export const DEVICE_PRIVACY_STORAGE_KEY = "device_privacy";

export type DevicePrivacy = "private" | "public";

/**
 * Reads the device privacy choice stored for this tab, if any.
 */
export function readDevicePrivacy(): DevicePrivacy | null {
  const stored = readStorage(DEVICE_PRIVACY_STORAGE_KEY, "sessionStorage");
  return stored === "private" || stored === "public" ? stored : null;
}

/**
 * Returns the key to store message history under, or undefined unless the
 * device is private: closed tabs can be reopened with their sessionStorage.
 */
export function privateDeviceStorageKey(key: string): string | undefined {
  return readDevicePrivacy() === "private" ? key : undefined;
}
