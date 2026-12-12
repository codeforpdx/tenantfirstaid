import { AIMessage } from "@langchain/core/messages";
import type { Location } from "../../../types/models";
import type { ChatMessage } from "../../../shared/types/messages";
import { deserializeAiMessage } from "../../../hooks/useMessages";

function isWholeJsonLine(line: string): boolean {
  try {
    JSON.parse(line);
    return true;
  } catch {
    return false;
  }
}

/**
 * Options for streaming AI responses into the chat message list.
 */
export interface StreamTextOptions {
  addMessage: (
    args: Location,
  ) => Promise<ReadableStreamDefaultReader<Uint8Array> | undefined>;
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  housingLocation: Location;
  setIsLoading?: React.Dispatch<React.SetStateAction<boolean>>;
  onDone?: () => void;
  /** Save a reply cut off mid-stream as complete. Defaults to true. */
  savePartialOnDrop?: boolean;
}

/**
 * Streams text from the AI model and updates messages in real-time.
 *
 * Calls `onDone` when the backend sends a done chunk, indicating clean
 * completion. If the stream closes without a done chunk, a warning is logged
 * to indicate a possible dropped connection.
 */
async function streamText({
  addMessage,
  setMessages,
  housingLocation,
  setIsLoading,
  onDone,
  savePartialOnDrop = true,
}: StreamTextOptions): Promise<void> {
  const botMessageId = (Date.now() + 1).toString();

  setIsLoading?.(true);

  // Add empty bot message immediately so "Typing..." appears before the API responds.
  setMessages((prev) => [
    ...prev,
    new AIMessage({ content: "", id: botMessageId }),
  ]);

  // Replacing in place is a no-op if the conversation was cleared meanwhile.
  const replaceBot = (msg: ChatMessage) =>
    setMessages((prev) =>
      prev.map((item) => (item.id === botMessageId ? msg : item)),
    );
  const setBotError = () =>
    replaceBot({
      type: "ui",
      text: "Sorry, I encountered an error. Please try again.",
      id: botMessageId,
    });

  try {
    const reader = await addMessage(housingLocation);
    if (!reader) {
      console.error("Stream reader is unavailable");
      setBotError();
      return;
    }
    const decoder = new TextDecoder();
    let buffer = "";
    let fullText = "";
    let receivedDone = false;

    const markBotMessageComplete = () =>
      replaceBot(
        new AIMessage({
          content: fullText,
          id: botMessageId,
          additional_kwargs: { complete: true },
        }),
      );

    const processLines = (lines: string[]) => {
      lines
        .filter((line) => line.trim() !== "")
        .forEach((processedText) => {
          try {
            const parsed = JSON.parse(processedText) as { type?: string };
            if (parsed.type === "end_of_stream") {
              receivedDone = true;
              markBotMessageComplete();
              onDone?.();
              return;
            }
          } catch {
            // Not JSON — fall through and append as-is.
          }
          fullText += processedText + "\n";
          replaceBot(new AIMessage({ content: fullText, id: botMessageId }));
        });
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        // A dropped connection can cut the last line mid-JSON: keep it only if whole.
        if (isWholeJsonLine(buffer)) processLines([buffer]);
        if (!receivedDone) {
          console.warn(
            "Stream ended without a done chunk — possible dropped connection",
          );
          // Keep any answer the user already saw in saved history.
          if (savePartialOnDrop && deserializeAiMessage(fullText).trim()) {
            markBotMessageComplete();
          }
        }
        return;
      }
      buffer += decoder.decode(value, { stream: true });

      const lines = buffer.split("\n");
      buffer = lines.pop() || "";

      processLines(lines);
    }
  } catch (error) {
    // Cancelled on purpose (Clear or leaving the page): nothing to report.
    if (
      typeof error === "object" &&
      error !== null &&
      "name" in error &&
      error.name === "AbortError"
    ) {
      return;
    }
    console.error("Error:", error);
    setBotError();
  } finally {
    setIsLoading?.(false);
  }
}

export { streamText };
