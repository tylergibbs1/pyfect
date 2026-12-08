from typing import TypedDict

import pyfect as fx
from pyfect import schema as S
from pyfect.workflow import activity, workflow, workflow_engine


class Job(TypedDict):
    id: str


Sync = workflow.make(
    "Sync",
    payload=S.Struct(Job),
    success=S.String,
    error=S.String,
    idempotency_key=lambda j: j["id"],
)


@fx.fn
def call_api():
    attempt = yield from activity.CurrentAttempt()
    print(f"attempt {attempt}")
    if attempt < 3:
        return (yield from fx.fail("rate limited"))
    return "synced"


@fx.fn
def sync(job: Job, _execution_id: str):
    fetch = activity.make(name="CallApi", success=S.String, error=S.String, execute=call_api())
    # Between attempts it waits with durable_clock.sleep, so a wait over 60 seconds would
    # suspend the workflow; a replay steps the schedule at the recorded attempt times.
    policy = fx.schedule.exponential("10 millis")
    return (yield from fetch.pipe(activity.retry(schedule=policy, times=5)))


@fx.fn
def program():
    print((yield from Sync.execute({"id": "j1"})))


Syncs = Sync.to_layer(sync).pipe(fx.layer.provide_merge(workflow_engine.layer_memory))
fx.run_main(program().pipe(fx.provide(Syncs)))
