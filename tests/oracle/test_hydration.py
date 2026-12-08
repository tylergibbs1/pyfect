"""Ports of Effect's ``test/reactivity/Hydration.test.ts``, every title.

The tests run on ``FakeTimers``: ``flush()`` is ``await
Effect.runPromise(Effect.yieldNow)``. Effect's ``resultPromise`` is
``result_deferred``; ``encodeInitialAs: "promise"`` is
``encode_initial_as="deferred"``; ``Promise.withResolvers`` is a
``Deferred`` settled with ``done_unsafe``. pyfect's ``Success`` equality
leaves out the timestamp, so timestamps are compared on their own.
Awaiting a settled ``resultPromise`` is a check that the deferred is done:
the hydration it drives ran when it settled (a flush would also run the
registry's pending node removals, which Effect's microtask does not).
"""

import json
from typing import Any, Literal, cast

import pytest

import pyfect as fx
from pyfect import cause, layer
from pyfect import schema as S
from pyfect.deferred import Deferred
from pyfect.exit import Success as ExitSuccess
from pyfect.reactivity import async_result, atom, hydration
from pyfect.reactivity.async_result import AsyncResult, Failure, Success
from pyfect.reactivity.hydration import DehydratedAtom

from ._atom_timers import FakeTimers, timers

__all__ = ["timers"]


def _result_atom[A](_: type[A]) -> atom.Writable[AsyncResult[A], AsyncResult[A]]:
    """``Atom.make<AsyncResult<A>>(AsyncResult.initial())``."""
    return atom.make(cast("AsyncResult[A]", async_result.initial()))


def _count_schema(success: Any = S.Number) -> Any:
    return async_result.Schema(success=success)


@pytest.mark.parametrize("refresh", [False, True])
def test_runs_a_hydrated_waiting_seed_with_skip_initial_run(
    timers: FakeTimers, refresh: bool
) -> None:
    """runs a hydrated waiting seed with skipInitialRun (refresh before mount: %s)"""
    server = timers.registry()
    client = timers.registry()
    try:
        waiting: AsyncResult[int] = async_result.success(10, waiting=True)
        seed = atom.make(waiting)
        server.mount(seed.serializable(key="count", schema=_count_schema(), skip_initial_run=True))
        hydration.hydrate(client, hydration.dehydrate(server))
        count = atom.make(fx.succeed(20)).serializable(
            key="count", schema=_count_schema(), skip_initial_run=True
        )
        if refresh:
            client.refresh(count)
        client.mount(count)
        result = client.get(count)
        assert isinstance(result, Success)
        assert result.value == 20
        assert result.waiting is False
    finally:
        server.dispose()
        client.dispose()


def test_keeps_a_seeded_success_while_a_pre_mount_refresh_waits_for_the_runtime(
    timers: FakeTimers,
) -> None:
    """keeps a seeded success while a pre-mount refresh waits for the runtime"""
    resolved: Deferred[None] = Deferred()
    runtime = atom.runtime(layer.effect_discard(resolved.wait()))
    count = runtime.atom(fx.succeed(20))
    seeded: AsyncResult[int] = async_result.success(10)
    client = timers.registry(
        initial_values=[atom.initial_value(count, seeded, skip_initial_run=True)]
    )
    try:
        client.refresh(count)
        client.mount(count)

        pending = client.get(count)
        assert isinstance(pending, Success)
        assert pending.value == 10
        assert pending.waiting is True

        resolved.done_unsafe(ExitSuccess(None))
        timers.flush()
        result = client.get(count)
        assert isinstance(result, Success)
        assert result.value == 20
    finally:
        client.dispose()


def test_publishes_runtime_acquisition_failure_over_a_waiting_seed(timers: FakeTimers) -> None:
    """publishes runtime acquisition failure over a waiting seed"""
    runtime = atom.runtime(layer.effect_discard(fx.fail("offline")))
    count = runtime.atom(fx.succeed(20))
    seeded: AsyncResult[int] = async_result.success(10, waiting=True)
    registry = timers.registry(
        initial_values=[atom.initial_value(count, seeded, skip_initial_run=True)]
    )
    try:
        registry.mount(count)
        result = registry.get(count)
        assert isinstance(result, Failure)
        assert result.cause == cause.fail("offline")
        assert result.waiting is False
    finally:
        registry.dispose()


def test_runs_a_plain_hydrated_effect_atom_on_mount_and_tracks_factory_dependencies(
    timers: FakeTimers,
) -> None:
    """runs a plain hydrated effect atom on mount and tracks factory dependencies"""
    dependency = atom.make(1)
    runs = [0]

    def create(get: atom.AtomContext) -> fx.Effect[int]:
        value = get(dependency)

        def run() -> int:
            runs[0] += 1
            return value

        return fx.sync(run)

    count = atom.make(create).serializable(key="count", schema=_count_schema())
    server = timers.registry()
    client = timers.registry()
    try:
        seed: AsyncResult[int] = async_result.success(10)
        server_atom = atom.make(seed).serializable(key="count", schema=_count_schema())
        server.mount(server_atom)
        hydration.hydrate(client, hydration.dehydrate(server))
        client.mount(count)
        assert runs[0] == 1

        client.set(dependency, 2)
        result = client.get(count)
        assert isinstance(result, Success)
        assert result.value == 2
        assert runs[0] == 2
    finally:
        server.dispose()
        client.dispose()


def test_skip_initial_run_keeps_a_hydrated_effect_seed_until_a_factory_dependency_changes(
    timers: FakeTimers,
) -> None:
    """skipInitialRun keeps a hydrated effect seed until a factory dependency changes"""
    dependency = atom.make(1)
    runs = [0]

    def create(get: atom.AtomContext) -> fx.Effect[int]:
        value = get(dependency)

        def run() -> int:
            runs[0] += 1
            return value

        return fx.sync(run)

    count = atom.make(create).serializable(
        key="count", schema=_count_schema(), skip_initial_run=True
    )
    server = timers.registry()
    client = timers.registry()
    try:
        seed: AsyncResult[int] = async_result.success(10)
        server_atom = atom.make(seed).serializable(key="count", schema=_count_schema())
        server.mount(server_atom)
        hydration.hydrate(client, hydration.dehydrate(server))
        client.mount(count)

        result = client.get(count)
        assert isinstance(result, Success)
        assert result.value == 10
        assert runs[0] == 0

        client.set(dependency, 2)
        result = client.get(count)
        assert isinstance(result, Success)
        assert result.value == 2
        assert runs[0] == 1
    finally:
        server.dispose()
        client.dispose()


def test_notifies_subscribers_of_an_atom_the_registry_already_holds(timers: FakeTimers) -> None:
    """notifies subscribers of an atom the registry already holds"""
    count = atom.make(0).serializable(key="existing-count", schema=S.Int)
    doubled = count.map(lambda n: n * 2)
    registry = timers.registry()
    try:
        registry.mount(doubled)
        heard: list[int] = []
        registry.subscribe(count, heard.append)
        hydration.hydrate(registry, [DehydratedAtom("existing-count", 5, 0)])
        assert heard == [5]
        assert registry.get(doubled) == 10
    finally:
        registry.dispose()


def test_falls_back_on_the_first_read_of_invalid_immediate_hydration(timers: FakeTimers) -> None:
    """falls back on the first read of invalid immediate hydration"""
    count = atom.make(0).serializable(key="count", schema=S.Int)
    registry = timers.registry()
    try:
        hydration.hydrate(registry, [DehydratedAtom("count", "invalid", 0)])
        assert registry.get(count) == 0
    finally:
        registry.dispose()


@pytest.mark.parametrize("kind", ["invalid", "skipped"])
def test_releases_streamed_hydration(
    timers: FakeTimers, kind: Literal["invalid", "skipped"]
) -> None:
    """releases %s streamed hydration"""
    resolved: Deferred[float] = Deferred()
    server_atom = atom.make(resolved.wait()).serializable(
        key="count", schema=_count_schema(S.Number if kind == "invalid" else S.Int)
    )
    source = atom.make(fx.succeed(0))
    derived: atom.Atom[AsyncResult[int, Any]] = (
        source.map_result(lambda n: n + 1) if kind == "invalid" else source.with_refresh("1 hour")
    )
    client_atom = derived.serializable(key="count", schema=_count_schema(S.Int))
    server = timers.registry()
    client = timers.registry()
    try:
        server.mount(server_atom)
        state = hydration.to_values(hydration.dehydrate(server, encode_initial_as="deferred"))
        hydration.hydrate(client, state)
        client.mount(client_atom)
        assert client.get(client_atom) == async_result.initial(waiting=True)

        resolved.done_unsafe(ExitSuccess(0.5))
        deferred = state[0].result_deferred
        assert deferred is not None and deferred.is_done_unsafe()
        timers.flush()

        result = client.get(client_atom)
        assert isinstance(result, Success)
        assert result.value == (1 if kind == "invalid" else 0)
        assert result.waiting is False
    finally:
        server.dispose()
        client.dispose()


def test_preserves_client_state_when_a_superseded_stream_cannot_be_encoded(
    timers: FakeTimers,
) -> None:
    """preserves client state when a superseded stream cannot be encoded"""
    count = _result_atom(float).serializable(key="count", schema=_count_schema(S.Int))
    server = timers.registry()
    client = timers.registry()
    try:
        server.mount(count)
        state = hydration.dehydrate(server, encode_initial_as="deferred")
        hydration.hydrate(client, state)
        result = async_result.success(42)
        client.set(count, result)

        server.set(count, async_result.success(0.5))
        deferred = hydration.to_values(state)[0].result_deferred
        assert deferred is not None and deferred.is_done_unsafe()

        assert client.get(count) is result
    finally:
        server.dispose()
        client.dispose()


_PROFILE = _result_atom(str).serializable(
    key="profile", schema=async_result.Schema(success=S.String)
)


@pytest.mark.parametrize(
    ("server_timestamp", "expected", "expected_timestamp"),
    [(1000, "client", 2000), (3000, "server", 3000)],
)
def test_compares_result_freshness_on_the_next_read(
    timers: FakeTimers, server_timestamp: int, expected: str, expected_timestamp: int
) -> None:
    """compares result freshness on the next read (server timestamp: $serverTimestamp)"""
    server = timers.registry()
    client = timers.registry()
    try:
        server.set(_PROFILE, async_result.success("server", timestamp=server_timestamp))
        sent = json.dumps([entry.to_json() for entry in hydration.dehydrate(server)])
        state = [DehydratedAtom.from_json(entry) for entry in json.loads(sent)]
        client.set(_PROFILE, async_result.success("client", timestamp=2000))

        hydration.hydrate(client, state)

        result = client.get(_PROFILE)
        assert result == async_result.success(expected)
        assert isinstance(result, Success)
        assert result.timestamp == expected_timestamp
    finally:
        server.dispose()
        client.dispose()


def test_ignores_a_streamed_result_older_than_the_client_value_at_resolution(
    timers: FakeTimers,
) -> None:
    """ignores a streamed result older than the client value at resolution"""
    server = timers.registry()
    client = timers.registry()
    try:
        server.mount(_PROFILE)
        state = hydration.dehydrate(server, encode_initial_as="deferred")
        hydration.hydrate(client, state)

        # The client finishes after hydration starts but before the server result arrives.
        client.set(_PROFILE, async_result.success("client", timestamp=2000))
        server.set(_PROFILE, async_result.success("server", timestamp=1000))
        deferred = hydration.to_values(state)[0].result_deferred
        assert deferred is not None and deferred.is_done_unsafe()

        result = client.get(_PROFILE)
        assert result == async_result.success("client")
        assert isinstance(result, Success)
        assert result.timestamp == 2000
    finally:
        server.dispose()
        client.dispose()


# --- Effect 4.2.1 -------------------------------------------------------------------------


def test_with_server_value_can_check_registry_has_without_evaluating_missing_atoms(
    timers: FakeTimers,
) -> None:
    """withServerValue can check registry.has without evaluating missing atoms

    Effect's callback also gets ``self``, the atom read; pyfect's takes ``get`` alone until
    0.8.0, so the callback closes over its atom."""
    schema = async_result.Schema(success=S.String)
    runs = 0

    def query(key: str) -> atom.Atom[AsyncResult[str]]:
        def run() -> str:
            nonlocal runs
            runs += 1
            return key

        def server_value(get: atom.ServerValueContext) -> AsyncResult[str]:
            if not get.registry.has(this):
                raise RuntimeError(f"Not hydrated: {key}")
            return get(this)

        this = atom.make(fx.sync(run)).serializable(key=key, schema=schema, skip_initial_run=True)
        return this.with_server_value(server_value)

    server = timers.registry()
    render = timers.registry()

    def read(a: atom.Atom[AsyncResult[str]]) -> str:
        result = atom.get_server_value(a, render)
        assert isinstance(result, Success)
        return result.value

    try:
        server.get(query("item:1"))
        hydration.hydrate(render, hydration.dehydrate(server))

        hydrated = query("item:1")
        assert render.has("item:1")
        assert len(render.get_nodes()) == 0
        assert read(hydrated) == "item:1"
        assert read(hydrated) == "item:1"

        missing = query("item:2")
        with pytest.raises(RuntimeError, match="Not hydrated: item:2"):
            atom.get_server_value(missing, render)
        assert "item:2" not in render.get_nodes()
        render.ensure_node(missing)
        assert not render.has(missing)
        assert runs == 1
    finally:
        server.dispose()
        render.dispose()


def test_has_follows_wrapped_serializable_atoms(timers: FakeTimers) -> None:
    """has follows wrapped serializable atoms"""

    def make_count() -> atom.Atom[float]:
        return atom.with_refresh(atom.make(0.0), "1 hour").serializable(
            key="count", schema=S.Number
        )

    first = make_count()
    debounced = atom.debounce(first, "1 second")
    registry = timers.registry()
    try:
        registry.set_serializable("count", 42)
        assert registry.has(debounced)
        assert len(registry.get_nodes()) == 0

        registry.ensure_node(first)
        second = make_count()
        assert registry.has(second)
        assert registry.get(second) == 42
    finally:
        registry.dispose()
