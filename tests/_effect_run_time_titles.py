"""The Effect tests whose titles are computed at run time, so no title guard sees them.

``_effect_test_calls.registrations`` reads every test an Effect file registers; one whose title
it can't spell from literals (``it(name, ...)`` in a loop over a table of cases) has no titles,
and its file's table of cases stays out of the title and body guards. ``test_effect_titles.py``
fails when the checkout's run-time-titled tests differ from this list, so a call shape the scanner
misreads shows up here instead of silently hiding titles, and so does a new table upstream: read
each new entry and decide whether the scanner should spell its title before adding it.

Each file maps to the title argument of each such test, in source order. Three are calls of
a local function named ``test``, not tests (PubSub, NativeHttpClient, FakeFabric).
"""

from __future__ import annotations

RUN_TIME_TITLES: dict[str, tuple[str, ...]] = {
    "ai/anthropic/test/AnthropicLanguageModel.test.ts": ("testCase.name", "name"),
    "ai/openai/test/OpenAiLanguageModel.test.ts": ("name",),
    "ai/openrouter/test/OpenRouterDecisionModel.test.ts": ("name",),
    "chat/discord/test/conformance.test.ts": ("name",),
    "chat/discord/test/live.test.ts": ("name",),
    "chat/discord/test/normalize.test.ts": ("prefix",),
    "chat/slack/test/conformance.test.ts": ("name",),
    "chat/slack/test/live.test.ts": ("name",),
    "chat/teams/test/conformance.test.ts": ("name",),
    "chat/telegram/test/conformance.test.ts": ("name",),
    "chat/telegram/test/live.test.ts": ("name",),
    "chat/whatsapp/test/conformance.test.ts": ("name",),
    "effect/test/IgnoreFile.test.ts": ("label", "label"),
    "effect/test/JsonSchema.test.ts": ("name",),
    "effect/test/PubSub.test.ts": ("Effect.provideService(Scheduler.MaxOpsBeforeYield, ops)",),
    "effect/test/arbitrary/Arbitrary.test.ts": ("name",),
    "effect/test/chat/ChatTest.test.ts": ("rule", "rule"),
    "effect/test/http/HttpRouter.test.ts": ("name",),
    "effect/test/protobuf/ProtobufDescriptor.test.ts": ("name",),
    "effect/test/protobuf/ProtobufMessage.test.ts": ("name", "name", "name", "name", "name"),
    "effect/test/schema/representation/codegen.test.ts": ("name", "name"),
    "effect/test/schema/representation/fromJsonSchemaDocument.test.ts": ("keyword",),
    "effect/test/schema/representation/toJsonSchemaDocument.test.ts": ("tag",),
    "effect/test/schema/representation/toRepresentation.test.ts": ("tag",),
    "effect/test/schema/toJsonSchemaDocument.test.ts": ("name",),
    "effect/test/ui/Slots.test.ts": ("where", "mistake"),
    "effect/test/ui/html/HtmlServer.test.ts": ("name",),
    "platform/bun/test/BunClusterHttp.test.ts": ("name",),
    "sql/mssql/test/Binary.test.ts": ("name",),
    "sql/pg/test/PgTypes.test.ts": ("name",),
    "tools/openapi-generator/test/OpenApiGenerator.test.ts": ("name",),
    "ui/native/test/NativeHttpClient.test.ts": ("yield* HttpClient.HttpClient",),
    "ui/native/test/utils/FakeFabric.ts": ("n",),
    "vitest/test/layer-concurrency.test.ts": ("name",),
}

NOT_TEST_MEMBERS: frozenset[str] = frozenset()
"""Member chains of ``it`` in Effect's tests that are not vitest's API: a local named ``it``
(an iterator's ``it.next()``). Empty at Effect 4.2.1; an unknown member could be a new vitest
modifier that ``registrations`` would take for no test, so each one is reviewed here."""
