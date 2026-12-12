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
import { DEVICE_PRIVACY_STORAGE_KEY } from "../../shared/utils/devicePrivacy";

// Complete generation without a network request while using the real message hook.
vi.mock("../../pages/Chat/utils/streamHelper", () => ({
  streamText: async ({ onDone }: { onDone?: () => void }) => onDone?.(),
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

async function renderConversation(path: string) {
  const router = createMemoryRouter(
    [
      { path: "/chat/:state?/:city?", element: <Chat /> },
      { path: "/letter/:state?/:city?", element: <Letter /> },
      { path: "/about", element: <div>About</div> },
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
});

describe("public device", () => {
  it("does not store or restore history", async () => {
    sessionStorage.setItem(DEVICE_PRIVACY_STORAGE_KEY, "public");
    sessionStorage.setItem(
      "chat_messages:portland",
      JSON.stringify([{ type: "human", content: "Old message", id: "old" }]),
    );
    await renderConversation("/chat/or/portland");
    expect(screen.getByTestId("messages").textContent).toBe("");

    fireEvent.click(screen.getByRole("button", { name: "Add message" }));

    expect(screen.getByTestId("messages").textContent).toBe("New message");
    expect(
      JSON.parse(sessionStorage.getItem("chat_messages:portland") ?? "[]"),
    ).toEqual([{ type: "human", content: "Old message", id: "old" }]);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("chat response interruption notice", () => {
  const notice =
    "The response was interrupted. Please send your message again.";
  const key = "chat_messages:portland";

  it("adds one UI-only notice for a restored unanswered message", async () => {
    const history = [{ type: "human", content: "Old message", id: "old" }];
    sessionStorage.setItem(key, JSON.stringify(history));
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      body: null,
    } as Response);
    const view = await renderConversation("/chat/or/portland");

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

    view.unmount();
    await renderConversation("/chat/or/portland");
    expect(screen.getByTestId("messages").textContent).toBe(
      `Old message|${notice}`,
    );
  });

  it("does not show a notice for a completed restored response", async () => {
    sessionStorage.setItem(
      key,
      JSON.stringify([
        { type: "human", content: "Old message", id: "old" },
        { type: "ai", content: "Answer", id: "answer", complete: true },
      ]),
    );
    await renderConversation("/chat/or/portland");
    expect(screen.getByTestId("messages")).not.toHaveTextContent(notice);
  });

  it("does not treat a newly submitted message as interrupted", async () => {
    await renderConversation("/chat/or/portland");
    fireEvent.click(screen.getByRole("button", { name: "Add message" }));
    expect(screen.getByTestId("messages").textContent).toBe("New message");
  });

  it("shows the notice after switching jurisdictions away and back", async () => {
    sessionStorage.setItem(
      key,
      JSON.stringify([{ type: "human", content: "Old message", id: "old" }]),
    );
    const { router } = await renderConversation("/chat/or/eugene");
    expect(screen.getByTestId("messages").textContent).toBe("");

    await act(() => router.navigate("/chat/or/portland"));

    expect(screen.getByTestId("messages").textContent).toBe(
      `Old message|${notice}`,
    );
  });
});

describe("restored letter for a different issue", () => {
  const key = "letter_messages:portland,";

  beforeEach(() => {
    sessionStorage.setItem(
      key,
      JSON.stringify([
        { type: "human", content: "Portland, OR: Mold issue", id: "prompt" },
        { type: "ai", content: "Old letter", id: "letter", complete: true },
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

  it("generates a new letter when the current issue differs", async () => {
    await openLetterWithIssue("Broken heater");

    await waitFor(
      () =>
        expect(screen.getByTestId("messages")).toHaveTextContent(
          "Broken heater",
        ),
      { timeout: 2000 },
    );
    expect(screen.getByTestId("messages")).not.toHaveTextContent("Old letter");
  });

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

    const stored = JSON.parse(
      sessionStorage.getItem("letter_messages:portland,") ?? "[]",
    );
    expect(stored).toHaveLength(1);
    expect(stored[0].type).toBe("human");
  });
});

describe("letter response interruption notice", () => {
  const notice =
    "The response was interrupted. Please send your message again.";

  it("adds a notice for a restored unanswered follow-up", async () => {
    sessionStorage.setItem(
      "letter_messages:portland,",
      JSON.stringify([
        { type: "human", content: "Prompt", id: "prompt" },
        { type: "ai", content: "Letter", id: "letter", complete: true },
        { type: "human", content: "Follow-up", id: "follow-up" },
      ]),
    );
    await renderConversation("/letter/or/portland");

    await waitFor(() =>
      expect(screen.getByTestId("messages").textContent).toBe(
        `Prompt|Letter|Follow-up|${notice}`,
      ),
    );
  });
});
