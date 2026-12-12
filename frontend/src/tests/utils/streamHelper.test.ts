import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { AIMessage, HumanMessage } from "@langchain/core/messages";
import {
  streamText,
  type StreamTextOptions,
} from "../../pages/Chat/utils/streamHelper";

function createMockReader(
  chunks: string[],
): ReadableStreamDefaultReader<Uint8Array> {
  let index = 0;
  return {
    read: vi.fn(async () => {
      if (index >= chunks.length) {
        return { done: true, value: undefined };
      }
      const encoder = new TextEncoder();
      const value = encoder.encode(chunks[index]);
      index++;
      return { done: false, value };
    }),
    releaseLock: vi.fn(),
    cancel: vi.fn(),
    closed: Promise.resolve(undefined),
  } as unknown as ReadableStreamDefaultReader<Uint8Array>;
}

describe("streamText", () => {
  let mockAddMessage: ReturnType<typeof vi.fn>;
  let mockSetMessages: ReturnType<typeof vi.fn>;
  let mockSetIsLoading: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    mockAddMessage = vi.fn();
    mockSetMessages = vi.fn();
    mockSetIsLoading = vi.fn();
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(Date, "now").mockReturnValue(1000000);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("should stream text chunks and update bot message progressively", async () => {
    const mockReader = createMockReader([
      '{"type":"text","content":"Hello"}\n',
      '{"type":"text","content":"world"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    expect(mockAddMessage).toHaveBeenCalledWith({
      city: "portland",
      state: "or",
    });
    expect(mockSetMessages).toHaveBeenCalledTimes(4); // Initial + 2 chunks + completion.
    expect(mockSetIsLoading).toHaveBeenCalledWith(true);
    expect(mockSetIsLoading).toHaveBeenCalledWith(false);
    expect(mockSetIsLoading).toHaveBeenCalledTimes(2);
  });

  it("should accumulate text correctly and only update the bot message", async () => {
    const mockReader = createMockReader([
      '{"type":"text","content":"First"}\n',
      '{"type":"text","content":" chunk"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    const calls = mockSetMessages.mock.calls;
    const updateCall = calls[calls.length - 2][0];
    const existingMessages = [
      new HumanMessage({ content: "User message", id: "999" }),
      new AIMessage({ content: "First", id: "1000001" }),
    ];

    const updated = updateCall(existingMessages);

    expect(updated[0]).toEqual(existingMessages[0]);
    expect(updated[1].content).toBe(
      '{"type":"text","content":"First"}\n{"type":"text","content":" chunk"}\n',
    );
  });

  it("should set loading to false even when error occurs and set error message", async () => {
    mockAddMessage.mockRejectedValue(new Error("Stream failed"));

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    expect(mockSetIsLoading).toHaveBeenCalledWith(false);
    expect(console.error).toHaveBeenCalledWith("Error:", expect.any(Error));

    // The empty bot message is added before the API call (calls[0]).
    // The catch block appends the error message as the second setMessages call (calls[1]).
    const updateCall = mockSetMessages.mock.calls[1][0];
    const existingMessages = [
      new HumanMessage({ content: "User message", id: "999" }),
      new AIMessage({ content: "", id: "1000001" }),
    ];
    const result = updateCall(existingMessages);
    expect(result).toHaveLength(2);
    expect(result[1].text).toContain("Sorry, I encountered an error");
  });

  it("should not add an error message to a conversation that was cleared mid-stream", async () => {
    mockAddMessage.mockRejectedValue(new Error("Stream failed"));

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    const updateCall = mockSetMessages.mock.calls[1][0];
    expect(updateCall([])).toEqual([]);
  });

  it("should silently stop without an error message when the request is aborted", async () => {
    mockAddMessage.mockRejectedValue(
      new DOMException("The user aborted a request.", "AbortError"),
    );

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    expect(mockSetIsLoading).toHaveBeenCalledWith(false);
    expect(console.error).not.toHaveBeenCalled();
    // Only the initial empty placeholder was added — no error message patched in.
    expect(mockSetMessages).toHaveBeenCalledTimes(1);
  });

  it("should accumulate reasoning and text chunks in order", async () => {
    const mockReader = createMockReader([
      '{"type":"reasoning","content":"Let me think."}\n',
      '{"type":"text","content":"Here is the answer."}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    // The done chunk marks the accumulated AI message complete.
    expect(mockSetMessages).toHaveBeenCalledTimes(4);

    const lastCalls = mockSetMessages.mock.calls;
    const lastUpdateCall = lastCalls[lastCalls.length - 2][0];
    const updated = lastUpdateCall([
      new AIMessage({ content: "", id: "1000001" }),
    ]);
    expect(updated[0].content).toBe(
      '{"type":"reasoning","content":"Let me think."}\n{"type":"text","content":"Here is the answer."}\n',
    );
  });

  it("should flush buffer when final chunk has no trailing newline", async () => {
    // The last chunk intentionally omits a trailing newline to exercise the
    // buffer-flush path that runs when done=true and buffer is non-empty.
    // This simulates a dropped connection (no done chunk from backend).
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const mockReader = createMockReader([
      '{"type":"text","content":"Hello"}\n',
      '{"type":"text","content":"world"}', // no trailing newline, no done chunk
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    // 1 initial + 2 chunk updates + 1 marking the partial response complete.
    expect(mockSetMessages).toHaveBeenCalledTimes(4);

    const lastChunkUpdate = mockSetMessages.mock.calls[2][0];
    const updated = lastChunkUpdate([
      new AIMessage({ content: "", id: "1000001" }),
    ]);
    expect(updated[0].content).toBe(
      '{"type":"text","content":"Hello"}\n{"type":"text","content":"world"}\n',
    );
  });

  it("should handle null reader and log error", async () => {
    mockAddMessage.mockResolvedValue(undefined);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      setIsLoading: mockSetIsLoading,
    } as StreamTextOptions);

    expect(console.error).toHaveBeenCalledWith("Stream reader is unavailable");
    expect(mockSetIsLoading).toHaveBeenCalledWith(false);
    // setMessages is called twice: once to add the empty placeholder, once to replace
    // it with a UiMessage error so the letter page slice(2) can show the error.
    expect(mockSetMessages).toHaveBeenCalledTimes(2);
    const replaceCall = mockSetMessages.mock.calls[1][0];
    const result2 = replaceCall([
      new AIMessage({ content: "", id: "1000001" }),
    ]);
    expect(result2[0].text).toContain("Sorry, I encountered an error");
  });

  it("should call onDone when done chunk is received", async () => {
    const mockOnDone = vi.fn();
    const mockReader = createMockReader([
      '{"type":"text","content":"Hello"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      onDone: mockOnDone,
    } as StreamTextOptions);

    expect(mockOnDone).toHaveBeenCalledTimes(1);
    const completionUpdate =
      mockSetMessages.mock.calls[mockSetMessages.mock.calls.length - 1][0];
    const completed = completionUpdate([
      new AIMessage({
        content: "answer",
        id: "1000001",
        additional_kwargs: { complete: false },
      }),
    ]);
    expect(completed[0].additional_kwargs.complete).toBe(true);
  });

  it("should keep a partial response the user saw when the stream ends without a done chunk", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    mockAddMessage.mockResolvedValue(
      createMockReader(['{"type":"text","content":"Partial"}\n']),
    );

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
    } as StreamTextOptions);

    const lastUpdate =
      mockSetMessages.mock.calls[mockSetMessages.mock.calls.length - 1][0];
    const [message] = lastUpdate([
      new AIMessage({
        content: '{"type":"text","content":"Partial"}\n',
        id: "1000001",
        additional_kwargs: { complete: false },
      }),
    ]);
    expect(message.additional_kwargs.complete).toBe(true);
  });

  it("should not call onDone when stream ends without a done chunk", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const mockOnDone = vi.fn();
    const mockReader = createMockReader([
      '{"type":"text","content":"Hello"}\n',
      // No done chunk — simulates dropped connection.
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
      onDone: mockOnDone,
    } as StreamTextOptions);

    expect(mockOnDone).not.toHaveBeenCalled();
    expect(console.warn).toHaveBeenCalledWith(
      expect.stringContaining("done chunk"),
    );
  });

  it("should not append done chunk to bot message content", async () => {
    const mockReader = createMockReader([
      '{"type":"text","content":"Actual content"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
    } as StreamTextOptions);

    const lastUpdateCall =
      mockSetMessages.mock.calls[mockSetMessages.mock.calls.length - 2][0];
    const updated = lastUpdateCall([
      new AIMessage({ content: "", id: "1000001" }),
    ]);
    expect(updated[0].content).not.toContain('"type":"done"');
    expect(updated[0].content).toContain('"type":"text"');
  });

  it("should append letter chunk to bot message content", async () => {
    const mockReader = createMockReader([
      '{"type":"text","content":"Here is your letter."}\n',
      '{"type":"letter","content":"Dear Landlord,"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
    } as StreamTextOptions);

    const lastUpdateCall =
      mockSetMessages.mock.calls[mockSetMessages.mock.calls.length - 2][0];
    const updated = lastUpdateCall([
      new AIMessage({ content: "", id: "1000001" }),
    ]);
    expect(updated[0].content).toContain(
      '{"type":"letter","content":"Dear Landlord,"}',
    );
  });

  it("should mark the bot message complete for the done chunk line", async () => {
    const mockReader = createMockReader([
      '{"type":"text","content":"Hello"}\n',
      '{"type":"end_of_stream"}\n',
    ]);
    mockAddMessage.mockResolvedValue(mockReader);

    await streamText({
      addMessage: mockAddMessage,
      setMessages: mockSetMessages,
      housingLocation: { city: "portland", state: "or" },
    } as StreamTextOptions);

    // One initial message, one text update, and one completion update.
    expect(mockSetMessages).toHaveBeenCalledTimes(3);
  });
});
