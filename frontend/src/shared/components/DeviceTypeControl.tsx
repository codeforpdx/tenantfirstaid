import { useState } from "react";
import { setDevicePrivacy, useDevicePrivacy } from "../utils/devicePrivacy";
import { reloadPage } from "../utils/reloadPage";
import { clearSessionStorage } from "../utils/storage";
import Modal from "./Modal";

/**
 * Shows this tab's device type and lets the user switch it.
 * Switching to public clears sessionStorage so a later user can't reveal history.
 */
export default function DeviceTypeControl({
  disabled = false,
}: {
  disabled?: boolean;
}) {
  const isPublic = useDevicePrivacy() === "public";
  const [isConfirming, setIsConfirming] = useState(false);

  function switchToPublic() {
    clearSessionStorage();
    reloadPage();
  }

  return (
    <>
      <div className="mt-3 flex items-center justify-center gap-2 whitespace-nowrap text-xs text-gray-dark">
        {isPublic ? "Public" : "Private"} device
        <button
          type="button"
          onClick={() =>
            isPublic ? setDevicePrivacy("private") : setIsConfirming(true)
          }
          disabled={disabled}
          className="px-3 py-1 border border-gray-medium hover:border-gray-dark hover:bg-gray-light disabled:opacity-50"
        >
          Switch to {isPublic ? "private" : "public"}
        </button>
      </div>
      {isConfirming && (
        <Modal
          title="Switch to a public device?"
          onClose={() => setIsConfirming(false)}
        >
          <p className="mb-5 text-gray-dark">
            This clears your conversation from this tab and reloads the page.
          </p>
          <div className="flex justify-end gap-3">
            <button
              type="button"
              onClick={() => setIsConfirming(false)}
              className="border border-green-dark text-green-dark hover:bg-green-light"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={switchToPublic}
              className="bg-green-dark text-white hover:bg-green-medium"
            >
              Clear and switch
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
