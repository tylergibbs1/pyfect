"""Starting one entity (the lookup of Effect's ``entityManager`` resource
map): admit it under the residency cap, build its handlers and RPC server
behind a ``ResourceRef`` (rebuilt after a defect, replaying the requests
it was serving), and drain it when its scope closes."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, Never

from pyfect import cause as Cause
from pyfect import exit as Exit
from pyfect._core import Effect, _Locally
from pyfect._fiber import Fiber
from pyfect.cluster import _cluster_abandon, cluster_metrics
from pyfect.cluster._active_teardowns import CurrentActiveTeardowns
from pyfect.cluster._entity_activation import CurrentActivationScope, CurrentRetirementLatch
from pyfect.cluster._resource_ref import ResourceRef
from pyfect.cluster.cluster_error import (
    EntityNotAssignedToRunner,
    MailboxFull,
)
from pyfect.cluster.cluster_schema import (
    InterruptOnTermination,
    is_uninterruptible_for_server,
)
from pyfect.cluster.entity._services import CurrentAddress, CurrentRunnerAddress, KeepAliveLatch
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.reply import Chunk
from pyfect.cluster.snowflake import Snowflake
from pyfect.effect import fail, fail_cause, gen, interrupt, succeed, suspend, sync, with_fiber
from pyfect.latch import Latch
from pyfect.logger import CurrentLogAnnotations, log_error
from pyfect.metric import Registration, register_unsafe
from pyfect.metric._state import GaugeState
from pyfect.rpc import message as rpc_message
from pyfect.rpc.message import FromClient, FromServer
from pyfect.rpc.server._core import OnRequest, ServerOptions, make_no_serialization
from pyfect.scope import CloseableScope, Scope, fork_in

from ._core import (
    CloseLatches,
    ManagerCore,
    RestartStep,
    request_envelope,
    retry_respond,
    set_context,
)
from ._exit_reply import ExitReply, is_transient
from ._state import EntityState, RequestEntry, WriteFn

_VOID: Effect[None] = succeed(None)


class _Activation:
    """One entity's lifetime: its mailbox, its server (through
    ``write_ref``) and the latches its drain waits on."""

    __slots__ = (
        "active_requests",
        "address",
        "close_latches",
        "core",
        "end_latch",
        "keep_alive_latch",
        "mailbox_series",
        "restart_step",
        "retired",
        "scope",
        "state",
        "write_ref",
    )

    def __init__(self, core: ManagerCore, address: EntityAddress, scope: CloseableScope) -> None:
        self.core = core
        self.address = address
        self.scope = scope
        self.end_latch = Latch()
        self.keep_alive_latch = Latch()
        self.close_latches = CloseLatches(address=address)
        self.active_requests: dict[Snowflake, RequestEntry] = {}
        self.mailbox_series: Registration | None = None
        self.retired = Latch()
        self.write_ref: ResourceRef[WriteFn] | None = None
        self.state: EntityState | None = None
        self.restart_step: RestartStep | None = None
        """This entity's restart backoff, reset when a request completes."""

    def is_active(self) -> bool:
        return not self.retired.is_open()

    def is_owner(self) -> bool:
        """Whether this entity may still answer requests: it is not retired
        and its shard is assigned to this runner."""
        return self.is_active() and self.core.options.sharding.has_shard_id(self.address.shard_id)

    def not_assigned(self) -> Effect[Never, EntityNotAssignedToRunner]:
        return suspend(lambda: fail(EntityNotAssignedToRunner(address=self.address)))

    def require_owner(self) -> Effect[None, EntityNotAssignedToRunner]:
        return suspend(lambda: _VOID if self.is_owner() else self.not_assigned())

    def until_retired[A, E](self, effect: Effect[A, E]) -> Effect[A, E | EntityNotAssignedToRunner]:
        """``effect``, given up when the entity retires, so that a wait for
        storage does not stall the drain."""
        given_up = self.retired.when_open(self.not_assigned())
        return suspend(
            lambda: (
                effect.interruptible().race_first(given_up)
                if self.is_active()
                else self.not_assigned()
            )
        )

    def _ref(self) -> ResourceRef[WriteFn]:
        ref = self.write_ref
        assert ref is not None
        return ref

    # --- replay and restart ---------------------------------------------------------------

    def dispatch(
        self, request: RequestEntry, write: WriteFn, message: FromClient, on: OnRequest | None
    ) -> Effect[None]:
        """Send a request to a handler generation. An interrupted request is
        not run again: the server answers its interrupt as for a request it is
        not running. The flag stays, so a later generation still applies it if
        this one fails first."""
        request.sent_to = write
        request.sent_exit = False
        if request.interrupted:
            return write(0, rpc_message.Interrupt(request.message.envelope.request_id), None)
        return write(0, message, on)

    def replay(self, write: WriteFn) -> Effect[None]:
        """Replay the requests already dispatched before admitting new work,
        along with the persisted requests left for the rebuild. Requests
        admitted meanwhile are sent too, and publishing in the same step as
        the last check means later ones find the handlers ready."""

        def awaits(request: RequestEntry) -> bool:
            if (
                request.sent_to is write
                or self.active_requests.get(request.message.envelope.request_id) is not request
            ):
                return False
            return request.interrupted or (
                self.is_active() and (request.sent_to is not None or request.persisted)
            )

        @gen
        def run():
            while waiting := [r for r in self.active_requests.values() if awaits(r)]:
                for request in waiting:
                    if awaits(request):
                        yield from self.dispatch(
                            request,
                            write,
                            request_envelope(request),
                            self.core.request_write_options(request),
                        )
            self._ref().publish_unsafe(write)

        return run

    def remove_active_request(self, request_id: Snowflake) -> None:
        """Drop a request that has left this entity, starting the idle timer
        when it was the last one."""
        self.active_requests.pop(request_id, None)
        if not self.active_requests and self.state is not None:
            self.state.last_active_check = self.core.now_millis()

    def restart_delay(self) -> Effect[None]:
        """Waits for the next step of this entity's restart backoff."""

        @gen
        def run():
            step = self.restart_step
            if step is None:
                step = self.restart_step = yield from self.core.new_restart_step
            yield from step(None)

        return run.ignore()

    def restart(self, cause: Cause.Cause[Any], rebuild: Effect[None]) -> Effect[None]:
        core = self.core

        def after_wait(_: object) -> Effect[None]:
            if self.is_active():
                return rebuild
            return self.end_latch.open().as_void()

        def failed(next_cause: Cause.Cause[Any]) -> Effect[None]:
            if next_cause.has_interrupts_only:
                return _VOID
            retry = self._ref().rebuild_unsafe(prepare=self.replay) if self.is_active() else None
            return _VOID if retry is None else self.restart(next_cause, retry)

        return (
            log_error("Defect in entity, restarting", cause)
            .and_then(self.restart_delay())
            .flat_map(after_wait)
            .annotate_logs(
                {
                    "module": "EntityManager",
                    "address": self.address,
                    "runner": core.options.runner_address,
                }
            )
            .catch_cause(failed)
        )

    # --- the handlers and server ----------------------------------------------------------

    def acquire_server(self, handler_scope: CloseableScope) -> Effect[WriteFn]:  # noqa: PLR0915
        core = self.core
        address = self.address
        options = core.options
        storage = core.storage
        activation = self

        @gen
        def run():  # noqa: PLR0915
            shutting_down = [False]
            handler_context = (
                core.context.add(CurrentAddress, address)
                .add(CurrentRunnerAddress, options.runner_address)
                .add(CurrentActiveTeardowns, options.active_teardowns)
                .add(KeepAliveLatch, activation.keep_alive_latch)
                .add(CurrentActivationScope, activation.scope)
                .add(CurrentRetirementLatch, activation.retired)
                .add(Scope, handler_scope)
                .add(CurrentLogAnnotations, {})
            )

            def defect_building(cause: Cause.Cause[Any]) -> Effect[None]:
                return log_error("Defect building entity handlers", cause)

            build = set_context(core.entity.to_handlers(core.build), handler_context)
            handlers = yield from (
                build.sandbox()
                .tap_error(defect_building)
                .retry(core.defect_retry_policy)
                .catch_all(fail_cause)
            )
            servers: list[Any] = []
            writes: list[WriteFn] = []

            def write_now(
                client_id: int, message: FromClient, on: OnRequest | None
            ) -> Effect[None]:
                return servers[0].write(client_id, message, on)

            def restart_from(cause: Cause.Cause[Any]) -> Effect[None]:
                def supersede() -> Effect[None]:
                    if not activation.is_active():
                        return activation.end_latch.open().as_void()
                    rebuild = activation._ref().rebuild_unsafe(
                        from_=writes[0], prepare=activation.replay
                    )
                    if rebuild is None:
                        return _VOID
                    # Do not inherit the failed handler's transaction context.
                    restarting = set_context(activation.restart(cause, rebuild), handler_context)
                    return fork_in(restarting, core.manager_scope).as_void()

                # A reply failing during replay supersedes the very fiber
                # running this, which must still fork the restart.
                return suspend(supersede).uninterruptible()

            def write_again(request: RequestEntry) -> Effect[None]:
                return servers[0].write(
                    0, request_envelope(request), core.request_write_options(request)
                )

            def once_exited(then: Effect[None]) -> Effect[None]:
                """Fork ``then`` to run once the current fiber, a request's, has
                exited: until then the server tracks the request's id, and
                drops a request written with it. ``then`` does not inherit
                the request's transaction context."""

                def fork(fiber: Fiber[Any, Any]) -> Effect[None]:
                    waiting = set_context(fiber.await_exit().and_then(then), handler_context)
                    return fork_in(waiting, handler_scope).as_void()

                return with_fiber(fork)

            def rerun(request: RequestEntry) -> Effect[None]:
                """Run a request again after a backoff. A rebuild replays the
                request itself, and an interrupt arriving during the backoff
                answers it; an entity that is no longer the owner leaves it
                for the next one."""
                request_id = request.message.envelope.request_id
                request.sent_exit = False
                request.sent_reply = request.last_sent_chunk is not None

                def unanswered() -> bool:
                    return (
                        activation.active_requests.get(request_id) is request
                        and not request.sent_exit
                    )

                def leave() -> Effect[None]:
                    if activation.is_owner() or not unanswered():
                        return _VOID
                    activation.remove_active_request(request_id)
                    return storage.unregister_reply_handler(request_id)

                def again() -> Effect[None]:
                    if not activation.is_owner():
                        return leave()
                    return write_again(request) if unanswered() else _VOID

                if not activation.is_owner():
                    return leave()
                delayed = activation.restart_delay().and_then(suspend(again))
                return once_exited(delayed.on_interrupt(suspend(leave)))

            def answer(request: RequestEntry, exit: Exit.Exit[Any, Any]) -> Effect[None]:
                request_id = request.message.envelope.request_id
                persisted = core.storage_enabled and request.persisted
                if persisted and isinstance(exit, Exit.Failure) and exit.cause.has_interrupts:
                    # A durable request interrupted by shutdown, or abandoned
                    # because this owner can no longer serve it, is left for
                    # replay instead of being answered.
                    abandoned = _cluster_abandon.is_cause(exit.cause) and not activation.is_owner()
                    if shutting_down[0] or request.terminating or abandoned:
                        activation.remove_active_request(request_id)
                        return storage.unregister_reply_handler(request_id)
                    # An uninterruptible request ignores the interrupt and runs again.
                    if is_uninterruptible_for_server(request.message.annotations):
                        request.sent_exit = False
                        return once_exited(write_again(request))

                return ExitReply(
                    activation=activation,
                    request=request,
                    exit=exit,
                    persisted=persisted,
                    restart_from=restart_from,
                    rerun=rerun,
                ).run()

            def on_exit(response: rpc_message.ResponseExit) -> Effect[None]:
                request = activation.active_requests.get(Snowflake(int(response.request_id)))
                if request is None:
                    return _VOID
                request.sent_reply = True
                request.sent_exit = True
                exit = response.exit
                # The server answers a request whose transaction did not begin
                # with an interrupt; that answer alone takes the failure.
                begin_failure, request.begin_failure = request.begin_failure, None
                # Rebuild interrupts are not replies; replacement handlers replay the request.
                if (
                    shutting_down[0]
                    and isinstance(exit, Exit.Failure)
                    and exit.cause.has_interrupts
                    and activation.is_active()
                ):
                    return _VOID
                if begin_failure is None:
                    return answer(request, exit)
                if is_transient(begin_failure):
                    return rerun(request)
                if not options.disable_fatal_defects:
                    return restart_from(begin_failure)
                return answer(request, Exit.die(begin_failure.squash()))

            def on_chunk(response: rpc_message.ResponseChunk) -> Effect[None]:
                request_id = Snowflake(int(response.request_id))
                request = activation.active_requests.get(request_id)
                if request is None:
                    return _VOID
                sequence = request.sequence
                request.sequence += 1
                request.sent_reply = True

                def respond_chunk() -> Effect[None, Any]:
                    reply = Chunk[Any](
                        request_id=request_id,
                        id=core.snowflakes.next_unsafe(),
                        sequence=sequence,
                        values=response.values,
                    )
                    request.last_sent_chunk = reply
                    return request.message.respond(reply)

                return retry_respond(4, suspend(respond_chunk)).or_die()

            def on_from_server(response: FromServer) -> Effect[None]:
                match response:
                    case rpc_message.ResponseExit():
                        return on_exit(response)
                    case rpc_message.ResponseChunk():
                        return on_chunk(response)
                    case rpc_message.ResponseDefect():
                        return restart_from(Cause.die(response.defect))
                    case rpc_message.ClientEnd():
                        return activation.end_latch.open().as_void()

            server = yield from _Locally(
                make_no_serialization(
                    core.entity.protocol,
                    on_from_server,
                    ServerOptions(
                        span_prefix=core.entity.type,
                        span_attributes={
                            **options.span_attributes,
                            "entity.type": core.entity.type,
                            "entity.id": address.entity_id,
                        },
                        concurrency=options.concurrency,
                        disable_fatal_defects=options.disable_fatal_defects,
                    ),
                ),
                lambda _: handler_context.merge(handlers),
            )
            servers.append(server)
            writes.append(write_now)

            def mark_shutting_down(_: Exit.Exit[Any, Any]) -> Effect[None]:
                def run_mark() -> None:
                    shutting_down[0] = True

                return sync(run_mark)

            yield from handler_scope.add_finalizer(mark_shutting_down)
            return write_now

        return run

    # --- writing to the server --------------------------------------------------------------

    def write(self, client_id: int, message: FromClient, on: OnRequest | None) -> Effect[None]:
        """The storage read loop serves every entity, so nothing it delivers
        waits for the handlers to be ready, which they never are if every
        rebuild fails. Only a request that is not persisted waits, on its
        sender's fiber."""

        def body() -> Effect[None]:
            if not isinstance(message, rpc_message.Request):
                return self._write_control(client_id, message, on)
            if not self.is_active():
                return interrupt()
            request = self.active_requests.get(Snowflake(int(message.id)))
            # A rebuild may have sent the request since it was admitted.
            if request is None or request.sent_to is not None:
                return _VOID
            ref = self._ref()
            current = ref.get_unsafe()
            if current is not None:
                return self.dispatch(request, current, message, on)
            if request.persisted:
                return _VOID  # Left for the rebuild to send.
            return ref.await_.race_first(self.retired.wait()).flat_map(
                lambda _: self.write(client_id, message, on)
            )

        return suspend(body)

    def _write_control(
        self, client_id: int, message: FromClient, on: OnRequest | None
    ) -> Effect[None]:
        """Interrupts, acks and EOF reach the handlers even during shutdown."""
        ref = self._ref()
        current = ref.get_unsafe()
        if current is not None:
            return current(client_id, message, on)
        preparing = ref.preparing_unsafe()
        match message:
            case rpc_message.Interrupt():
                request = self.active_requests.get(Snowflake(int(message.request_id)))
                if (
                    request is None
                    or request.interrupted
                    or is_uninterruptible_for_server(request.message.annotations)
                ):
                    return _VOID
                # Remembered for the next dispatch, unless already replayed.
                request.interrupted = True
                if preparing is None or request.sent_to is not preparing:
                    return _VOID
                return preparing(client_id, message, on)
            case rpc_message.Ack():
                # Without a replacement, the chunk came from the failed
                # handlers, and nothing waits for its ack.
                return _VOID if preparing is None else preparing(client_id, message, on)
            case _:
                return ref.await_.flat_map(lambda write: write(client_id, message, on))

    # --- draining -------------------------------------------------------------------------

    def drain(self) -> Effect[None]:
        """Stop taking requests and wait for the server to end, up to the
        termination timeout or until a forced release."""
        core = self.core
        address = self.address
        state = self.state
        assert state is not None
        activation = self

        def body() -> Effect[None]:
            if core.active_servers.get(address.entity_id) is state:
                del core.active_servers[address.entity_id]
            activation.close_latches.closing = True
            core.options.active_teardowns.acquire_entity(address)
            # Resumes its waiters at once, so the closing state is set first.
            activation.retired.open_unsafe()
            core.draining_servers[address.entity_id] = state

            @gen
            def interrupt_and_end():
                for request_id, request in list(activation.active_requests.items()):
                    annotations = request.message.annotations
                    if (
                        request.sent_to is None
                        or request.sent_exit
                        or not annotations.get(InterruptOnTermination)
                        or is_uninterruptible_for_server(annotations)
                    ):
                        continue
                    request.terminating = True
                    yield from state.write(0, rpc_message.Interrupt(request_id), None)
                # A handler this drain waits for may be parked on a request the
                # retired entity will never start, such as its own queued request.
                # Release callers before ``Eof``, which waits for handler acquisition.
                yield from core.options.abandon_undelivered(address, activation.is_delivered)
                yield from state.write(0, rpc_message.Eof(), None)

            graceful = (
                interrupt_and_end.and_then(activation.end_latch.wait())
                # A defect restart that finds the entity retired opens the end
                # latch without building handlers, so the writes may never land.
                .race_first(activation.end_latch.wait())
                .timeout_option(core.config.entity_termination_timeout)
                .interruptible()
            )

            def forget() -> None:
                if core.draining_servers.get(address.entity_id) is state:
                    del core.draining_servers[address.entity_id]

            return (
                graceful.race_first(activation.close_latches.force.wait().interruptible())
                .as_void()
                .ensuring(sync(forget))
            )

        return suspend(body)

    def is_delivered(self, request_id: Snowflake) -> bool:
        request = self.active_requests.get(request_id)
        return request is not None and request.sent_to is not None


def _mailbox_series(
    core: ManagerCore, address: EntityAddress, mailbox: dict[Any, Any]
) -> Registration:
    def get(_: Any) -> GaugeState[int]:
        return GaugeState(len(mailbox))

    return register_unsafe(
        cluster_metrics.entity_mailbox_size.with_attributes(
            {
                "type": core.entity.type,
                "id": address.entity_id,
                "shard": str(address.shard_id),
            }
        ),
        core.context,
        get,
    )


def make_entity(
    core: ManagerCore, address: EntityAddress
) -> Effect[EntityState, EntityNotAssignedToRunner | MailboxFull, Scope]:
    """Start the entity at ``address`` in the current scope."""
    options = core.options

    @gen
    def run():
        if not options.sharding.has_shard_id(address.shard_id):
            return (yield from fail(EntityNotAssignedToRunner(address=address)))
        scope = yield from Scope()

        # Gate the spawn on the runner-wide entity cap. Registering the
        # release must be atomic with taking the slot.
        def admit() -> Effect[None, MailboxFull]:
            if not options.residency.admit_unsafe():
                return fail(MailboxFull(address=address))
            return scope.add_finalizer(lambda _: sync(options.residency.release_unsafe))

        yield from suspend(admit).uninterruptible()
        activation = _Activation(core, address, scope)

        teardowns = core.options.active_teardowns

        # Finalizers run in reverse, so the mailbox series and the resident
        # mailbox are removed only after the drain finalizer below has ended.
        def remove_resident() -> None:
            teardowns.release_entity(address)
            if activation.mailbox_series is not None:
                activation.mailbox_series.remove()
            core.resident_mailboxes.pop(id(activation.active_requests), None)

        yield from scope.add_finalizer(lambda _: sync(remove_resident))

        def closed() -> None:
            activation.close_latches.closed.open_unsafe()
            core.server_close_latches.discard(activation.close_latches)

        yield from scope.add_finalizer(lambda _: sync(closed))
        activation.write_ref = yield from ResourceRef.make(
            scope,
            activation.acquire_server,
            lambda release: teardowns.around_entity(address, release),
        )
        state = EntityState(
            address=address,
            scope=scope,
            active_requests=activation.active_requests,
            write=activation.write,
            keep_alive_latch=activation.keep_alive_latch,
            last_active_check=core.now_millis(),
        )
        activation.state = state
        yield from scope.add_finalizer(lambda _: activation.drain())
        if not options.sharding.has_shard_id(address.shard_id):
            return (yield from fail(EntityNotAssignedToRunner(address=address)))
        # Do not make shard interruption wait for an entity that is still building.
        core.server_close_latches.add(activation.close_latches)
        core.active_servers[address.entity_id] = state
        core.on_activate()
        core.resident_mailboxes[id(activation.active_requests)] = activation.active_requests
        if core.mailbox_metrics:
            activation.mailbox_series = _mailbox_series(core, address, activation.active_requests)
        return state

    return run


__all__ = ["make_entity"]
