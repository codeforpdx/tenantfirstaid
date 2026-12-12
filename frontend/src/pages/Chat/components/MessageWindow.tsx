import { useEffect, useRef, useState } from "react";
import type { ChatMessage } from "../../../shared/types/messages";
import type { Location } from "../../../types/models";
import InputField from "./InputField";
import MessageContent from "./MessageContent";
import ExportMessagesButton from "./ExportMessagesButton";
import InitializationForm from "./InitializationForm";
import MessageAvatar from "./MessageAvatar";
import FeedbackModal from "./FeedbackModal";
import DeviceTypeControl from "../../../shared/components/DeviceTypeControl";
import clsx from "clsx";
import useHousingContext from "../../../hooks/useHousingContext";

type MessageWindowMode = "chat" | "letter";

interface Props {
  mode: MessageWindowMode;
  messages: ChatMessage[];
  addMessage: (
    args: Location,
  ) => Promise<ReadableStreamDefaultReader<Uint8Array> | undefined>;
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  isOngoing: boolean;
  clearMessages: () => void;
}

/**
 * Main chat view that displays the message list, input field, and action buttons.
 * Shows the initialization form when no messages exist.
 */
export default function MessageWindow({
  mode,
  messages,
  addMessage,
  setMessages,
  isOngoing,
  clearMessages,
}: Props) {
  const [isLoading, setIsLoading] = useState(false);
  const [inputValue, setInputValue] = useState("");
  const [openFeedback, setOpenFeedback] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const messagesRef = useRef<HTMLDivElement | null>(null);
  const { handleFormReset } = useHousingContext();

  // Hide the letter prompt and its response, which is absent if generation failed.
  const letterPageHiddenMessages = messages[1]?.type === "human" ? 1 : 2;
  const displayedMessages =
    mode === "letter" ? messages.slice(letterPageHiddenMessages) : messages;

  const handleClearSession = () => {
    handleFormReset();
    clearMessages();
  };

  useEffect(() => {
    const messagesElement = messagesRef.current;
    if (messagesElement) {
      messagesElement.scrollTo({
        top: messagesElement.scrollHeight,
        behavior: "smooth",
      });
      setTimeout(() => {
        inputRef.current?.focus();
      }, 500);
    }
  }, [messages]);

  return (
    <>
      <div
        className={clsx(isOngoing && "flex-1 min-h-0 overflow-y-scroll")}
        ref={messagesRef}
      >
        <div className="mx-auto max-w-[700px]">
          {isOngoing ? (
            <div className="flex flex-col gap-4 relative">
              {displayedMessages.map((message) => {
                return (
                  <div
                    className={clsx(
                      "flex w-full gap-2 items-start",
                      message.type === "human"
                        ? "justify-end"
                        : "justify-start",
                    )}
                    key={message.id}
                  >
                    {message.type !== "human" && (
                      <MessageAvatar type={message.type} />
                    )}
                    <div
                      className={clsx(
                        "message-bubble px-3.5 py-2 rounded-xl max-w-[85%] lg:max-w-[80%]",
                        message.type === "ai" && "bg-slate-200",
                        message.type === "human" && "bg-green-dark text-white",
                        message.type === "ui" && "bg-slate-200",
                      )}
                    >
                      <MessageContent message={message} />
                    </div>
                    {message.type === "human" && (
                      <MessageAvatar type={message.type} />
                    )}
                  </div>
                );
              })}
            </div>
          ) : null}
        </div>
      </div>
      {openFeedback && (
        <FeedbackModal messages={messages} setOpenFeedback={setOpenFeedback} />
      )}
      <div className={clsx(!isOngoing && "lg:my-auto")}>
        {messages.length > 0 ? (
          <>
            <InputField
              addMessage={addMessage}
              setMessages={setMessages}
              isLoading={isLoading}
              setIsLoading={setIsLoading}
              inputRef={inputRef}
              value={inputValue}
              onChange={(e) => setInputValue(e.target.value)}
            />
            <div className="flex justify-center gap-4 mt-4">
              <button
                className={`
                  text-sm sm:text-base text-red-dark
                  border border-red-medium hover:border-red-dark
                  hover:bg-red-light disabled:opacity-50`}
                onClick={handleClearSession}
                disabled={isLoading}
                aria-label={`clear ${mode}`}
                title={mode === "chat" ? "Clear Chat" : "Clear Letter"}
              >
                Clear
              </button>
              <ExportMessagesButton messages={messages} />
              <button
                className={`
                  text-sm sm:text-base
                  border border-gray-medium hover:border-gray-dark
                  hover:bg-gray-light opacity-70`}
                onClick={() => {
                  setOpenFeedback(true);
                }}
              >
                Feedback
              </button>
            </div>
          </>
        ) : mode === "chat" ? (
          <InitializationForm
            addMessage={addMessage}
            setMessages={setMessages}
          />
        ) : null}
        <DeviceTypeControl />
      </div>
    </>
  );
}
