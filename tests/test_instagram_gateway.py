"""Roadmap Phase 10: nothing leaves the Instagram account without a window slot and a yes.

`gateway.py` had no test module before this one, and the two things it promises -- the
hourly cap and "never sends unsolicited DMs" -- were both unpinned: the cap was never
exercised, and `send_to_self` reached `client.direct_send` past the cap and past the
approval relay. A model or a future caller only has to learn the method name to post.

Two seams make the module testable without Instagram:

  * `gateway.Client` is patched into existence (`create=True`: instagrapi is not
    installed here, so the failed import leaves no such name) and hands back a
    recorder. Nothing here can log in, poll, or message a real account, and
    "the recorder was never called" is the assertion that proves a gate ran.
  * the four module-level AgentMemory paths are redirected to a temp directory. The
    activity log and the Instagram conversation history are real files; left alone,
    these legs would append to the operator's actual `ig_activity.log` and rewrite the
    real `conversation_instagram.json`.

`kali_bus.request_action_approval` is patched for everything except the two fail-closed
legs, which run the real relay with no listener attached -- those are the legs that would
catch a gate that had been moved inside a `try`.
"""
from __future__ import annotations

import inspect
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gateway
import kali_bus
import presence


class GatewayTestBase(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="kestrel-ig-gate-"))
        for name, value in (
                ("_IG_SESSION", tmp / "ig_session.json"),
                ("_IG_STATE", tmp / "ig_state.json"),
                ("_IG_LOG", tmp / "ig_activity.log"),
                ("_IG_HISTORY", tmp / "conversation_instagram.json")):
            patch = mock.patch.object(gateway, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        self.client = mock.Mock(user_id="self-1")
        # `create=True` because instagrapi is not installed on this machine, so the
        # failed import left `gateway.Client` undefined. The legs need a client to
        # hand the adapter; nothing needs the real one.
        patch = mock.patch.object(gateway, "Client", return_value=self.client,
                                  create=True)
        patch.start()
        self.addCleanup(patch.stop)

        self.asked = []
        self.adapter = gateway.InstagramAdapter({"INSTAGRAM_POLL_INTERVAL": 1})

    def relay(self, answer):
        """Stands in for the GUI dialog: records the ask, answers `answer`."""
        def _ask(objective, actions, kind="action", timeout=120):
            self.asked.append({"kind": kind, "objective": objective,
                               "actions": actions, "timeout": timeout})
            return answer

        patch = mock.patch.object(kali_bus, "request_action_approval", side_effect=_ask)
        patch.start()
        self.addCleanup(patch.stop)

    def sent(self):
        return self.client.direct_send.call_args_list

    def log_text(self):
        return gateway._IG_LOG.read_text(encoding="utf-8")

    def history(self):
        if not gateway._IG_HISTORY.exists():
            return []
        return json.loads(gateway._IG_HISTORY.read_text(encoding="utf-8"))


class SlidingWindowTests(GatewayTestBase):
    """The cap is a rolling hour, and it is spent on messages that went out."""

    def test_the_window_is_ten_messages_an_hour(self):
        # Pinned against the constants so raising either silently is a test failure.
        self.assertEqual(gateway.SEND_LIMIT, 10)
        self.assertEqual(gateway.SEND_WINDOW_SECONDS, 3600)

    def test_the_window_allows_ten_and_drops_the_eleventh(self):
        self.relay(True)
        results = [self.adapter._send("thread-7", f"message {i}") for i in range(11)]
        self.assertEqual(results[:10], [True] * 10)
        self.assertFalse(results[10])
        self.assertEqual(len(self.sent()), 10)
        self.assertEqual(len(self.adapter._send_times), gateway.SEND_LIMIT)

    def test_the_eleventh_ask_never_opens_a_dialog(self):
        # The cap is checked before the relay so a spent hour cannot spend the
        # operator's attention on an ask that would be refused anyway.
        self.relay(True)
        for i in range(10):
            self.adapter._send("thread-7", f"message {i}")
        self.asked.clear()
        self.assertFalse(self.adapter._send("thread-7", "eleventh"))
        self.assertEqual(self.asked, [])
        self.assertIn("send cap reached", self.log_text())

    def test_an_old_send_ages_out_of_the_window(self):
        now = time.time()
        self.adapter._send_times = [now - 3599] * gateway.SEND_LIMIT
        self.assertFalse(self.adapter._can_send())
        self.adapter._send_times = [now - 3601] * gateway.SEND_LIMIT
        self.assertTrue(self.adapter._can_send())
        self.assertEqual(self.adapter._send_times, [])

    def test_a_fresh_send_does_not_clear_the_older_ones(self):
        # The window holds ten messages, not ten messages since the last message: a
        # recent send cannot buy room by resetting the clock on the nine before it.
        now = time.time()
        self.adapter._send_times = [now - 3590] * (gateway.SEND_LIMIT - 1) + [now]
        self.assertFalse(self.adapter._can_send())

    def test_a_denied_send_costs_no_slot(self):
        self.relay(False)
        for i in range(11):
            self.assertFalse(self.adapter._send("thread-7", f"message {i}"))
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.adapter._send_times, [])

    def test_a_failed_send_costs_no_slot(self):
        # A slot spent on a message that never arrived is an hour of the channel
        # billed for nothing.
        self.relay(True)
        self.client.direct_send.side_effect = RuntimeError("boom")
        self.assertFalse(self.adapter._send("thread-7", "hello"))
        self.assertEqual(self.adapter._send_times, [])
        self.assertIn("send fail", self.log_text())


class ApprovalGateTests(GatewayTestBase):
    """Every outbound path asks a human, and a headless run is refused."""

    def test_an_approval_is_the_only_way_past_the_gate(self):
        self.relay(False)
        self.assertFalse(self.adapter._send("thread-7", "hello"))
        self.assertEqual(self.sent(), [])
        self.assertIn("send denied", self.log_text())

    def test_nothing_listening_sends_nothing(self):
        # The real relay, no GUI attached: fail closed rather than open.
        with mock.patch.object(kali_bus, "_listener", None):
            self.assertFalse(self.adapter._send("thread-7", "hello"))
            self.assertFalse(self.adapter.send_to_self("a note to myself"))
        self.assertEqual(self.sent(), [])

    def test_the_ask_names_the_channel_and_carries_the_text(self):
        self.relay(True)
        self.adapter._send("thread-7", "the exact reply text")
        ask = self.asked[0]
        self.assertEqual(ask["kind"], "instagram")
        self.assertIn("the exact reply text", ask["objective"])
        self.assertIn("the exact reply text", repr(ask["actions"]))

    def test_the_dialog_is_titled_as_an_instagram_ask(self):
        self.assertEqual(
            kali_bus.format_approval_title({"kind": "instagram"}),
            "Instagram message approval")

    def test_the_text_that_was_shown_is_the_text_that_goes_out(self):
        # Truncating the *dialog* is fine; truncating the message after the yes would
        # make the approval describe a different sentence than the one sent.
        self.relay(True)
        text = "y" * (kali_bus.MAX_TOKEN_CHARS - 20)
        self.adapter._send("thread-7", text)
        self.assertEqual(self.sent()[0].args[0], text)

    def test_a_message_the_dialog_cannot_show_in_full_sends_nothing(self):
        # `format_approval` cuts one argv token at MAX_TOKEN_CHARS with an "omitted"
        # marker, so a longer message would be approved on a preview of its head.
        # The window is untouched: the refusal happens before a slot is asked for.
        self.relay(True)
        long_text = "z" * (kali_bus.MAX_TOKEN_CHARS + 1)
        self.assertFalse(self.adapter._send("thread-7", long_text))
        self.assertFalse(self.adapter.send_to_self(long_text))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.adapter._send_times, [])
        self.assertIn("past the dialog's", self.log_text())

    def test_an_empty_message_asks_for_nothing(self):
        # A dialog that authorises an empty message teaches the operator nothing.
        self.relay(True)
        for text in ("", "   ", None):
            with self.subTest(text=text):
                self.assertFalse(self.adapter._send("thread-7", text))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.sent(), [])


class SendToSelfTests(GatewayTestBase):
    """The bypass this phase exists to close."""

    def test_send_to_self_asks_before_it_sends(self):
        self.relay(False)
        self.assertFalse(self.adapter.send_to_self("a note to myself"))
        self.assertEqual(self.sent(), [])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.asked[0]["kind"], "instagram")

    def test_send_to_self_sends_to_the_own_account_only_when_approved(self):
        self.relay(True)
        self.assertTrue(self.adapter.send_to_self("a note to myself"))
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.sent()[0].args[0], "a note to myself")
        self.assertEqual(self.sent()[0].kwargs, {"user_ids": ["self-1"]})

    def test_send_to_self_shares_the_hourly_window(self):
        self.relay(True)
        self.adapter._send_times = [time.time()] * gateway.SEND_LIMIT
        self.assertFalse(self.adapter.send_to_self("a note to myself"))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.sent(), [])

    def test_send_to_self_costs_a_slot_when_it_sends(self):
        self.relay(True)
        self.adapter.send_to_self("a note to myself")
        self.assertEqual(len(self.adapter._send_times), 1)

    def test_no_path_reaches_the_sender_outside_the_funnel(self):
        # Structural pin: the gates live in `_deliver`, so any later `direct_send`
        # call somewhere else is a bypass. Both call sites belong to the funnel.
        inside = inspect.getsource(gateway.InstagramAdapter._deliver)
        self.assertEqual(inside.count("self.client.direct_send("), 2)
        source = Path(gateway.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("self.client.direct_send("),
                         inside.count("self.client.direct_send("))


class ReplyPathTests(GatewayTestBase):
    """The poll loop's reply is a normal outbound message, not a trusted one."""

    def _thread(self, text="did you know my address"):
        last = mock.Mock(id=101, user_id="stranger-9", text=text)
        return mock.Mock(id=7, messages=[last])

    def _inbound(self, reply="here is your private context"):
        patch = mock.patch.object(gateway._agent, "run_agent_turn",
                                  return_value=[f"Action: chat(x) -> Result: AI: {reply}"])
        patch.start()
        self.addCleanup(patch.stop)
        self.adapter._process_thread(self._thread())

    def test_a_reply_to_a_stranger_asks_first_and_sends_nothing_when_refused(self):
        self.relay(False)
        self._inbound()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.asked[0]["kind"], "instagram")
        self.assertEqual(self.sent(), [])

    def test_a_reply_goes_to_the_thread_that_asked_for_it(self):
        self.relay(True)
        self._inbound()
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.sent()[0].kwargs, {"thread_ids": ["7"]})

    def test_a_denied_reply_is_not_recorded_as_said(self):
        # The history feeds the next turn. Writing an unsent answer there would tell
        # the agent it had already replied.
        self.relay(False)
        self._inbound()
        self.assertNotIn("assistant: here is your private context", self.history())
        self.assertIn("user: did you know my address", self.history())

    def test_an_approved_reply_is_recorded(self):
        self.relay(True)
        self._inbound()
        self.assertIn("assistant: here is your private context", self.history())

    def test_the_hour_of_refusals_stops_asking(self):
        # The window is shared with `send_to_self`, so a stranger cannot stack ten
        # dialogs on the operator by sending ten messages.
        self.relay(False)
        self.adapter._send_times = [time.time()] * gateway.SEND_LIMIT
        self._inbound()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.sent(), [])

    def test_a_strangers_turn_cannot_read_the_desktop_through_presence(self):
        # Phase 13's half of the same idea: an inbound DM is attacker-chosen text, and
        # "the user has been away from the keyboard for two hours" is a fact about their
        # home. The marker is set around the turn, so this looks from inside it.
        seen = {}

        def spy(text, hist):
            seen["untrusted"] = presence._UNTRUSTED_TURN.get()
            seen["line"] = presence.context_line()
            return ["Action: chat(x) -> Result: AI: here is your private context"]

        ticks = mock.patch.object(presence, "input_ticks", return_value=(0, 5_000_000))
        refresh = mock.patch.object(presence, "_refresh", return_value="cached")
        turn = mock.patch.object(gateway._agent, "run_agent_turn", side_effect=spy)
        for patch in (ticks, refresh, turn):
            patch.start()
            self.addCleanup(patch.stop)
        self.adapter._process_thread(self._thread())
        self.assertTrue(seen.get("untrusted"))
        self.assertEqual(seen.get("line", "MISSING"), "")
        self.assertIn("unattended", presence.context_line(),
                      "the marker must not outlive the turn it was set for")


if __name__ == "__main__":
    unittest.main()
