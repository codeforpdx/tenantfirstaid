import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { Location } from "../types/models";
import type { ChatMessage, UiMessage } from "../shared/types/messages";
import {
  readStorage,
  removeSessionStorage,
  removeSessionStorageByPrefix,
  writeStorage,
} from "../shared/utils/storage";
import { AIMessage, HumanMessage } from "@langchain/core/messages";

export const CHAT_MESSAGES_STORAGE_KEY = "chat_messages";
export const LETTER_MESSAGES_STORAGE_PREFIX = "letter_messages:";

type StoredMessage = {
  type: "human" | "ai";
  content: string;
  id: string;
};

// Only complete AI messages are stored, so restored ones are complete.
function loadFromStorage(key: string): ChatMessage[] {
  try {
    const raw = readStorage(key, "sessionStorage");
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (msg): msg is StoredMessage =>
          typeof msg === "object" &&
          msg !== null &&
          (msg.type === "human" || msg.type === "ai") &&
          typeof msg.content === "string" &&
          typeof msg.id === "string",
      )
      .map((msg) =>
        msg.type === "human"
          ? new HumanMessage({ content: msg.content, id: msg.id })
          : new AIMessage({
              content: msg.content,
              id: msg.id,
              additional_kwargs: { complete: true },
            }),
      );
  } catch {
    return [];
  }
}

/**
 * Converts a stored AI message (JSONL chunks) back to plain text for backend
 * history.
 */
export function deserializeAiMessage(text: string): string {
  return text
    .split("\n")
    .filter(Boolean)
    .flatMap((line) => {
      try {
        const chunk = JSON.parse(line);
        if (["text", "letter"].includes(chunk.type)) return [chunk.content];
        return [];
      } catch {
        return [line]; // plain text
      }
    })
    .join("\n");
}

/**
 * Appends a UI notice when a restored conversation ends unanswered.
 */
function appendInterruptedNotice(messages: ChatMessage[]): ChatMessage[] {
  const lastMessage = messages[messages.length - 1];
  if (lastMessage?.type !== "human") return messages;
  return [
    ...messages,
    {
      type: "ui",
      text: "The response was interrupted. Please send your message again.",
      id: `interrupted-response:${lastMessage.id}`,
    },
  ];
}

async function addNewMessage(
  messages: ChatMessage[],
  { city, state }: Location,
  signal: AbortSignal,
) {
  const serializedMsg = messages.map((msg) => ({
    role: msg.type,
    content: msg.type === "ai" ? deserializeAiMessage(msg.text) : msg.text,
    id: msg.id,
  }));
  const response = await fetch("/api/query", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify({ messages: serializedMsg, city, state }),
    signal,
  });
  return response.body?.getReader();
}

/**
 * Hook for managing chat messages and sending queries to the backend.
 * Provides message state, a setter, and a mutation for posting new messages.
 * When a storageKey is given, messages persist to sessionStorage so a page
 * refresh restores the conversation. Remount the caller to change the key.
 */
export default function useMessages(storageKey?: string) {
  const [messages, setMessages] = useState<ChatMessage[]>(() =>
    storageKey ? appendInterruptedNotice(loadFromStorage(storageKey)) : [],
  );
  const lastPersistedRef = useRef<ChatMessage[] | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => abortControllerRef.current?.abort(), []);

  useEffect(() => {
    if (!storageKey) return;
    const persistable = messages.filter(
      (msg): msg is Exclude<ChatMessage, UiMessage> =>
        msg.type !== "ui" &&
        msg.text.trim() !== "" &&
        Boolean(msg.id) &&
        (msg.type !== "ai" || msg.additional_kwargs.complete === true),
    );
    const prev = lastPersistedRef.current;
    if (
      prev &&
      prev.length === persistable.length &&
      persistable.every((msg, i) => msg === prev[i])
    ) {
      return;
    }
    lastPersistedRef.current = persistable;
    if (persistable.length === 0) {
      removeSessionStorage(storageKey);
      return;
    }
    writeStorage(
      storageKey,
      JSON.stringify(
        persistable.map(({ type, text, id }) => ({ type, content: text, id })),
      ),
      "sessionStorage",
    );
  }, [messages, storageKey]);

  const addMessage = useMutation({
    mutationFn: async ({ city, state }: Location) => {
      // Exclude UI-only messages and empty placeholders from backend history.
      const filteredMessages = messages.filter(
        (msg): msg is Exclude<ChatMessage, UiMessage> =>
          msg.type !== "ui" && msg.text.trim() !== "",
      );
      abortControllerRef.current?.abort();
      const controller = new AbortController();
      abortControllerRef.current = controller;
      return await addNewMessage(
        filteredMessages,
        { city, state },
        controller.signal,
      );
    },
  });

  function clearMessages() {
    abortControllerRef.current?.abort();
    removeSessionStorageByPrefix(
      CHAT_MESSAGES_STORAGE_KEY,
      LETTER_MESSAGES_STORAGE_PREFIX,
    );
    setMessages([]);
  }

  return {
    messages,
    setMessages,
    addMessage: addMessage.mutateAsync,
    clearMessages,
  };
}
