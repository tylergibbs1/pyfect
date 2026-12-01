"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
AI providers, `Chat` and MCP.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "ai/openrouter/test/OpenRouterLanguageModel.test.ts": (
        "retains the serving provider when the final usage chunk omits it",
    ),
    "effect/test/ai/McpClient.test.ts": (
        "should combine cache hints across paginated modern tool lists",
        "should connect and call tools on 2025-03-26 and 2025-06-18",
        "should omit the cache hint when the server or protocol provides none",
        "should pause and continue a 2026-07-28 tool call while keeping prompts unsupported",
        "should refuse input capabilities and continuation fields on 2025-11-25",
    ),
    "effect/test/ai/McpServer/McpServer.test.ts": (
        "records target telemetry only for registered tools, prompts, and static resources",
    ),
}
