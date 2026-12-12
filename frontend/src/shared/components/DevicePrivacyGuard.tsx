import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { clearSessionStorage, writeStorage } from "../utils/storage";
import {
  DEVICE_PRIVACY_STORAGE_KEY,
  readDevicePrivacy,
  type DevicePrivacy,
} from "../utils/devicePrivacy";

export const PUBLIC_DEVICE_IDLE_MS = 5 * 60 * 1000;
export const SHUTDOWN_SECONDS = 120;
const IDLE_CHECK_INTERVAL_MS = 1000;

interface Props {
  children: React.ReactNode;
}

/**
 * Requires a device privacy choice before rendering sensitive pages and, on a
 * public device, clears the session after an inactivity warning expires.
 */
export default function DevicePrivacyGuard({ children }: Props) {
  const { pathname } = useLocation();
  const requiresPrivacyChoice = /^\/(chat|letter)(\/|$)/i.test(pathname);
  const [devicePrivacy, setDevicePrivacy] = useState<DevicePrivacy | null>(
    readDevicePrivacy,
  );
  const [shutdownDeadline, setShutdownDeadline] = useState<number | null>(null);
  const [secondsRemaining, setSecondsRemaining] = useState(SHUTDOWN_SECONDS);
  const lastActivityRef = useRef(Date.now());

  useEffect(() => {
    if (devicePrivacy !== "public" || shutdownDeadline !== null) return;

    const recordActivity = () => {
      lastActivityRef.current = Date.now();
    };

    const activityEvents: (keyof WindowEventMap)[] = [
      "click",
      "keydown",
      "mousemove",
      "scroll",
      "touchstart",
      "wheel",
    ];
    // Capture so scrolling inside inner containers (which doesn't bubble) counts.
    activityEvents.forEach((event) =>
      window.addEventListener(event, recordActivity, {
        capture: true,
        passive: true,
      }),
    );
    recordActivity();

    const idleCheckTimer = window.setInterval(() => {
      if (Date.now() - lastActivityRef.current >= PUBLIC_DEVICE_IDLE_MS) {
        setShutdownDeadline(Date.now() + SHUTDOWN_SECONDS * 1000);
        setSecondsRemaining(SHUTDOWN_SECONDS);
      }
    }, IDLE_CHECK_INTERVAL_MS);

    return () => {
      activityEvents.forEach((event) =>
        window.removeEventListener(event, recordActivity, { capture: true }),
      );
      window.clearInterval(idleCheckTimer);
    };
  }, [devicePrivacy, shutdownDeadline]);

  useEffect(() => {
    if (shutdownDeadline === null) return;

    const updateCountdown = () => {
      const remaining = Math.max(
        0,
        Math.ceil((shutdownDeadline - Date.now()) / 1000),
      );
      setSecondsRemaining(remaining);

      if (remaining === 0) {
        window.clearInterval(countdownTimer);
        clearSessionStorage();
        window.close();
        // Browsers only let scripts close tabs that scripts opened, and close()
        // isn't synchronous, so always redirect away from sensitive content too.
        window.location.replace("/");
      }
    };

    const countdownTimer = window.setInterval(updateCountdown, 250);
    updateCountdown();
    return () => window.clearInterval(countdownTimer);
  }, [shutdownDeadline]);

  function selectDevice(value: DevicePrivacy) {
    writeStorage(DEVICE_PRIVACY_STORAGE_KEY, value, "sessionStorage");
    setDevicePrivacy(value);
  }

  function cancelShutdown() {
    setShutdownDeadline(null);
    setSecondsRemaining(SHUTDOWN_SECONDS);
  }

  if (devicePrivacy === null && requiresPrivacyChoice) {
    return (
      <Modal title="Is this a public or private device?" dismissible={false}>
        <p className="mb-5 text-gray-dark">
          Choose public if other people can access this device. We will use your
          answer to help protect your conversation history.
        </p>
        <div className="flex flex-col gap-3 sm:flex-row sm:justify-end">
          <button
            type="button"
            onClick={() => selectDevice("public")}
            className="border border-green-dark text-green-dark hover:bg-green-light"
          >
            Public device
          </button>
          <button
            type="button"
            onClick={() => selectDevice("private")}
            className="bg-green-dark text-white hover:bg-green-medium"
          >
            Private device
          </button>
        </div>
      </Modal>
    );
  }

  return (
    <>
      {children}
      {shutdownDeadline !== null && (
        <Modal title="Are you still there?" onClose={cancelShutdown}>
          <p className="mb-5 text-gray-dark">
            If you do nothing, this page will close in {secondsRemaining}{" "}
            {secondsRemaining === 1 ? "second" : "seconds"}, clearing all
            message history.
          </p>
          {/* Announce in 10-second steps so screen readers aren't interrupted every second. */}
          <p
            className="sr-only"
            aria-live="polite"
            data-testid="countdown-live"
          >
            {Math.ceil(secondsRemaining / 10) * 10} seconds remaining
          </p>
          <div className="flex justify-end">
            <button
              type="button"
              onClick={cancelShutdown}
              className="bg-green-dark text-white hover:bg-green-medium"
            >
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

interface ModalProps {
  children: React.ReactNode;
  title: string;
  /** When false, Escape cannot dismiss the dialog; only an explicit choice can. */
  dismissible?: boolean;
  onClose?: () => void;
}

function Modal({ children, title, dismissible = true, onClose }: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      onCancel={(event) => {
        if (!dismissible) event.preventDefault();
      }}
      onClose={(event) => {
        // Chromium can close a modal on a repeated Escape without a cancel event.
        if (!dismissible) {
          event.currentTarget.showModal();
          return;
        }
        onClose?.();
      }}
      aria-labelledby="device-privacy-dialog-title"
      className="fixed top-1/2 left-1/2 w-full max-w-lg -translate-x-1/2 -translate-y-1/2 rounded-lg border-none bg-white p-6 shadow-xl backdrop:bg-black/50"
    >
      <h2 id="device-privacy-dialog-title" className="mb-3 text-xl font-bold">
        {title}
      </h2>
      {children}
    </dialog>
  );
}
