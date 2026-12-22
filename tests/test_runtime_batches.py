"""What a fiber's batch of tasks runs, and in which order: its yields, the children it forks
and the wakes it makes, by priority, also when Ctrl-C cuts one of them short."""

import threading
from collections.abc import Callable
from functools import partial
from typing import Any, Never

import pytest

import pyfect as fx
from pyfect.scheduler import CurrentScheduler, EffectScheduler, MixedScheduler, SchedulerDispatcher


def _ctrl_c() -> Never:
    raise KeyboardInterrupt


@pytest.mark.parametrize(
    ("priority", "expected"), [(-1, ["resumed", "child"]), (1, ["child", "resumed"])]
)
def test_a_yield_resumes_among_the_fibers_other_tasks_by_priority(
    priority: int, expected: list[str]
):
    order: list[str] = []

    @fx.gen
    def program():
        child = yield from fx.sync(lambda: order.append("child")).fork()
        yield from fx.yield_now_with(priority)
        order.append("resumed")
        yield from child.join()

    fx.run_blocking(program)
    assert order == expected


def test_a_task_scheduled_on_a_paused_fiber_runs_after_it_resumes():
    order: list[str] = []

    @fx.gen
    def program():
        paused = yield from (
            fx.yield_now()
            .and_then(fx.sync(lambda: order.append("resumed")))
            .fork(start_immediately=True)
        )
        paused.dispatcher().schedule(lambda: order.append("task"))
        yield from paused.join()
        yield from fx.yield_now()

    fx.run_blocking(program.timeout("5 seconds").or_die())
    assert order == ["resumed", "task"]


def test_ctrl_c_in_one_task_runs_the_others_of_its_batch_once_each():
    ran: list[str] = []

    def task(name: str) -> None:
        ran.append(name)
        if name == "ctrl-c":
            _ctrl_c()

    @fx.gen
    def program():
        fiber = fx.Fiber.get_current()
        assert fiber is not None
        for name in ("a", "ctrl-c", "b", "c", "d"):
            fiber.dispatcher().schedule(partial(task, name))
        yield from fx.never

    with pytest.raises(KeyboardInterrupt):
        fx.run_blocking(program)
    assert ran == ["a", "ctrl-c", "b", "c", "d"]


def test_a_fiber_cut_short_by_ctrl_c_unwinds_after_the_rest_of_its_batch():
    order: list[str] = []

    @fx.gen
    def program():
        for name in ("a", "b"):
            yield from fx.sync(partial(order.append, name)).fork()
        yield from fx.yield_now_with(-1)
        _ctrl_c()

    with pytest.raises(KeyboardInterrupt):
        fx.run_blocking(program.ensuring(fx.sync(lambda: order.append("unwound"))))
    assert order == ["a", "b", "unwound"]


class _Recording(EffectScheduler):
    """Records the priority of each task its fibers schedule."""

    def __init__(self, should_yield: Callable[[fx.Fiber[Any, Any]], bool]) -> None:
        self.priorities: list[int] = []
        self._should_yield = should_yield
        self._mixed = MixedScheduler()

    def should_yield(self, fiber: fx.Fiber[Any, Any]) -> bool:
        return self._should_yield(fiber)

    def make_dispatcher(self) -> SchedulerDispatcher:
        inner, priorities = self._mixed.make_dispatcher(), self.priorities

        class Dispatcher:
            def schedule_task(self, task: Callable[[], None], priority: int) -> None:
                priorities.append(priority)
                inner.schedule_task(task, priority)

            def flush(self) -> None:
                inner.flush()

        return Dispatcher()


def test_a_custom_dispatcher_is_given_the_priority_of_each_yield():
    scheduler = _Recording(lambda _: False)
    yields = fx.yield_now().and_then(fx.yield_now_with(3)).and_then(fx.yield_now_with(-2))
    fx.run_blocking(yields.pipe(fx.provide_service(CurrentScheduler, scheduler)))
    assert scheduler.priorities == [0, 3, -2]


def test_a_custom_dispatcher_is_given_priority_0_for_a_pause():
    paused = [False]

    def once(_: fx.Fiber[Any, Any]) -> bool:
        first, paused[0] = not paused[0], True
        return first

    scheduler = _Recording(once)
    fx.run_blocking(fx.succeed(1).pipe(fx.provide_service(CurrentScheduler, scheduler)))
    assert scheduler.priorities == [0]


@pytest.mark.parametrize("elsewhere", [False, True])
def test_tasks_given_to_a_fibers_dispatcher_run_by_priority_from_any_thread(elsewhere: bool):
    order: list[str] = []

    def schedule(fiber: fx.Fiber[Any, Any]) -> None:
        dispatcher = fiber.dispatcher()
        for name, priority in (("late", 1), ("early", -1), ("middle", 0)):
            dispatcher.schedule(partial(order.append, name), priority)

    @fx.gen
    def program():
        fiber = fx.Fiber.get_current()
        assert fiber is not None
        if elsewhere:
            thread = threading.Thread(target=schedule, args=(fiber,))
            thread.start()
            thread.join()
        else:
            schedule(fiber)
        while len(order) < 3:
            yield from fx.sleep("1 millis")

    fx.run_blocking(program.timeout("5 seconds").or_die())
    assert order == ["early", "middle", "late"]
