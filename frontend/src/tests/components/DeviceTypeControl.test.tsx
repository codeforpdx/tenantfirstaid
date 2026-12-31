import { fireEvent, render, screen } from "@testing-library/react";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import DeviceTypeControl from "../../shared/components/DeviceTypeControl";
import { DEVICE_PRIVACY_STORAGE_KEY } from "../../shared/utils/devicePrivacy";
import { reloadPage } from "../../shared/utils/reloadPage";

vi.mock("../../shared/utils/reloadPage", () => ({
  reloadPage: vi.fn(),
}));

describe("DeviceTypeControl", () => {
  beforeAll(() => {
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "");
    };
  });

  beforeEach(() => {
    sessionStorage.clear();
    vi.mocked(reloadPage).mockClear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("switches a public device to private without clearing or reloading", () => {
    sessionStorage.setItem("chat_messages", "current chat");
    render(<DeviceTypeControl />);
    expect(screen.getByText(/Public device/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Switch to private" }));

    expect(screen.getByText(/Private device/)).toBeInTheDocument();
    expect(sessionStorage.getItem(DEVICE_PRIVACY_STORAGE_KEY)).toBe("private");
    expect(sessionStorage.getItem("chat_messages")).toBe("current chat");
    expect(reloadPage).not.toHaveBeenCalled();
  });

  it("asks before switching to public", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
    sessionStorage.setItem("chat_messages", "current chat");
    render(<DeviceTypeControl />);

    fireEvent.click(screen.getByRole("button", { name: "Switch to public" }));
    expect(screen.getByRole("dialog")).toHaveAccessibleName(
      "Switch to a public device?",
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(sessionStorage.getItem("chat_messages")).toBe("current chat");
    expect(reloadPage).not.toHaveBeenCalled();
  });

  it("clears all sessionStorage before reloading when switching to public", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
    sessionStorage.setItem("chat_messages", "previous user's chat");
    render(<DeviceTypeControl />);

    fireEvent.click(screen.getByRole("button", { name: "Switch to public" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear and switch" }));

    expect(sessionStorage).toHaveLength(0);
    expect(reloadPage).toHaveBeenCalledOnce();
  });

  it("still reloads when sessionStorage is blocked", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
    render(<DeviceTypeControl />);
    vi.spyOn(Storage.prototype, "clear").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });

    fireEvent.click(screen.getByRole("button", { name: "Switch to public" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear and switch" }));

    expect(reloadPage).toHaveBeenCalledOnce();
  });
});
