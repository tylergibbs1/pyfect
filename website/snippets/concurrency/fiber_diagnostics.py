import pyfect as fx
from pyfect import fiber_diagnostics


@fx.gen
def app():
    # A fiber that dies with nobody joining it.
    yield from fx.die(RuntimeError("lost")).fork_daemon()
    # A worker that waits for a signal nobody sends: the kind of hang to find.
    ready = yield from fx.Deferred[None].make()
    worker = yield from ready.wait().fork()
    yield from worker.join()


@fx.gen
def program():
    diagnostics = fiber_diagnostics.make_unsafe()
    yield from app.with_supervisor(diagnostics).fork()
    yield from fx.yield_now()  # let the forked fiber start
    # Wait until the fibers stop changing and each waits on the program itself.
    yield from fiber_diagnostics.settle(diagnostics)
    for state in (yield from fiber_diagnostics.snapshot(diagnostics)):
        print(type(state).__name__, "on", type(getattr(state, "blocked_on", None)).__name__)
    print((yield from fiber_diagnostics.stats(diagnostics)))
    for defect in (yield from fiber_diagnostics.unjoined_defects(diagnostics)):
        print("unjoined:", defect.cause.squash())


fx.run_blocking(program)
