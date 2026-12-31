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

function trySessionStorage(fn: () => void): void {
  try {
    fn();
  } catch {
    // Ignored: callers treat persistence as best-effort.
  }
}

export function removeSessionStorage(key: string): void {
  trySessionStorage(() => sessionStorage.removeItem(key));
}

export function removeSessionStorageByPrefix(...prefixes: string[]): void {
  trySessionStorage(() => {
    Object.keys(sessionStorage)
      .filter((key) => prefixes.some((prefix) => key.startsWith(prefix)))
      .forEach((key) => sessionStorage.removeItem(key));
  });
}

export function clearSessionStorage(): void {
  trySessionStorage(() => sessionStorage.clear());
}
