"""Pool behavior beyond Effect's own tests: argument checks, defects in
``use``, and pyfect's asynchronous resumes."""

from typing import Never

import pyfect as fx
from pyfect import testing


@testing.effect
def test_a_borrower_parked_behind_a_finishing_resize_is_served():
    """A borrower that finds every slot failed while the resize that filled
    them still holds its permit parks without starting a resize. In Effect
    that resize has ended by then; here it ends later and wakes the
    borrower, which starts the next one."""
    attempts = 0

    def acquire() -> fx.Effect[int, str]:
        nonlocal attempts
        attempts += 1
        return fx.fail("down") if attempts <= 2 else fx.succeed(attempts)

    pool = yield from fx.Pool.make(fx.suspend(acquire), size=2)
    assert (yield from fx.scoped(pool.get()).retry(times=2)) == 3


@testing.effect
def test_a_raising_use_callback_is_a_defect_and_returns_the_item():
    pool = yield from fx.Pool.make(fx.succeed("resource"), size=1)

    def boom(_: str) -> fx.Effect[str]:
        raise RuntimeError("boom")

    ex = yield from pool.use(boom).exit()
    assert isinstance(ex, fx.Failure)
    assert isinstance(ex.cause.defects[0], RuntimeError)
    assert pool.state.usage == 0
    assert (yield from pool.use(fx.succeed)) == "resource"


class _Conn:
    """Equal to every other connection, as a value type with a broad
    ``__eq__`` would be; the pool must still tell them apart."""

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Conn)

    def __hash__(self) -> int:
        return 0


@testing.effect
def test_invalidate_matches_the_item_by_identity_not_equality():
    """Effect finds the item with ``===``: an equal but distinct value is
    not the pool's item."""
    conns: list[_Conn] = []

    def acquire() -> fx.Effect[_Conn]:
        conns.append(_Conn())
        return fx.succeed(conns[-1])

    pool = yield from fx.Pool.make(fx.suspend(acquire), size=1)
    assert (yield from pool.use(fx.succeed)) is conns[0]
    yield from pool.invalidate(_Conn())
    assert (yield from pool.use(fx.succeed)) is conns[0]
    yield from pool.invalidate(conns[0])
    assert (yield from pool.use(fx.succeed)) is conns[1]


@testing.effect
def test_reserve_matches_the_item_by_identity_not_equality():
    pool = yield from fx.Pool.make(fx.sync(_Conn), size=1, concurrency=2)
    item = yield from fx.scoped(pool.get())
    reservation = fx.CloseableScope()
    yield from pool.reserve(_Conn()).pipe(fx.provide_service(fx.Scope, reservation))
    assert pool.state.usage == 0
    yield from pool.reserve(item).pipe(fx.provide_service(fx.Scope, reservation))
    assert pool.state.usage == 2
    yield from reservation.close(fx.Success(None))


@testing.effect
def test_creation_ttl_retires_items_by_age_even_while_in_use():
    acquired = 0

    def acquire() -> fx.Effect[int]:
        nonlocal acquired
        acquired += 1
        return fx.succeed(acquired)

    pool = yield from fx.Pool.make_with_ttl(
        fx.suspend(acquire),
        min=1,
        max=1,
        time_to_live="10 seconds",
        time_to_live_strategy="creation",
    )
    holder = fx.CloseableScope()
    assert (yield from pool.get().pipe(fx.provide_service(fx.Scope, holder))) == 1
    yield from testing.adjust("10 seconds")
    # The old item is retired, so a replacement serves new borrowers.
    assert (yield from pool.use(fx.succeed)) == 2
    yield from holder.close(fx.Success(None))


@testing.effect
def test_usage_ttl_keeps_an_idle_reserved_item():
    """A reservation needs no lease, so usage TTL meets idle reserved items;
    it retires an unreserved one instead (Effect skips `reservations`)."""
    finalized: list[int] = []
    acquired = 0

    def acquire() -> fx.Effect[int, Never, fx.Scope]:
        nonlocal acquired
        acquired += 1
        n = acquired
        return fx.acquire_release(
            fx.succeed(n), lambda _a, _e: fx.sync(lambda: finalized.append(n))
        )

    pool = yield from fx.Pool.make_with_ttl(
        fx.suspend(acquire), min=0, max=2, concurrency=2, time_to_live="1 second"
    )

    @fx.gen
    def borrow_three():
        for _ in range(3):
            yield from pool.get()

    yield from fx.scoped(borrow_three)
    assert acquired == 2
    reservation = fx.CloseableScope()
    yield from pool.reserve(1).pipe(fx.provide_service(fx.Scope, reservation))
    yield from testing.adjust("2 seconds")
    assert finalized == [2]
    yield from reservation.close(fx.Success(None))


@testing.effect
def test_an_acquire_can_close_the_scope_that_owns_the_pool():
    """The first resize acquires on a fiber the closing pool interrupts and waits for: when
    that fiber closes the pool itself, the close still ends and the resource is released (the
    hang of Effect's ``RcRef.test.ts`` "acquire can close the scope that owns the ref")."""
    released: list[str] = []
    owner = fx.CloseableScope()
    acquire = (
        fx.acquire_release(
            fx.succeed("resource"), lambda a, _e: fx.sync(lambda: released.append(a))
        )
        .and_then(fx.yield_now())
        .and_then(owner.close(fx.Success(None)))
        .and_then(fx.never)
    )
    pool = yield from fx.Pool.make(acquire, size=1).pipe(fx.provide_service(fx.Scope, owner))
    yield from testing.adjust(0)

    assert released == ["resource"]
    ex = yield from fx.scoped(pool.get()).exit()
    assert isinstance(ex, fx.Failure)
    assert ex.cause.has_interrupts_only
