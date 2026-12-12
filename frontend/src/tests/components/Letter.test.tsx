import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import {
  vi,
  describe,
  it,
  expect,
  beforeEach,
  afterEach,
  beforeAll,
} from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { AIMessage, HumanMessage } from "@langchain/core/messages";
import type { ChatMessage } from "../../shared/types/messages";

beforeAll(() => {
  if (!("scrollTo" in HTMLElement.prototype)) {
    // eslint-disable-next-line @typescript-eslint/ban-ts-comment
    // @ts-expect-error
    HTMLElement.prototype.scrollTo = function () {};
  }
  HTMLDialogElement.prototype.showModal = vi.fn();
  HTMLDialogElement.prototype.close = vi.fn();
});

vi.mock("../../pages/Chat/utils/streamHelper", () => ({
  streamText: vi.fn(),
}));

vi.mock("../../hooks/useMessages", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useMessages")>()),
  default: vi.fn(),
}));

vi.mock("../../hooks/useLetterContent", () => ({
  useLetterContent: () => ({ letterContent: "" }),
}));

vi.mock("../../pages/Chat/components/MessageWindow", () => ({
  default: ({ clearMessages }: { clearMessages: () => void }) => (
    <div data-testid="message-window">
      <button onClick={clearMessages}>Clear Letter</button>
    </div>
  ),
}));

vi.mock("../../shared/utils/reloadPage", () => ({
  reloadPage: vi.fn(),
}));

import * as streamHelper from "../../pages/Chat/utils/streamHelper";
import useMessages from "../../hooks/useMessages";
import { reloadPage } from "../../shared/utils/reloadPage";
import HousingContextProvider from "../../contexts/HousingContext";

let mockStreamText: ReturnType<typeof vi.fn>;
let mockUseMessages: ReturnType<typeof vi.fn>;
let mockReloadPage: ReturnType<typeof vi.fn>;

const renderLetter = async (initialEntry = "/letter/or/portland?org=org") => {
  const { default: Letter } = await import("../../Letter");
  const queryClient = new QueryClient();
  return render(
    <QueryClientProvider client={queryClient}>
      <HousingContextProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <Routes>
            <Route path="/letter/:state?/:city?" element={<Letter />} />
          </Routes>
        </MemoryRouter>
      </HousingContextProvider>
    </QueryClientProvider>,
  );
};

describe("Letter component - effect orchestration", () => {
  const completedLetter = [
    new HumanMessage({ content: "Prompt", id: "1" }),
    new AIMessage({
      content: "Letter",
      id: "2",
      additional_kwargs: { complete: true },
    }),
  ];

  beforeEach(() => {
    mockStreamText = vi.mocked(streamHelper.streamText);
    mockUseMessages = vi.mocked(useMessages);
    mockReloadPage = vi.mocked(reloadPage);

    mockStreamText.mockClear();
    mockStreamText.mockResolvedValue(undefined);

    mockUseMessages.mockReturnValue({
      addMessage: vi.fn(),
      messages: [],
      setMessages: vi.fn(),
      clearMessages: vi.fn(),
    });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("first effect adds user message before second effect calls streamText", async () => {
    const callOrder: string[] = [];
    const mockSetMessages = vi.fn(() => {
      callOrder.push("setMessages");
    });
    const mockAddMessage = vi.fn();

    mockStreamText.mockImplementation(async () => {
      callOrder.push("streamText");
      return Promise.resolve(undefined);
    });

    mockUseMessages.mockReturnValue({
      addMessage: mockAddMessage,
      messages: [],
      setMessages: mockSetMessages,
      clearMessages: vi.fn(),
    });

    await renderLetter();

    await waitFor(() => {
      expect(callOrder).toContain("setMessages");
      expect(callOrder).toContain("streamText");
    });

    expect(callOrder.indexOf("setMessages")).toBeLessThan(
      callOrder.indexOf("streamText"),
    );

    expect(mockStreamText).toHaveBeenCalledWith(
      expect.objectContaining({
        addMessage: mockAddMessage,
        setMessages: mockSetMessages,
        housingLocation: { state: "or", city: "portland" },
        savePartialOnDrop: false,
      }),
    );
  });

  it("shows loading state before second message arrives", async () => {
    const mockSetMessages = vi.fn();
    const mockAddMessage = vi.fn();

    mockUseMessages.mockReturnValue({
      addMessage: mockAddMessage,
      messages: [new HumanMessage({ content: "hi", id: "1" })],
      setMessages: mockSetMessages,
      clearMessages: vi.fn(),
    });

    await renderLetter();
    await waitFor(() => {
      expect(screen.queryByText("Generating Letter...")).not.toBeNull();
    });
  });

  it("restores a completed response without generating again", async () => {
    const mockSetMessages = vi.fn();
    mockUseMessages.mockReturnValue({
      addMessage: vi.fn(),
      messages: completedLetter,
      setMessages: mockSetMessages,
      clearMessages: vi.fn(),
    });

    await renderLetter();

    expect(screen.getByTestId("message-window")).not.toBeNull();
    expect(screen.queryByText("Generating Letter...")).toBeNull();
    expect(HTMLDialogElement.prototype.showModal).not.toHaveBeenCalled();
    expect(mockSetMessages).not.toHaveBeenCalled();
    expect(mockStreamText).not.toHaveBeenCalled();
  });

  it("retries an incomplete restored session without duplicating the prompt", async () => {
    const mockSetMessages = vi.fn();
    const restoredPrompt = new HumanMessage({ content: "Prompt", id: "1" });
    mockUseMessages.mockReturnValue({
      addMessage: vi.fn(),
      messages: [restoredPrompt],
      setMessages: mockSetMessages,
      clearMessages: vi.fn(),
    });

    await renderLetter();

    await waitFor(() => {
      expect(mockStreamText).toHaveBeenCalled();
    });

    for (const [update] of mockSetMessages.mock.calls) {
      const updated: ChatMessage[] = update([restoredPrompt]);
      expect(updated.filter((msg) => msg.type === "human")).toHaveLength(1);
    }
  });

  it("clears the letter before reloading the page", async () => {
    const mockClearMessages = vi.fn();
    mockUseMessages.mockReturnValue({
      addMessage: vi.fn(),
      messages: completedLetter,
      setMessages: vi.fn(),
      clearMessages: mockClearMessages,
    });

    await renderLetter();
    fireEvent.click(screen.getByText("Clear Letter"));

    expect(mockClearMessages.mock.invocationCallOrder[0]).toBeLessThan(
      mockReloadPage.mock.invocationCallOrder[0],
    );
  });

  it("dialog closes when close button clicked", async () => {
    const closeMock = vi.fn();
    HTMLDialogElement.prototype.close = closeMock;

    await renderLetter();

    const closeButton = screen.getByText("Close");

    act(() => {
      fireEvent.click(closeButton);
    });

    expect(closeMock).toHaveBeenCalled();
  });

  it("renders correctly when accessing /letter route directly", async () => {
    await renderLetter("/letter");

    await waitFor(() => {
      expect(mockStreamText).toHaveBeenCalled();
    });
  });

  it("redirects a legacy /letter/:org/:loc link to the canonical form", async () => {
    await renderLetter("/letter/PartnerOrg/eugene");

    await waitFor(() => {
      expect(mockStreamText).toHaveBeenCalledWith(
        expect.objectContaining({
          housingLocation: { state: "or", city: "eugene" },
        }),
      );
    });
  });

  it("redirects an out-of-state /letter link to Oregon", async () => {
    await renderLetter("/letter/wa/seattle");

    await waitFor(() => {
      expect(mockStreamText).toHaveBeenCalledWith(
        expect.objectContaining({
          housingLocation: { state: "or", city: null },
        }),
      );
    });
  });

  it("shows the redirect notice for a partner org link", async () => {
    await renderLetter("/letter/or?org=legal-aid");

    expect(
      screen.getByText(/It'll take a few seconds/, { selector: "p" })
        .textContent,
    ).toMatch(/redirected/);
  });

  it("omits the redirect notice when the org sanitizes to empty", async () => {
    await renderLetter("/letter/or?org=%21%21");

    expect(
      screen.getByText(/It'll take a few seconds/, { selector: "p" })
        .textContent,
    ).not.toMatch(/redirected/);
  });

  it("adds error message when stream ends without calling onDone", async () => {
    // Simulate a dropped connection: streamText resolves but never calls onDone.
    const mockSetMessages = vi.fn();
    mockStreamText.mockImplementation(() => Promise.resolve());

    mockUseMessages.mockReturnValue({
      addMessage: vi.fn(),
      messages: [],
      setMessages: mockSetMessages,
      clearMessages: vi.fn(),
    });

    await renderLetter();

    await waitFor(() => {
      expect(mockStreamText).toHaveBeenCalled();
    });

    // Should not add the instruction message (no letter was cleanly generated).
    const addedInstructionMessage = mockSetMessages.mock.calls.find((call) => {
      const result = call[0]([]);
      return result.some(
        (msg: ChatMessage) =>
          "text" in msg && msg.text.includes("initial template"),
      );
    });
    expect(addedInstructionMessage).toBeUndefined();

    // Should add the error message so the user isn't left with an empty panel.
    const addedErrorMessage = mockSetMessages.mock.calls.find((call) => {
      const result = call[0]([]);
      return result.some(
        (msg: ChatMessage) =>
          "text" in msg && msg.text.includes("Unable to generate"),
      );
    });
    expect(addedErrorMessage).toBeDefined();
  });
});
