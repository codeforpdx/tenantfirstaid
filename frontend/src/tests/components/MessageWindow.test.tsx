import { fireEvent, render, screen } from "@testing-library/react";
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

  it("shows the user's follow-up when a restored letter has no generated response", () => {
    renderWithProviders(
      <MessageWindow
        {...defaultProps}
        mode="letter"
        messages={[
          new HumanMessage({ content: "letter prompt", id: "1" }),
          new HumanMessage({ content: "follow-up", id: "2" }),
          new AIMessage({ content: "answer", id: "3" }),
        ]}
      />,
    );

    expect(screen.queryByText("letter prompt")).toBeNull();
    expect(screen.getByText("follow-up")).toBeInTheDocument();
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

  it("delegates clearing to the provided callback", () => {
    const clearMessages = vi.fn();
    renderWithProviders(
      <MessageWindow {...defaultProps} clearMessages={clearMessages} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "clear chat" }));

    expect(clearMessages).toHaveBeenCalledTimes(1);
  });

  it("resets the issue description when clearing the chat", () => {
    renderWithProviders(
      <>
        <IssueDescriptionProbe />
        <MessageWindow {...defaultProps} />
      </>,
    );

    const issueDescription = screen.getByTestId("issue-description-probe");
    fireEvent.change(issueDescription, {
      target: { value: "My previous housing issue" },
    });
    expect(issueDescription).toHaveValue("My previous housing issue");

    fireEvent.click(screen.getByRole("button", { name: "clear chat" }));

    expect(issueDescription).toHaveValue("");
  });
});
