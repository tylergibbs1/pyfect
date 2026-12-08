"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
AI providers, transcription models, tools, MCP and chat.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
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
    "effect/test/ai/McpServer/LayerHttpRequestScoped.test.ts": (
        "lists and calls caller-specific tools from a tool source across overlapping requests",
    ),
    "effect/test/ai/McpServer/McpServer.test.ts": (
        "applies static precedence, owns routing, and per-request listing",
        "advertises tools capability, runs middleware and allowlist visibility, and maps errors",
        "wrapped services share server state and intercept tool sources",
    ),
}
