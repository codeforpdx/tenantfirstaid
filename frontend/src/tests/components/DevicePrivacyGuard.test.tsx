import { act, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type MockInstance,
} from "vitest";
import DevicePrivacyGuard, {
  PUBLIC_DEVICE_IDLE_MS,
  SHUTDOWN_SECONDS,
} from "../../shared/components/DevicePrivacyGuard";
import { DEVICE_PRIVACY_STORAGE_KEY } from "../../shared/utils/devicePrivacy";
import { redirectHome } from "../../shared/utils/reloadPage";
import HousingContextProvider from "../../contexts/HousingContext";
import useHousingContext from "../../hooks/useHousingContext";

vi.mock("../../shared/utils/reloadPage", () => ({
  reloadPage: vi.fn(),
  redirectHome: vi.fn(),
}));

function IssueInput() {
  const { issueDescription, handleIssueDescription } = useHousingContext();
  return (
    <textarea
      aria-label="issue"
      value={issueDescription}
      onChange={handleIssueDescription}
    />
  );
}

function renderGuard(path = "/chat") {
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <>
            <DevicePrivacyGuard />
            <div>Sensitive page</div>
            <IssueInput />
          </>
        ),
      },
    ],
    { initialEntries: [path] },
  );
  render(
    <HousingContextProvider>
      <RouterProvider router={router} />
    </HousingContextProvider>,
  );
  return router;
}

describe("DevicePrivacyGuard", () => {
  let closeSpy: MockInstance;

  beforeAll(() => {
    HTMLDialogElement.prototype.showModal = vi.fn(function (
      this: HTMLDialogElement,
    ) {
      this.setAttribute("open", "");
    });
    HTMLDialogElement.prototype.close = vi.fn(function (
      this: HTMLDialogElement,
    ) {
      this.removeAttribute("open");
      this.dispatchEvent(new Event("close"));
    });
  });

  beforeEach(() => {
    sessionStorage.clear();
    vi.mocked(redirectHome).mockClear();
    vi.useFakeTimers();
    closeSpy = vi.spyOn(window, "close").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it.each(["/", "/chatbot", "/letterhead"])(
    "shows %s without idle clearing",
    (path) => {
      renderGuard(path);

      act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));

      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    },
  );

  it.each(["/chat", "/letter/oregon/portland", "/CHAT"])(
    "treats the device as public on %s without asking",
    (path) => {
      renderGuard(path);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

      act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));

      expect(screen.getByRole("dialog")).toHaveAccessibleName(
        "Are you still there?",
      );
    },
  );

  it("does not track inactivity on a private device", () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
    renderGuard();

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS * 2));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("tracks inactivity on other pages while an issue is filled in", () => {
    renderGuard("/about");
    fireEvent.change(screen.getByRole("textbox", { name: "issue" }), {
      target: { value: "Mold in my bathroom" },
    });

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("starts idle tracking when navigating to chat", async () => {
    const router = renderGuard("/");
    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS * 2));

    await act(() => router.navigate("/chat"));

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS - 1000));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("keeps a started warning running across navigation", async () => {
    sessionStorage.setItem("chat_messages", "chat history");
    const router = renderGuard();
    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));

    await act(() => router.navigate("/referrals"));
    act(() => vi.advanceTimersByTime(SHUTDOWN_SECONDS * 1000));

    expect(sessionStorage).toHaveLength(0);
    expect(closeSpy).toHaveBeenCalledOnce();
    expect(redirectHome).toHaveBeenCalledOnce();
  });

  it("warns after five idle minutes and cancel restarts inactivity tracking", () => {
    renderGuard();

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));
    expect(screen.getByRole("dialog")).toHaveTextContent(
      `close in ${SHUTDOWN_SECONDS} seconds`,
    );

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS - 1000));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("announces the countdown to screen readers in 10-second steps", () => {
    renderGuard();

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));
    act(() => vi.advanceTimersByTime(5000));

    expect(screen.getByRole("dialog")).toHaveTextContent(
      `close in ${SHUTDOWN_SECONDS - 5} seconds`,
    );
    expect(screen.getByTestId("countdown-live")).toHaveTextContent(
      `${SHUTDOWN_SECONDS} seconds remaining`,
    );
  });

  it("counts a non-bubbling scroll inside the page as public-device activity", () => {
    renderGuard();

    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS - 1000));
    fireEvent.scroll(screen.getByText("Sensitive page"));
    act(() => vi.advanceTimersByTime(1000));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("clears right away when the tab wakes after a long sleep", () => {
    renderGuard();

    // Timers don't run while the device sleeps; only the clock moves on.
    vi.setSystemTime(Date.now() + 60 * 60 * 1000);
    act(() => vi.advanceTimersByTime(1000));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(sessionStorage).toHaveLength(0);
    expect(closeSpy).toHaveBeenCalledOnce();
    expect(redirectHome).toHaveBeenCalledOnce();
  });

  it("clears right away when input arrives before the timer after a long sleep", () => {
    renderGuard();

    vi.setSystemTime(Date.now() + 60 * 60 * 1000);
    fireEvent.touchStart(window);
    fireEvent.mouseMove(window);

    expect(sessionStorage).toHaveLength(0);
    expect(redirectHome).toHaveBeenCalledOnce();
  });

  it("clears instead of cancelling when the warning already ran out", () => {
    renderGuard();
    act(() => vi.advanceTimersByTime(PUBLIC_DEVICE_IDLE_MS));

    vi.setSystemTime(Date.now() + SHUTDOWN_SECONDS * 1000);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(sessionStorage).toHaveLength(0);
    expect(redirectHome).toHaveBeenCalledOnce();
  });
});
