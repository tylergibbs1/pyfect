"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
observability, child processes, file system helpers, the CLI, workers and the scheduler.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/FiberDiagnostics.test.ts": (
        "snapshot and stats report live fibers by state",
        "unjoinedDefects reports unawaited defects, skips awaited ones, and filters with except",
        "settle waits for a fiber that is still finishing",
        "watch calls onStall once per quiet period and again after progress",
    ),
    "effect/test/FileSystem.test-utils.ts": (
        "remove deletes empty directories, requires recursive for non-empty ones and force for missing paths",  # noqa: E501
        "copy duplicates directory trees with relative symlinks and replaces files when overwrite is true",  # noqa: E501
        "glob drops paths a `!` pattern excludes",
        "glob applies dot per rule and lists every path for an empty filter",
        "glob restricts a selection without the restriction adding paths",
        "glob converts an iterable input once per call",
        "glob returns absolute paths for an absolute pattern, whatever the root",
        "glob returns paths relative to an absolute root, without the root itself",
        "glob resolves .. segments in root",
        "glob filter evaluates directory rules against the entry's own type",
        "glob dies on a UNC path, a .. segment or an escaped separator",
        "glob filter reaches inclusions below inherited exclusions, with or without hints",
    ),
    "effect/test/IgnoreFile.test.ts": (
        "documented deviations",
        "moby/patternmatcher fixtures",
        "fails where the reference rejects the pattern or leaks regexp syntax",
        "trims whitespace in linear time",
        "matches repeated wildcards in linear time",
        "rejects a scope with empty, . or .. segments",
    ),
    "effect/test/Metric.test.ts": (
        "update, modify, value and remove use the context of each run",
        "reports a modify that throws as a defect",
        "resolves the series of each wrapper when wrappers alternate",
        "updates only the metric it is called on",
        "labels a series with the attribute values it reads",
        "reads are not changed by later updates",
    ),
    "effect/test/PathFilter.test.ts": (
        "later rules win and concat appends",
        "accepts rules wherever an input filter is expected",
        "keeps the subtree semantics of each format",
        "applies a scoped inclusion below an inherited exclusion",
        "matches string patterns as Glob, with dot files and directoryOnly",
        "dies on .. paths, bad scopes and non-relative patterns",
        "decides unmatched paths with the filter's default",
        "reads strings as include patterns, or exclude patterns after `!`",
        "concat appends rules of filters with the same default",
        "restrict keeps paths both operands keep",
    ),
    "effect/test/Scheduler.test.ts": (
        "yields through scheduler.postTask and cancels a run made redundant by flush",
        "yields through MessageChannel in browsers without scheduler.postTask",
        "falls back to a cancellable setTimeout (%o)",
        "rethrows a task error from a timer, so it is reported as uncaught",
    ),
    "effect/test/TestTerminal.test.ts": (
        "readLine returns scripted lines, then the partial line, then quits",
        "open input waits for more input until endInput",
        "input left unread by a closed reader goes to the next waiting reader",
    ),
    "effect/test/cli/Param.test.ts": (
        "reports rejected values for the selected alternative flag",
        "orElse and orElseResult keep the primary error when the alternate is absent",
    ),
    "effect/test/cli/Prompt.test.ts": (
        "preserves an empty string delimiter",
        "fails with QuitError when scripted input runs out",
    ),
    "effect/test/cli/completions/completions.test.ts": (
        "--completions offers the active CliConfig.builtIns on every command",
        "offers a global flag spelling only where the parser resolves it to that flag",
    ),
    "effect/test/observability/OtlpConfig.test.ts": (
        "does not install exporters when only the endpoint is set",
    ),
    "effect/test/observability/OtlpTracer.test.ts": (
        "samples by the last 56 bits of the trace ID",
        "keeps trace IDs that are not hex unless the ratio is 0",
        "keeps the parent's decision by default",
        "follows OTEL_TRACES_SAMPLER and OTEL_TRACES_SAMPLER_ARG",
        "fails on an unsupported OTEL_TRACES_SAMPLER or OTEL_TRACES_SAMPLER_ARG",
    ),
    "effect/test/process/ChildProcessSpawnerTest.ts": (
        "should keep output when spawn is passed as a callback",
        "should not block on large unforwarded output from earlier stages",
        "should feed an unforwarded output sink after the forwarded output ends",
        "should drain an unforwarded output after its sink stops",
        "should fail the pipeline when an unforwarded output sink fails after the last stage exits",
        "should report a sink defect without waiting for other sinks",
        "should keep a settled pipeline status when an earlier stage fails later",
        "should not block on large unforwarded fds from an earlier stage",
        "returns Exited for a normal exit",
        "routes stdout, stderr, and additionalFds directly to inherited file descriptors",
        "fails with BadArgument for invalid numeric file descriptors",
        "fails with a typed PlatformError for an unopened file descriptor",
    ),
    "effect/test/workers/Worker.test.ts": ("run discards messages buffered for a failed run",),
    "opentelemetry/test/OtelTracer.test.ts": (
        "honors sampled: false and delegates default spans to $name",
        "reuses the OpenTelemetry context within a span until the active context changes",
    ),
    "opentelemetry/test/WebSdk.test.ts": ("exports spans with the configured service resource",),
    "platform/node-shared/test/NodeChildProcessSpawner.test.ts": (
        "keeps a proxy process whose reply waits behind a blocked event loop",
        "rejects numeric file descriptors with BadArgument",
    ),
}
