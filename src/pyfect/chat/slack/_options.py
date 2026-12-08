"""The scoped Slack post options."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from typing import Literal

from pyfect._json_value import JsonValue
from pyfect.chat.slack._escape import NOBODY, Notify
from pyfect.context import Reference

type SessionStatus = Literal["active", "processing", "suspended", "closed"]


@dataclass(frozen=True, slots=True)
class SlackMetadata:
    """Message metadata as Slack stores it: an event type and a JSON
    payload. Every app and member of the workspace can read it, so it holds
    no secret."""

    event_type: str
    payload: Mapping[str, JsonValue]


@dataclass(frozen=True, slots=True)
class SlackAuthor:
    """A custom sender: the name, and an avatar URL."""

    name: str
    icon_url: str | None = None


@dataclass(frozen=True, kw_only=True)
class SlackPostOptions:
    """Slack options for every write inside an effect; ``None`` leaves a
    field as the enclosing options set it.

    - ``notify_users``, ``notify_groups`` and ``notify_broadcast``: which
      mention tokens may notify. Default: none.
    - ``unfurl``: link and media previews on ``post``. Default false, which
      sends ``unfurl_links`` and ``unfurl_media`` both false. ``chat.update``
      has no unfurl parameter, and Slack disables unfurling in a stream.
    - ``native_stream``: default true where the workspace supports it.
    - ``recipient_team_id``: for a Connect channel, where the recipient is
      on another team.
    - ``session_status_at_end``: the agent session status at a normal end of
      a native stream. Default ``"active"``.
    - ``metadata``: sent as ``metadata`` (``event_type``, ``event_payload``)
      on ``post`` and ``edit``; an edit without it keeps the message's.
      ``chat_markdown.stream`` posts and edits instead of streaming natively
      while it is set, each part carrying it from its first write. Slack's
      ``metadata_too_large`` is ``TooLarge``. Read it back with
      ``slack_chat.metadata``, and find a stamped post with
      ``SlackChatService.find_posts``.
    - ``author``: a custom sender name and avatar, sent as ``username`` and
      ``icon_url`` on ``post`` and a native stream's start (edits keep the
      sender); it needs the ``chat:write.customize`` scope. Slack has no
      ``chat.delete`` for these posts, so a post with files whose attach
      fails may leave the message (``attach_failed_message_left``). Slack
      sends these posts with the app's ``bot_id`` and no ``user``; until
      0.8.0 the adapter's reads and events give them that ``bot_id`` as the
      author, not ``is_self`` (``find_posts`` and ``normalize`` with
      ``bot_id`` know them).
    - ``blocks``: Block Kit blocks after the adapter's ``markdown`` and
      ``actions`` blocks on ``post`` and ``edit``. More than 50 blocks in
      all fail ``TooLarge`` (detail ``msg_blocks_too_many``) before the
      call. Splitting a reply does not reserve room for them, and an edit
      without them removes them, so scope them to the write that needs
      them. ``chat_markdown.stream`` does not stream natively while they
      are set and not empty. They alone do not make a message: it still
      needs Markdown, actions or files.
    """

    notify_users: Sequence[str] | None = None
    notify_groups: Sequence[str] | None = None
    notify_broadcast: bool | None = None
    unfurl: bool | None = None
    native_stream: bool | None = None
    recipient_team_id: str | None = None
    session_status_at_end: SessionStatus | None = None
    metadata: SlackMetadata | None = None
    author: SlackAuthor | None = None
    blocks: Sequence[Mapping[str, object]] | None = None

    def merge(self, inner: SlackPostOptions) -> SlackPostOptions:
        """These options with ``inner``'s set fields winning."""
        changes: dict[str, object] = {
            field.name: value
            for field in fields(inner)
            if (value := getattr(inner, field.name)) is not None
        }
        return replace(self, **changes)

    @property
    def notify(self) -> Notify:
        """Who a post may notify."""
        if self.notify_users is None and self.notify_groups is None and not self.notify_broadcast:
            return NOBODY
        return Notify(
            users=tuple(self.notify_users or ()),
            groups=tuple(self.notify_groups or ()),
            broadcast=self.notify_broadcast is True,
        )


class CurrentPostOptions(Reference[SlackPostOptions], key="@effect/chat-slack/CurrentPostOptions"):
    """The Slack post options in scope."""

    @classmethod
    def default(cls) -> SlackPostOptions:
        return SlackPostOptions()
