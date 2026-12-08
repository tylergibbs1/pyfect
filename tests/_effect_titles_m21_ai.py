"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
AI providers, transcription models, tools, MCP and chat.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "ai/anthropic/test/AnthropicLanguageModel.test.ts": (
        "exposes refusal stop details on the finish part",
    ),
    "ai/openai-compat/test/OpenAiLanguageModel.test.ts": (
        "maps cache-write token usage",
        "keeps streamed text and service tier when a chunk has null service_tier",
    ),
    "ai/openai/test/OpenAiTranscriptionModel.test.ts": (
        "posts $mediaType as multipart form data and maps the response",
        "fails for a recording given as a URL",
        "runs a realtime transcription session",
        "fails with a retryable error when the connection drops",
        "fails for an audio format the session cannot take",
        "waits for a turn announced after the clear is acknowledged",
        "fails when the closing commit is rejected",
        "fails at the flush deadline while the session keeps sending without a final",
    ),
    "ai/openrouter/test/OpenRouterTranscriptionModel.test.ts": (
        "posts $mediaType as JSON and maps the response",
        "passes a URL on for the provider to download",
    ),
    "chat/slack/test/SlackChat.test.ts": (
        "withPostOptions sends metadata, author, and extra blocks on post and edit",
        "refuses more than 50 blocks with TooLarge before calling Slack",
        "fetchMessage and history read back the metadata the app stamped",
        "findPosts reads one page and keeps the app's own posts with the whole stamp",
        "falls back from native streaming with metadata, and sends author on chat.startStream",
    ),
    "chat/slack/test/normalize.test.ts": (
        "a bot_message's author is its bot_id, or the bot user when bot_id is its own",
    ),
    "effect/test/ai/McpSchema.test.ts": (
        "should preserve November elicitation enum forms and option metadata",
    ),
    "effect/test/ai/McpServer/LayerHttpRequestScoped.test.ts": (
        "lists and calls caller-specific tools from a tool source across overlapping requests",
    ),
    "effect/test/ai/McpServer/McpConformance/ToolsTest.ts": (
        "should list a non-object output schema except for string results",
        "should return primitive structured content except for string results",
    ),
    "effect/test/ai/McpServer/McpServer.test.ts": (
        "omits outputSchema on 2026-07-28 for absent results while preserving null and structured schemas",  # noqa: E501
        "returns a generic message for undeclared AiError failures from \u0000",
        "evicts the least recently used idle HTTP session when maxSessions is reached",
        "keeps an HTTP session with an in-flight stream alive past maxSessions until the stream completes",  # noqa: E501
        "validates maxSessions and accepts unbounded",
        "protects a newly initialized HTTP session until its initialize response completes",
        "does not pin a legacy HTTP session from a stateless subscription carrying its session header",  # noqa: E501
        "should skip blank lines, answer malformed and invalid lines with errors and initialize from the same chunk",  # noqa: E501
        "should route a client's elicitation result to the pending tool call",
        "should interrupt active tool handlers and exit without remote cancellation when stdin ends with onStdinEnd interrupt",  # noqa: E501
        "should finalize interrupted tool handlers without replying when the server is interrupted",
        "applies static precedence, owns routing, and per-request listing",
        "advertises tools capability, runs middleware and allowlist visibility, and maps errors",
        "wrapped services share server state and intercept tool sources",
    ),
    "effect/test/ai/McpServer/McpTest.test.ts": (
        "pauses and resumes a 2026-07-28 tool call that requires input",
        "pauses and resumes a 2026-07-28 prompt that requires input",
    ),
    "effect/test/ai/McpServer/ProtocolAdapters.test.ts": (
        "should request input and resume when a toolkit handler fails with InputRequired",
        "should reject a toolkit input request when the client omits its capability",
        "should keep an undeclared InputRequired-tagged failure as an error result",
        "should project old tool input schemas",
    ),
    "effect/test/ai/McpServer/v2026_07_28.test.ts": (
        "should preserve elicitation schema extensions and reject malformed enum fields",
    ),
    "effect/test/ai/Tool.test.ts": (
        "overrides final modelOutput with the last call without affecting encoding or preliminary results",  # noqa: E501
        "ignores modelOutput on failure and falls back per call when unset",
    ),
    "effect/test/ai/TranscriptionModel.test.ts": (
        "transcribe defaults usage and metadata",
        "transcribeLive fails when the provider only transcribes recordings",
        "resends the audio received since the last final segment",
        "sliding keeps a trailing partial frame when the buffer holds less than one frame",
        "waits for a provider that has stopped taking audio",
        "error fails when the buffer is full",
        "does not restore the reconnect budget once the audio has ended",
    ),
}
