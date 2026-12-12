import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import DeviceTypeControl from "../../shared/components/DeviceTypeControl";
import { DEVICE_PRIVACY_STORAGE_KEY } from "../../shared/utils/devicePrivacy";
import { reloadPage } from "../../shared/utils/reloadPage";

vi.mock("../../shared/utils/reloadPage", () => ({
  reloadPage: vi.fn(),
}));

describe("DeviceTypeControl", () => {
  beforeEach(() => {
    sessionStorage.clear();
    vi.mocked(reloadPage).mockClear();
  });

  it("renders nothing before a device type is chosen", () => {
    const { container } = render(<DeviceTypeControl />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the chosen device type", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "public");
    render(<DeviceTypeControl />);
    expect(screen.getByText(/Public device/)).toBeInTheDocument();
  });

  it("clears all sessionStorage before reloading", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "public");
    sessionStorage.setItem("chat_messages:portland", "previous user's chat");
    sessionStorage.setItem("letter_messages:portland,", "previous letter");
    sessionStorage.setItem("other", "anything else");
    render(<DeviceTypeControl />);

    fireEvent.click(
      screen.getByRole("button", { name: "Change (clears history)" }),
    );

    expect(sessionStorage).toHaveLength(0);
    expect(reloadPage).toHaveBeenCalledOnce();
  });

  it("still reloads when sessionStorage is blocked", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
    render(<DeviceTypeControl />);
    vi.spyOn(Storage.prototype, "clear").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });

    fireEvent.click(
      screen.getByRole("button", { name: "Change (clears history)" }),
    );

    expect(reloadPage).toHaveBeenCalledOnce();
  });
});
