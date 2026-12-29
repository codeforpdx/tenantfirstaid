"""LangChain-based chat manager for tenant legal advice.

This module provides the web application's chat interface, wrapping the shared
agent graph with per-session location context and streaming support.
"""

import logging
import time
from typing import Any, Dict, Generator, List, Optional, cast

import httpcore
import httpx
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    ContentBlock,
    NonStandardContentBlock,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from .graph import create_graph, prepare_system_prompt
from .location import OregonCity, UsaState


class LangChainChatManager:
    """Per-session wrapper around the shared agent graph, with streaming.

    On first use it builds a location-aware agent via
    :func:`~tenantfirstaid.graph.create_graph`, baking the user's city/state into
    the system prompt. ``generate_streaming_response`` then streams the agent in
    ``["updates", "custom"]`` mode, yielding raw LangChain content blocks that
    :class:`~tenantfirstaid.chat.ChatView` classifies into typed response chunks.
    A reset connection is retried up to twice, but never after output has begun,
    so the client never receives duplicated content.
    """

    logger: logging.Logger
    """Logger instance for debugging agent operations."""
    agent: Optional[CompiledStateGraph] = None
    """Lazily-initialized compiled LangGraph agent."""

    def __init__(self) -> None:
        """Initialize the LangChain chat manager.

        Sets up logger and initializes agent/system_prompt to None, which are
        lazily initialized on first streaming response.
        """

        self.logger = logging.getLogger(__name__)

        self.agent = None
        self.system_prompt: Optional[SystemMessage] = None

    def __create_agent_for_session(
        self, city: Optional[OregonCity], state: UsaState, thread_id: Optional[str]
    ) -> CompiledStateGraph:
        """Create an agent instance configured for the user's location.

        Args:
            city: User's [city](`~location.OregonCity`) (optional, e.g., "portland").
            state: User's [state](`~location.UsaState`) (e.g., "or").
            thread_id: Optional thread ID for multi-turn conversation persistence.

        Returns:
            Compiled LangGraph agent configured with tools and location-aware system prompt.
        """

        self.system_prompt = prepare_system_prompt(city, state)

        return create_graph(
            system_prompt=self.system_prompt,
        )

    def generate_response(
        self,
        messages: list[AnyMessage],
        city: Optional[OregonCity],
        state: UsaState,
        thread_id: Optional[str],
    ):
        """Not yet implemented: non-streaming response generation.

        This placeholder exists for future support of non-streaming chat responses.
        Currently, the chat API only supports streaming via generate_streaming_response.

        Args:
            messages: Chat message history.
            city: User's [city](`~location.OregonCity`).
            state: User's [state](`~location.UsaState`).
            thread_id: Optional thread ID for conversation persistence.

        Raises:
            NotImplementedError: Always.
        """
        if self.agent is None:
            self.agent = self.__create_agent_for_session(city, state, thread_id)

        raise NotImplementedError

    _MAX_STREAM_RETRIES: int = 2
    """Maximum retry attempts for streaming on transient connection errors."""
    _RETRY_DELAY_SECONDS: float = 2.0
    """Delay in seconds between stream retry attempts."""

    def generate_streaming_response(
        self,
        messages: List[AnyMessage | Dict[str, Any]],
        city: Optional[OregonCity],
        state: UsaState,
        thread_id: Optional[str],
    ) -> Generator[ContentBlock, Any, None]:
        """Generate streaming response using LangChain agent.

        Args:
            messages: List of message dictionaries with 'role' and 'content' keys
                      where role is one of 'human', 'user', 'ai', 'assistant',
                      'function', 'tool', 'system', or 'developer'.
            city: User's [city](`~location.OregonCity`).
            state: User's [state](`~location.UsaState`).
            thread_id: Optional thread ID for conversation persistence.

        Yields:
            Response chunks as they are generated.
        """

        if self.agent is None:
            self.agent = self.__create_agent_for_session(city, state, thread_id)

        if thread_id is not None:
            config: RunnableConfig = RunnableConfig(
                configurable={"thread_id": thread_id}
            )
        else:
            config = RunnableConfig()

        # Snapshot so retries start from a clean message state.
        messages_at_start = list(messages)

        for attempt in range(self._MAX_STREAM_RETRIES + 1):
            if attempt > 0:
                messages.clear()
                messages.extend(messages_at_start)
                self.logger.warning(
                    "Retrying stream after connection reset "
                    f"(attempt {attempt + 1}/{self._MAX_STREAM_RETRIES + 1})"
                )
                time.sleep(self._RETRY_DELAY_SECONDS)
            try:
                yielded_any = False
                for chunk in self.__stream_once(messages, city, state, config):
                    yielded_any = True
                    yield chunk
                return
            except (httpcore.ReadError, httpx.ReadError, ConnectionError):
                # Don't retry after partial output — the client would receive duplicates.
                if attempt >= self._MAX_STREAM_RETRIES or yielded_any:
                    raise

    def __stream_once(
        self,
        messages: List[AnyMessage | Dict[str, Any]],
        city: Optional[OregonCity],
        state: UsaState,
        config: RunnableConfig,
    ) -> Generator[ContentBlock, Any, None]:
        """Stream agent output for a single attempt without retry logic.

        Processes the agent stream in ``["updates", "custom"]`` mode and yields
        parsed content blocks, converting tool outputs to appropriate response types.
        Internal helper used by generate_streaming_response to handle single-attempt
        streaming with retries handled at the higher level.

        Args:
            messages: Chat message history.
            city: User's [city](`~location.OregonCity`).
            state: User's [state](`~location.UsaState`).
            config: LangGraph runtime configuration (e.g., thread_id).

        Yields:
            Parsed content blocks (text, reasoning, tool calls, etc.).

        Raises:
            Connection errors (not caught; retry logic is in the caller).
        """
        assert self.agent is not None
        # Stream the agent response.
        for mode, chunk in self.agent.stream(
            input={
                "messages": messages,
                "city": city,
                "state": state,
            },
            stream_mode=["updates", "custom"],
            config=config,
        ):
            # Custom chunks are emitted directly by tools (e.g. generate_letter).
            if mode == "custom":
                self.logger.debug(
                    f"Received custom chunk from tool: {cast(Dict[str, Any], chunk).get('type')}"
                )
                yield NonStandardContentBlock(
                    type="non_standard", value=cast(Dict[str, Any], chunk)
                )
                continue

            # outer dict key changes with internal messages (Model, Tool, ...)
            chunk = cast(Dict[str, Any], chunk)
            if not chunk:
                continue
            chunk_k = next(iter(chunk))

            # TODO: refactor this match/yield into a function
            # Specialize handling/printing based on each message class/type
            for m in chunk[chunk_k]["messages"]:
                # Extend caller's list so tool messages are included in the agent's running context.
                messages.append(m)

                match m:
                    # Messages sent by the Model
                    case AIMessage():
                        for b in m.content_blocks:
                            match b["type"]:
                                # text responses from the Model
                                case "text":
                                    self.logger.debug(b)
                                    yield b
                                # reasoning steps (aka "thoughts") from the Model
                                case "reasoning":
                                    if "reasoning" in b:
                                        self.logger.debug(b)
                                        yield b
                                case "tool_call" | "server_tool_call":
                                    # Arguments and results can hold what the user
                                    # typed, so they are only logged at DEBUG.
                                    self.logger.info("Tool call: %s", b.get("name"))
                                    self.logger.debug(b)

                    # Messages sent back by a tool
                    case ToolMessage():
                        for b in m.content_blocks:
                            match b["type"]:
                                case "text":
                                    self.logger.info(
                                        "Tool result: %d characters", len(b["text"])
                                    )
                                    self.logger.debug(b["text"])
                                case "invalid_tool_call":
                                    self.logger.error(
                                        "Invalid tool call: %s", b.get("name")
                                    )
                                    self.logger.debug(b)
                                case _:
                                    self.logger.debug(f"ToolMessage: {m}")

                    # Fall-through case
                    case _:
                        self.logger.debug(f"{type(m)}: {m}")
