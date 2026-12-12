import { useSyncExternalStore } from "react";
import { readStorage, writeStorage } from "./storage";

export const DEVICE_PRIVACY_STORAGE_KEY = "device_privacy";

export type DevicePrivacy = "private" | "public";

const listeners = new Set<() => void>();

function readDevicePrivacy(): DevicePrivacy {
  return readStorage(DEVICE_PRIVACY_STORAGE_KEY, "sessionStorage") === "private"
    ? "private"
    : "public";
}

export function setDevicePrivacy(value: DevicePrivacy): void {
  writeStorage(DEVICE_PRIVACY_STORAGE_KEY, value, "sessionStorage");
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useDevicePrivacy(): DevicePrivacy {
  return useSyncExternalStore(subscribe, readDevicePrivacy);
}

/**
 * Returns the key to store message history under, or undefined unless the
 * device is private: closed tabs can be reopened with their sessionStorage.
 */
export function usePrivateStorageKey(key: string): string | undefined {
  return useDevicePrivacy() === "private" ? key : undefined;
}
