import { readDevicePrivacy } from "../utils/devicePrivacy";
import { reloadPage } from "../utils/reloadPage";
import { clearSessionStorage } from "../utils/storage";

/**
 * Shows the device type chosen for this tab and lets the user change it.
 * Changing clears all sessionStorage so a later user can't switch to reveal history.
 */
export default function DeviceTypeControl() {
  const devicePrivacy = readDevicePrivacy();
  if (devicePrivacy === null) return null;

  function changeDeviceType() {
    clearSessionStorage();
    reloadPage();
  }

  return (
    <p className="mt-3 text-center text-xs text-gray-dark">
      {devicePrivacy === "public" ? "Public" : "Private"} device ·{" "}
      <button
        type="button"
        onClick={changeDeviceType}
        className="underline text-blue-dark hover:text-blue-medium"
      >
        Change (clears history)
      </button>
    </p>
  );
}
