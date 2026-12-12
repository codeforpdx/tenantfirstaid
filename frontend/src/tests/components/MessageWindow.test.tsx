import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { AIMessage, HumanMessage } from "@langchain/core/messages";
import MessageWindow from "../../pages/Chat/components/MessageWindow";
import type { ChatMessage } from "../../shared/types/messages";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import HousingContextProvider from "../../contexts/HousingContext";
import useHousingContext from "../../hooks/useHousingContext";

function IssueDescriptionProbe() {
  const { issueDescription, handleIssueDescription } = useHousingContext();

  return (
    <textarea
      data-testid="issue-description-probe"
      value={issueDescription}
      onChange={handleIssueDescription}
    />
  );
}

function renderWithProviders(ui: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <HousingContextProvider>
        <MemoryRouter>{ui}</MemoryRouter>
      </HousingContextProvider>
    </QueryClientProvider>,
  );
}

beforeAll(() => {
  if (!("scrollTo" in HTMLElement.prototype)) {
    // eslint-disable-next-line @typescript-eslint/ban-ts-comment
    // @ts-expect-error
    HTMLElement.prototype.scrollTo = function () {};
  }
});

describe("MessageWindow component", () => {
  const messages: ChatMessage[] = [
    new HumanMessage({ content: "first message", id: "1" }),
    new AIMessage({
      content: '{"type":"text","content":"second message"}\n',
      id: "2",
    }),
    new HumanMessage({ content: "third message", id: "3" }),
  ];

  afterEach(() => sessionStorage.clear());

  const defaultProps = {
    mode: "chat" as const,
    messages,
    addMessage: vi.fn(),
    setMessages: vi.fn(),
    isOngoing: true,
    clearMessages: vi.fn(),
  };

  it("hides first 2 messages on letter page", () => {
    renderWithProviders(<MessageWindow {...defaultProps} mode="letter" />);

    expect(screen.queryByText("first message")).toBeNull();
    expect(screen.queryByText("second message")).toBeNull();
    expect(screen.getByText("third message")).toBeInTheDocument();
  });

  it("shows all messages on non-letter pages", () => {
    renderWithProviders(<MessageWindow {...defaultProps} />);

    expect(screen.getByText("first message")).toBeInTheDocument();
    expect(screen.getByText("second message")).toBeInTheDocument();
    expect(screen.getByText("third message")).toBeInTheDocument();
  });

  it("does not show the chat initialization form for an empty letter", () => {
    renderWithProviders(
      <MessageWindow
        {...defaultProps}
        mode="letter"
        messages={[]}
        isOngoing={false}
      />,
    );

    expect(screen.queryByText("Welcome to Tenant First Aid!")).toBeNull();
  });

  it("shows the chat initialization form for an empty chat", () => {
    renderWithProviders(
      <MessageWindow {...defaultProps} messages={[]} isOngoing={false} />,
    );

    expect(
      screen.getByText("Welcome to Tenant First Aid!"),
    ).toBeInTheDocument();
  });

  it("clears the draft, issue description, and messages when clearing", () => {
    const clearMessages = vi.fn();
    renderWithProviders(
      <>
        <IssueDescriptionProbe />
        <MessageWindow {...defaultProps} clearMessages={clearMessages} />
      </>,
    );
    const draft = screen.getByPlaceholderText("Type your message here...");
    const issue = screen.getByTestId("issue-description-probe");
    fireEvent.change(draft, { target: { value: "unsent draft" } });
    fireEvent.change(issue, { target: { value: "My housing issue" } });

    fireEvent.click(screen.getByRole("button", { name: "clear chat" }));

    expect(draft).toHaveValue("");
    expect(issue).toHaveValue("");
    expect(clearMessages).toHaveBeenCalledTimes(1);
  });

  it("keeps Clear available while a reply streams", async () => {
    renderWithProviders(
      <MessageWindow
        {...defaultProps}
        addMessage={() => new Promise(() => {})}
      />,
    );
    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "question" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Switch to private" }),
      ).toBeDisabled(),
    );
    expect(screen.getByRole("button", { name: "clear chat" })).toBeEnabled();
  });

  it.each([
    ["a follow-up", {}, "Send"],
    ["the first reply", { messages: [], isOngoing: false }, "enter chat"],
  ])(
    "disables changing the device type while %s streams",
    async (_name, props, sendButton) => {
      sessionStorage.setItem("device_privacy", "private");
      renderWithProviders(
        <MessageWindow
          {...defaultProps}
          {...props}
          addMessage={() => new Promise(() => {})}
        />,
      );
      const change = screen.getByRole("button", { name: "Switch to public" });
      expect(change).toBeEnabled();

      fireEvent.change(screen.getByRole("textbox"), {
        target: { value: "question" },
      });
      fireEvent.click(screen.getByRole("button", { name: sendButton }));

      await waitFor(() => expect(change).toBeDisabled());
    },
  );
});
