type StorageArea = "localStorage" | "sessionStorage";

/**
 * Reads a localStorage (or sessionStorage) value, returning null when the key
 * is absent or when storage access throws (e.g. blocked site data).
 */
export function readStorage(
  key: string,
  area: StorageArea = "localStorage",
): string | null {
  try {
    return window[area].getItem(key);
  } catch {
    return null;
  }
}

/**
 * Writes a localStorage (or sessionStorage) value as best-effort persistence.
 * Storage failures are ignored, but a full quota is logged.
 */
export function writeStorage(
  key: string,
  value: string,
  area: StorageArea = "localStorage",
): void {
  try {
    window[area].setItem(key, value);
  } catch (error) {
    // A full quota leaves the previous value in place.
    if (error instanceof DOMException && error.name === "QuotaExceededError") {
      console.warn(`${area} quota exceeded; "${key}" not saved`);
    }
  }
}

/**
 * Removes a sessionStorage value as best-effort persistence.
 * Storage failures are ignored.
 */
export function removeSessionStorage(key: string): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    // Ignored: callers treat persistence as best-effort.
  }
}

/**
 * Clears all sessionStorage for this origin as best-effort persistence.
 * Storage failures are ignored.
 */
export function clearSessionStorage(): void {
  try {
    sessionStorage.clear();
  } catch {
    // Ignored: callers treat persistence as best-effort.
  }
}
