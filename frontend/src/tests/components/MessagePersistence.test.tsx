import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { HumanMessage } from "@langchain/core/messages";
import type { Dispatch, SetStateAction } from "react";
import { StrictMode } from "react";
import type { ChatMessage } from "../../shared/types/messages";
import Chat from "../../Chat";
import Letter from "../../Letter";
import HousingContextProvider from "../../contexts/HousingContext";
import useHousingContext from "../../hooks/useHousingContext";
import {
  DEVICE_PRIVACY_STORAGE_KEY,
  setDevicePrivacy,
} from "../../shared/utils/devicePrivacy";
import { streamText } from "../../pages/Chat/utils/streamHelper";
import { buildLetterPrompt } from "../../pages/Letter/utils/letterHelper";
import {
  resolveJurisdiction,
  toLocation,
} from "../../shared/utils/jurisdiction";

// Complete generation without a network request while using the real message hook.
vi.mock("../../pages/Chat/utils/streamHelper", () => ({
  streamText: vi.fn(async ({ onDone }: { onDone?: () => void }) => onDone?.()),
}));

vi.mock("../../pages/Letter/components/LetterGenerationDialog", () => ({
  default: () => null,
}));

vi.mock("../../pages/Chat/components/MessageWindow", () => ({
  default: ({
    messages,
    setMessages,
    addMessage,
  }: {
    messages: ChatMessage[];
    setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
    addMessage: (location: { state: string; city: string }) => Promise<unknown>;
  }) => (
    <div>
      <div data-testid="messages">
        {messages.map((message) => message.text).join("|")}
      </div>
      <button
        onClick={() =>
          setMessages((previous) => [
            ...previous,
            new HumanMessage({ content: "New message", id: "new" }),
          ])
        }
      >
        Add message
      </button>
      <button
        onClick={() => {
          void addMessage({ state: "or", city: "portland" });
        }}
      >
        Send request
      </button>
    </div>
  ),
}));

function IssueInput() {
  const { issueDescription, handleIssueDescription } = useHousingContext();
  return (
    <div data-testid="messages">
      <textarea
        aria-label="issue"
        value={issueDescription}
        onChange={handleIssueDescription}
      />
    </div>
  );
}

const letterPrompt = (issue: string) =>
  buildLetterPrompt(
    undefined,
    toLocation(resolveJurisdiction("or", "portland")),
    issue,
  );

async function renderConversation(path: string) {
  const router = createMemoryRouter(
    [
      { path: "/chat/:state?/:city?", element: <Chat /> },
      { path: "/letter/:state?/:city?", element: <Letter /> },
      { path: "/issue", element: <IssueInput /> },
    ],
    { initialEntries: [path] },
  );
  const view = render(
    <StrictMode>
      <QueryClientProvider client={new QueryClient()}>
        <HousingContextProvider>
          <RouterProvider router={router} />
        </HousingContextProvider>
      </QueryClientProvider>
    </StrictMode>,
  );
  await screen.findByTestId("messages", {}, { timeout: 2000 });
  return { ...view, router };
}

beforeEach(() => {
  sessionStorage.clear();
  sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "private");
  vi.mocked(streamText).mockClear();
});

describe("public device (the default)", () => {
  it("does not store or restore history", async () => {
    sessionStorage.removeItem(DEVICE_PRIVACY_STORAGE_KEY);
    sessionStorage.setItem(
      "chat_messages",
      JSON.stringify([{ type: "human", content: "Old message", id: "old" }]),
    );
    await renderConversation("/chat/or/portland");
    expect(screen.getByTestId("messages").textContent).toBe("");

    fireEvent.click(screen.getByRole("button", { name: "Add message" }));

    expect(screen.getByTestId("messages").textContent).toBe("New message");
    expect(JSON.parse(sessionStorage.getItem("chat_messages") ?? "[]")).toEqual(
      [{ type: "human", content: "Old message", id: "old" }],
    );
  });

  it("saves the current conversation after switching to private", async () => {
    sessionStorage.removeItem(DEVICE_PRIVACY_STORAGE_KEY);
    await renderConversation("/chat/or/portland");
    fireEvent.click(screen.getByRole("button", { name: "Add message" }));
    expect(sessionStorage.getItem("chat_messages")).toBeNull();

    act(() => setDevicePrivacy("private"));

    expect(JSON.parse(sessionStorage.getItem("chat_messages") ?? "[]")).toEqual(
      [{ type: "human", content: "New message", id: "new" }],
    );
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("chat response interruption notice", () => {
  const notice =
    "The response was interrupted. Please send your message again.";
  const key = "chat_messages";

  it("adds one UI-only notice for a restored unanswered message", async () => {
    const history = [{ type: "human", content: "Old message", id: "old" }];
    sessionStorage.setItem(key, JSON.stringify(history));
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      body: null,
    } as Response);
    await renderConversation("/chat/or/portland");

    expect(screen.getByTestId("messages").textContent).toBe(
      `Old message|${notice}`,
    );
    expect(JSON.parse(sessionStorage.getItem(key) ?? "[]")).toEqual(history);
    expect(fetchSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Send request" }));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledOnce());
    const request = JSON.parse(String(fetchSpy.mock.calls[0][1]?.body));
    expect(request.messages).toEqual([
      { role: "human", content: "Old message", id: "old" },
    ]);
  });

  it("keeps the conversation when switching jurisdictions", async () => {
    const { router } = await renderConversation("/chat/or/portland");
    fireEvent.click(screen.getByRole("button", { name: "Add message" }));

    await act(() => router.navigate("/chat/or/eugene"));

    expect(screen.getByTestId("messages").textContent).toBe("New message");
    expect(JSON.parse(sessionStorage.getItem("chat_messages") ?? "[]")).toEqual(
      [{ type: "human", content: "New message", id: "new" }],
    );
  });
});

describe("restored letter for a different issue", () => {
  const key = "letter_messages:portland,";

  beforeEach(() => {
    sessionStorage.setItem(
      key,
      JSON.stringify([
        { type: "human", content: letterPrompt("Mold issue"), id: "prompt" },
        { type: "ai", content: "Old letter", id: "letter" },
      ]),
    );
  });

  async function openLetterWithIssue(issue: string) {
    const { router } = await renderConversation("/issue");
    fireEvent.change(screen.getByRole("textbox", { name: "issue" }), {
      target: { value: issue },
    });
    await act(() => router.navigate("/letter/or/portland"));
  }

  // "landlord" only appears in the prompt template, so the match must be exact.
  it.each(["Broken heater", "landlord"])(
    "generates a new letter for the different issue %s",
    async (issue) => {
      await openLetterWithIssue(issue);

      await waitFor(
        () => expect(screen.getByTestId("messages")).toHaveTextContent(issue),
        { timeout: 2000 },
      );
      expect(screen.getByTestId("messages")).not.toHaveTextContent(
        "Old letter",
      );
    },
  );

  it("restores the letter when the current issue matches", async () => {
    await openLetterWithIssue("Mold issue");

    await waitFor(() =>
      expect(screen.getByTestId("messages")).toHaveTextContent("Old letter"),
    );
  });
});

describe("fresh letter in Strict Mode", () => {
  it("stores the initial prompt once", async () => {
    await renderConversation("/letter/or/portland");

    await waitFor(
      () =>
        expect(screen.getByTestId("messages").textContent).toBe(
          `${letterPrompt("")}|What was generated is just an initial template. Please include details of your specific housing situation to update the letter.`,
        ),
      { timeout: 2000 },
    );
    expect(streamText).toHaveBeenCalledOnce();
    const stored = JSON.parse(
      sessionStorage.getItem("letter_messages:portland,") ?? "[]",
    );
    expect(stored).toHaveLength(1);
    expect(stored[0].type).toBe("human");
  });
});

describe("letter cut off before completion", () => {
  it("generates it again on refresh after a follow-up was answered", async () => {
    sessionStorage.setItem(
      "letter_messages:portland,",
      JSON.stringify([
        { type: "human", content: "Prompt", id: "prompt" },
        { type: "human", content: "Follow-up", id: "follow-up" },
        { type: "ai", content: "Answer", id: "answer" },
      ]),
    );
    await renderConversation("/letter/or/portland");

    await waitFor(
      () =>
        expect(screen.getByTestId("messages")).toHaveTextContent(
          "initial template",
        ),
      { timeout: 2000 },
    );
    expect(screen.getByTestId("messages").textContent).not.toContain(
      "Follow-up",
    );
  });
});
