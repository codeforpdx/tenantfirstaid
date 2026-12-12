import { useEffect, useRef, useState } from "react";
import Modal from "./Modal";
import { useLocation } from "react-router-dom";
import { clearSessionStorage } from "../utils/storage";
import { redirectHome } from "../utils/reloadPage";
import { useDevicePrivacy } from "../utils/devicePrivacy";
import useHousingContext from "../../hooks/useHousingContext";

export const PUBLIC_DEVICE_IDLE_MS = 5 * 60 * 1000;
export const SHUTDOWN_SECONDS = 120;
const IDLE_CHECK_INTERVAL_MS = 1000;
const EXPIRED_AFTER_MS = PUBLIC_DEVICE_IDLE_MS + SHUTDOWN_SECONDS * 1000;
const ACTIVITY_EVENTS: (keyof WindowEventMap)[] = [
  "click",
  "keydown",
  "mousemove",
  "scroll",
  "touchstart",
  "wheel",
];

function expireSession() {
  clearSessionStorage();
  window.close();
  // Browsers only let scripts close tabs that scripts opened, and close()
  // isn't synchronous, so always redirect away from sensitive content too.
  redirectHome();
}

/**
 * On a public device (the default), clears the session when an inactivity
 * warning expires while a conversation or issue description could be seen.
 */
export default function DevicePrivacyGuard() {
  const { pathname } = useLocation();
  const { issueDescription } = useHousingContext();
  // The issue description outlives the chat and letter pages, so it counts too.
  const hasSensitiveContent =
    /^\/(chat|letter)(\/|$)/i.test(pathname) || issueDescription !== "";
  const devicePrivacy = useDevicePrivacy();
  const [shutdownDeadline, setShutdownDeadline] = useState<number | null>(null);
  const [secondsRemaining, setSecondsRemaining] = useState(SHUTDOWN_SECONDS);
  const lastActivityRef = useRef(Date.now());

  useEffect(() => {
    if (devicePrivacy !== "public" || !hasSensitiveContent) return;
    if (shutdownDeadline !== null) return;

    // After a sleep, input can arrive before the overdue timer: expire first.
    const recordActivity = () => {
      const expired = Date.now() - lastActivityRef.current >= EXPIRED_AFTER_MS;
      lastActivityRef.current = Date.now(); // Expire once, not per event.
      if (expired) expireSession();
    };

    // Capture so scrolling inside inner containers (which doesn't bubble) counts.
    ACTIVITY_EVENTS.forEach((event) =>
      window.addEventListener(event, recordActivity, {
        capture: true,
        passive: true,
      }),
    );
    lastActivityRef.current = Date.now();

    const idleCheckTimer = window.setInterval(() => {
      const elapsed = Date.now() - lastActivityRef.current;
      if (elapsed >= EXPIRED_AFTER_MS) {
        window.clearInterval(idleCheckTimer);
        expireSession();
      } else if (elapsed >= PUBLIC_DEVICE_IDLE_MS) {
        // From last activity, so waking mid-warning shows the true remaining time.
        const deadline = lastActivityRef.current + EXPIRED_AFTER_MS;
        setSecondsRemaining(
          Math.max(0, Math.ceil((deadline - Date.now()) / 1000)),
        );
        setShutdownDeadline(deadline);
      }
    }, IDLE_CHECK_INTERVAL_MS);

    return () => {
      ACTIVITY_EVENTS.forEach((event) =>
        window.removeEventListener(event, recordActivity, { capture: true }),
      );
      window.clearInterval(idleCheckTimer);
    };
  }, [devicePrivacy, hasSensitiveContent, shutdownDeadline]);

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
        expireSession();
      }
    };

    const countdownTimer = window.setInterval(updateCountdown, 250);
    updateCountdown();
    return () => window.clearInterval(countdownTimer);
  }, [shutdownDeadline]);

  function cancelShutdown() {
    if (shutdownDeadline !== null && Date.now() >= shutdownDeadline) {
      expireSession();
      return;
    }
    setShutdownDeadline(null);
    setSecondsRemaining(SHUTDOWN_SECONDS);
  }

  if (shutdownDeadline === null) return null;

  return (
    <Modal title="Are you still there?" onClose={cancelShutdown}>
      <p className="mb-5 text-gray-dark">
        If you do nothing, this page will close in {secondsRemaining}{" "}
        {secondsRemaining === 1 ? "second" : "seconds"}, clearing all message
        history.
      </p>
      {/* Announce in 10-second steps so screen readers aren't interrupted every second. */}
      <p className="sr-only" aria-live="polite" data-testid="countdown-live">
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
  );
}
