"""Observe the lifecycles of fibers: when each one starts, blocks, unblocks and
ends, and what a blocked fiber waits on (Effect's ``Supervisor``).

A supervisor only observes. Use it to know which fibers a part of a program
started and what each one is doing: a test runner reporting the fibers a test
left running, or a dump of a program that hangs.

Where a supervisor is installed decides which fibers it sees, since a fiber
reports to the supervisor of the context it is created in, for its whole life:

- ``eff.with_supervisor(supervisor)`` runs ``eff`` in a new child fiber and
  sees that fiber and everything it forks. Use it around ``main``.
- ``supervisor.layer(s)`` sees the root fibers of a built ``ManagedRuntime``
  and what they fork; provided inside a fiber, only what it forks.
- ``provide_service(CurrentSupervisor, s)`` inside a fiber sees only the
  fibers forked inside the region, never the fiber already running it.

``with_supervisor`` and ``layer`` add to the supervisor in place, which is
called first; adding one already in place changes nothing. Providing
``CurrentSupervisor`` replaces it, and providing ``None`` opts a region's forks
out.

``on_block`` receives what the fiber waits on. Anything but ``None`` is a
pyfect wait primitive, which an outside callback may still complete; ``None``
is an untracked outside wait (I/O, a live timer, an ``async`` call):

- ``Deferred.wait``: the ``Deferred``. A ``Queue``'s take, offer and await:
  the ``Queue``. ``PubSub`` publish (back pressure): the ``PubSub``; a take:
  the ``Subscription``. ``Latch.wait``: the ``Latch``. ``Semaphore``,
  ``PartitionedSemaphore``: the semaphore. ``Pool`` get: the ``Pool``.
- ``Fiber.await_exit`` / ``join``: the fiber. ``Fiber.interrupt_all``: a
  list of the fibers. (``await_all`` and ``join_all`` read their fibers lazily,
  so they report ``None``.)
- ``race`` and its variants, a concurrent ``for_each`` (and what is built on
  it), ``RequestResolver.from_effect``: a set (``collections.abc.Set``) of the
  fibers it forked.
- A transaction's retry: a list of the ``TxRef`` s it read.
- ``fx.never``: ``fx.never`` itself. A ``TestClock`` sleep: the ``Latch`` of
  that sleep. ``fx.callback``: its ``blocked_on`` argument.

A collection means "these fibers" (or refs), and is full when ``on_block`` is
called. More waits may be labelled in later versions.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Never

from pyfect._core import _Succeed, _WithFiber
from pyfect._supervisor_ref import Combined, CurrentSupervisor, Supervisor, members_of

if TYPE_CHECKING:
    from pyfect._core import Effect
    from pyfect._fiber import Fiber
    from pyfect.layer import Layer


def combine(outer: Supervisor, inner: Supervisor) -> Supervisor:
    """A supervisor that calls ``outer``, then ``inner``, on every hook.
    Supervisors are compared by identity and each is called once, however
    the two overlap: ``combine(a, a)`` is ``a``, and when every supervisor of
    ``inner`` is already part of ``outer`` the result is ``outer``."""
    members = members_of(outer)
    added = tuple(m for m in members_of(inner) if not any(m is n for n in members))
    return outer if not added else Combined((*members, *added))


def layer(supervisor: Supervisor) -> Layer[Never]:
    """A layer adding ``supervisor`` to the supervisor in place, which is still
    called first. To replace it instead, use
    ``layer.succeed(CurrentSupervisor, supervisor)``."""
    from pyfect import layer as layer_

    def add(fiber: Fiber[Any, Any]) -> Effect[Supervisor | None]:
        current = fiber.get_ref(CurrentSupervisor)
        return _Succeed(supervisor if current is None else combine(current, supervisor))

    return layer_.effect(CurrentSupervisor, _WithFiber(add))


__all__ = ["CurrentSupervisor", "Supervisor", "combine", "layer"]
