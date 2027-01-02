- `activity.retry` retries a failed activity in a workflow annotated `SuspendOnFailure`
  ([Effect-TS/effect#10909](https://github.com/Effect-TS/effect/pull/10909)), and the workflow
  suspends once the retries are used up. It suspended at the first failure, and the retry never ran.
  `resume` then replays the stored failures, where it ran the activity again: to allow another
  round, handle the failure and run an activity with another name. An execution that 0.7 left
  suspended at such a failure still waits for a `resume`, which runs the activity again, now with
  its retries.
