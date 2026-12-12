import React from "react";
import { renderHook, act, waitFor } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { HumanMessage, AIMessage } from "@langchain/core/messages";
import useMessages, { deserializeAiMessage } from "../../hooks/useMessages";

function wrapper({ children }: { children: React.ReactNode }) {
  return React.createElement(
    QueryClientProvider,
    { client: new QueryClient() },
    children,
  );
}

describe("deserializeAiMessage", () => {
  it("extracts text from a text chunk", () => {
    const input = '{"type":"text","content":"Here is the answer."}\n';
    expect(deserializeAiMessage(input)).toBe("Here is the answer.");
  });

  it("drops reasoning chunks", () => {
    const input =
      '{"type":"reasoning","content":"Let me think."}\n{"type":"text","content":"Here is the answer."}\n';
    expect(deserializeAiMessage(input)).toBe("Here is the answer.");
  });

  it("handles mixed text and letter chunks", () => {
    const input =
      '{"type":"text","content":"Here\'s a draft letter."}\n{"type":"letter","content":"Dear Landlord,"}\n';
    expect(deserializeAiMessage(input)).toBe(
      "Here's a draft letter.\nDear Landlord,",
    );
  });

  it("passes through plain-text lines unchanged", () => {
    const input = "What was generated is just an initial template.\n";
    expect(deserializeAiMessage(input)).toBe(
      "What was generated is just an initial template.",
    );
  });
});

describe("useMessages", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts with empty messages when sessionStorage reads are blocked", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });

    const { result } = renderHook(() => useMessages("test_key"), { wrapper });
    expect(result.current.messages).toEqual([]);
  });

  it("loads valid messages from sessionStorage on init", () => {
    const stored = [
      { type: "human", content: "hello", id: "1" },
      { type: "ai", content: "world", id: "2" },
      { type: "ai", content: null, id: "3" },
      "malformed",
    ];
    sessionStorage.setItem("test_key", JSON.stringify(stored));

    const { result } = renderHook(() => useMessages("test_key"), { wrapper });
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[0]).toBeInstanceOf(HumanMessage);
    expect(result.current.messages[1]).toBeInstanceOf(AIMessage);
  });

  it("persists messages to sessionStorage when they change", () => {
    const { result } = renderHook(() => useMessages("test_key"), { wrapper });

    act(() => {
      result.current.setMessages([
        new HumanMessage({ content: "hi", id: "1" }),
      ]);
    });

    const stored = JSON.parse(sessionStorage.getItem("test_key") ?? "[]");
    expect(stored).toEqual([{ type: "human", content: "hi", id: "1" }]);
  });

  it("keeps working and warns when sessionStorage quota is exceeded", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    });
    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { result } = renderHook(() => useMessages("test_key"), { wrapper });

    expect(() => {
      act(() => {
        result.current.setMessages([
          new HumanMessage({ content: "hi", id: "1" }),
        ]);
      });
    }).not.toThrow();
    expect(result.current.messages).toHaveLength(1);
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining("quota exceeded"),
    );
  });

  it("writes only when persistable history changes during streaming", () => {
    const { result } = renderHook(() => useMessages("test_key"), { wrapper });
    const writeSpy = vi.spyOn(Storage.prototype, "setItem");
    const human = new HumanMessage({ content: "hi", id: "1" });
    act(() => result.current.setMessages([human]));
    expect(writeSpy).toHaveBeenCalledTimes(1);
    writeSpy.mockClear();

    for (const content of ["", "partial", "partial answer"]) {
      act(() => {
        result.current.setMessages([
          human,
          new AIMessage({ content, id: "2" }),
          { type: "ui", text: "Still working", id: "status" },
        ]);
      });
    }
    expect(writeSpy).not.toHaveBeenCalled();

    const complete = new AIMessage({
      content: "partial answer",
      id: "2",
      additional_kwargs: { complete: true },
    });
    act(() => result.current.setMessages([human, complete]));
    expect(writeSpy).toHaveBeenCalledTimes(1);
    expect(JSON.parse(sessionStorage.getItem("test_key") ?? "[]")).toEqual([
      { type: "human", content: "hi", id: "1" },
      { type: "ai", content: "partial answer", id: "2" },
    ]);

    act(() => {
      result.current.setMessages([
        new HumanMessage({ content: "edited question", id: "1" }),
        complete,
      ]);
    });
    expect(writeSpy).toHaveBeenCalledTimes(2);
    expect(
      JSON.parse(sessionStorage.getItem("test_key") ?? "[]")[0].content,
    ).toBe("edited question");
  });

  it("clearMessages resets state and removes the sessionStorage entry", () => {
    sessionStorage.setItem(
      "test_key",
      JSON.stringify([{ type: "human", content: "hi", id: "1" }]),
    );
    const { result } = renderHook(() => useMessages("test_key"), { wrapper });

    act(() => {
      result.current.clearMessages();
    });

    expect(result.current.messages).toEqual([]);
    expect(sessionStorage.getItem("test_key")).toBeNull();
  });

  it("clearMessages resets state when sessionStorage removal is blocked", () => {
    const { result } = renderHook(() => useMessages("test_key"), { wrapper });
    act(() => {
      result.current.setMessages([
        new HumanMessage({ content: "hi", id: "1" }),
      ]);
    });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new DOMException("Access denied", "SecurityError");
    });

    expect(() => act(() => result.current.clearMessages())).not.toThrow();
    expect(result.current.messages).toEqual([]);
  });

  it.each(["unmount", "clearMessages", "a new request"])(
    "aborts an in-flight request on %s",
    async (trigger) => {
      const fetchSpy = vi
        .spyOn(globalThis, "fetch")
        .mockReturnValue(new Promise<Response>(() => {}));
      const { result, unmount } = renderHook(() => useMessages("test_key"), {
        wrapper,
      });

      act(() => {
        void result.current.addMessage({ city: "portland", state: "or" });
      });
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
      const signal = fetchSpy.mock.calls[0][1]?.signal;
      expect(signal?.aborted).toBe(false);

      if (trigger === "unmount") unmount();
      else if (trigger === "clearMessages")
        act(() => result.current.clearMessages());
      else
        act(() => {
          void result.current.addMessage({ city: "portland", state: "or" });
        });

      await waitFor(() => expect(signal?.aborted).toBe(true));
    },
  );

  it("clearMessages removes every stored chat and letter history", () => {
    const history = JSON.stringify([{ type: "human", content: "hi", id: "1" }]);
    sessionStorage.setItem("chat_messages", history);
    sessionStorage.setItem("letter_messages:portland,", history);
    sessionStorage.setItem("letter_messages:eugene,org", history);
    sessionStorage.setItem("device_privacy", "private");
    const { result } = renderHook(
      () => useMessages("letter_messages:portland,"),
      { wrapper },
    );

    act(() => result.current.clearMessages());

    expect(Object.keys(sessionStorage)).toEqual(["device_privacy"]);
  });
});
