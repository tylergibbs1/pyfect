"""pyfect's own checks on Slack message metadata and custom-author posts:
where Python's values differ from JavaScript's, and how every read knows the app's own."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from _slack_fake import AUTH_TEST, BOT_USER_ID, CHANNEL, TEAM, Fake, adapter, slack_layer

import pyfect as fx
from pyfect import testing
from pyfect._core import Effect
from pyfect.chat.chat_error import TooLarge
from pyfect.chat.chat_event import MessageCreated
from pyfect.chat.chat_message import Author
from pyfect.chat.slack import slack_chat
from pyfect.chat.slack._options import SlackPostOptions

type Gen[A] = Generator[Effect[Any, Any, Any], Any, A]

CHANNEL_THREAD = slack_chat.thread(team=TEAM, channel=CHANNEL)
BOT_ID = "B0SELF"


def run(fake: Fake, program: Effect[Any, Any, Any]) -> Effect[Any, Any]:
    return program.pipe(fx.provide(slack_layer(fake)))


def stamped(ts: str, payload: object, **fields: Any) -> dict[str, Any]:
    metadata = {"event_type": "outbox_post", "event_payload": payload}
    return {"ts": ts, "user": BOT_USER_ID, "text": ts, "metadata": metadata, **fields}


@testing.effect
def test_find_posts_compares_payloads_as_json_true_is_not_1_and_a_tuple_is_a_list():
    fake = Fake(
        {
            "auth.test": AUTH_TEST,
            "conversations.history": {
                "ok": True,
                "messages": [
                    stamped("1794509110.000001", {"done": 1, "ids": ["a"]}),
                    stamped("1794509110.000002", {"done": True, "ids": ["a"]}),
                    stamped("1794509110.000003", {"done": 1.0, "ids": ["a"]}),
                ],
            },
        }
    )
    stamp = slack_chat.SlackMetadata("outbox_post", {"done": True, "ids": ("a",)})

    @fx.gen
    def program() -> Gen[None]:
        slack = yield from slack_chat.SlackChat()
        found = yield from slack.find_posts(CHANNEL_THREAD, stamp)
        assert [m.id for m in found] == ["1794509110.000002"]

    return run(fake, program)


@testing.effect
def test_every_read_knows_a_custom_author_post_as_the_apps_own():
    custom: dict[str, Any] = {
        "ts": "1794509110.000001",
        "subtype": "bot_message",
        "bot_id": BOT_ID,
        "username": "Relay",
        "bot_profile": {"name": "The app"},
        "text": "Done",
        "metadata": {"event_type": "outbox_post", "event_payload": {"id": "1"}},
    }
    fake = Fake(
        {
            "auth.test": {**AUTH_TEST, "bot_id": BOT_ID},
            "conversations.history": {"ok": True, "messages": [custom]},
            "conversations.replies": {"ok": True, "messages": [custom]},
        }
    )

    @fx.gen
    def program() -> Gen[None]:
        slack = yield from slack_chat.SlackChat()
        assert (yield from slack.bot_id) == BOT_ID
        (found,) = yield from slack.find_posts(
            CHANNEL_THREAD, slack_chat.SlackMetadata("outbox_post", {"id": "1"})
        )
        own = Author(id=BOT_USER_ID, name="Relay", is_bot=True, is_self=True)
        assert found.author == own
        chat_adapter = yield from adapter
        (read,) = yield from chat_adapter.history(
            CHANNEL_THREAD, direction="backward"
        ).run_collect()
        assert read.author == own
        fetched = yield from chat_adapter.fetch_message(CHANNEL_THREAD, custom["ts"])
        assert fetched.author == own

    return run(fake, program)


@testing.effect
def test_bot_id_is_none_when_auth_test_has_none():
    @fx.gen
    def program() -> Gen[None]:
        slack = yield from slack_chat.SlackChat()
        assert (yield from slack.bot_id) is None

    return run(Fake({"auth.test": AUTH_TEST}), program)


@testing.effect
def test_metadata_too_large_is_too_large_with_no_subject():
    fake = Fake({"chat.postMessage": {"ok": False, "error": "metadata_too_large"}})

    @fx.gen
    def program() -> Gen[None]:
        slack = yield from adapter
        error = yield from (
            slack.post(CHANNEL_THREAD, markdown="Answer")
            .pipe(
                slack_chat.with_post_options(
                    SlackPostOptions(metadata=slack_chat.SlackMetadata("big", {"x": "y"}))
                )
            )
            .flip()
        )
        assert isinstance(error.reason, TooLarge)
        assert (error.reason.subject, error.reason.detail) == (None, "metadata_too_large")

    return run(fake, program)


def test_metadata_is_none_without_an_event_type_or_a_payload() -> None:
    message = slack_chat.normalize(
        {
            "type": "event_callback",
            "team_id": TEAM,
            "event": {
                "type": "message",
                "channel": CHANNEL,
                **stamped("1794509110.000001", None),
            },
        },
        team_id=TEAM,
        bot_user_id=BOT_USER_ID,
    )
    (event,) = message
    assert isinstance(event, MessageCreated)
    assert slack_chat.metadata(event.message) is None
