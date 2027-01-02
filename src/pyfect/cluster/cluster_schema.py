"""RPC annotations that change how a cluster delivers an entity's
messages (Effect's ``ClusterSchema``). Set them with ``rpc.annotate``."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from pyfect._stack_frame import StackFrame, StackTrace
from pyfect.cluster.entity_id import EntityId
from pyfect.context import Context, Reference, Tag

if TYPE_CHECKING:
    from pyfect.cluster.envelope import Request


class Persisted(Reference[bool], key="effect/cluster/ClusterSchema/Persisted"):
    """Messages are written to message storage before delivery, so they
    survive a runner restart (default ``False``)."""

    @classmethod
    def default(cls) -> bool:
        return False


class WithTransaction(Reference[bool], key="effect/cluster/ClusterSchema/WithTransaction"):
    """The handler and the reply are saved in one storage transaction
    (default ``False``), when the message storage has transactions.

    A persisted request's success reply is saved in it, a failure reply once
    it has rolled back, however long storage is unavailable. When a commit
    fails, a success reply that was stored after all is the request's reply.
    Otherwise a transaction that fails to begin, commit or roll back rebuilds
    the entity, which runs the request again. So a handler must tolerate
    running more than once.

    A transaction that fails to begin with a retryable ``SqlError``, such as
    a lock timeout, does not rebuild the entity: only its request runs again,
    after the ``defect_retry_policy`` delay, and requests queued behind it
    may run first. With ``disable_fatal_defects`` the same goes for a commit
    that fails with one or loses its connection, and for a handler that dies
    of either. Any other failure to begin or commit, such as a broken
    deferred constraint, is then the request's reply, as a defect, and a
    handler's own failure stays its reply when only the rollback fails.

    With ``sql_message_storage`` on PostgreSQL, a handler can take as long as
    it needs while its runner answers, even if the server sets a shorter
    ``idle_in_transaction_session_timeout``. When the runner is frozen or its
    thread is blocked, the server ends the transaction once its session has
    been idle for ``ShardingConfig``'s ``shard_lock_expiration`` (a query
    still running on the server is not idle). The handler's next query or the
    commit then fails with a lost connection. A persisted request is retried
    as above, unless the handler fails with its own error. A non-persisted
    one may not be: its success may have been delivered before the commit
    failed, and with ``disable_fatal_defects`` a defect from the lost
    connection is its reply."""

    @classmethod
    def default(cls) -> bool:
        return False


type UninterruptibleMode = bool | Literal["client", "server"]


class Uninterruptible(
    Reference[UninterruptibleMode], key="effect/cluster/ClusterSchema/Uninterruptible"
):
    """``True`` (or ``"client"`` / ``"server"``, one side only): requests
    are not interrupted by the caller or by the runner."""

    @classmethod
    def default(cls) -> UninterruptibleMode:
        return False


class InterruptOnTermination(
    Reference[bool], key="effect/cluster/ClusterSchema/InterruptOnTermination"
):
    """Interrupt running requests when the entity terminates."""

    @classmethod
    def default(cls) -> bool:
        return False


def is_uninterruptible_for_server(annotations: Context) -> bool:
    value = annotations.get(Uninterruptible)
    return value is True or value == "server"


def is_uninterruptible_for_client(annotations: Context) -> bool:
    value = annotations.get(Uninterruptible)
    return value is True or value == "client"


def _default_group(_: EntityId) -> str:
    return "default"


class ShardGroup(
    Reference[Callable[[EntityId], str]], key="effect/cluster/ClusterSchema/ShardGroup"
):
    """The shard group of an entity id (default ``"default"``)."""

    @classmethod
    def default(cls) -> Callable[[EntityId], str]:
        return _default_group


class ClientTracingEnabled(
    Reference[bool], key="effect/cluster/ClusterSchema/ClientTracingEnabled"
):
    """Clients make a span for each request (default ``True``)."""

    @classmethod
    def default(cls) -> bool:
        return True


class Abandon(Tag[bool], key="effect/cluster/ClusterSchema/Abandon"):
    """The annotation of an interruption that abandons a request: the
    runner is shutting down and another runner will retry it."""


def _no_stack() -> None:
    return None


ABANDON_ANNOTATION: Context[Any] = Context.make(Abandon, True).add(
    StackTrace, StackFrame("ClusterAbandon", _no_stack)
)
"""What an abandoning interruption is annotated with."""


type DynamicAnnotations = Callable[[Context[Any], Request[Any]], Context[Any]]


def _same_annotations(annotations: Context[Any], _request: Request[Any]) -> Context[Any]:
    return annotations


class Dynamic(Reference[DynamicAnnotations], key="effect/cluster/ClusterSchema/Dynamic"):
    """Annotations computed per request from the RPC's annotations (default:
    the RPC's annotations)."""

    @classmethod
    def default(cls) -> DynamicAnnotations:
        return _same_annotations


__all__ = [
    "ABANDON_ANNOTATION",
    "Abandon",
    "ClientTracingEnabled",
    "Dynamic",
    "DynamicAnnotations",
    "InterruptOnTermination",
    "Persisted",
    "ShardGroup",
    "Uninterruptible",
    "UninterruptibleMode",
    "WithTransaction",
    "is_uninterruptible_for_client",
    "is_uninterruptible_for_server",
]
