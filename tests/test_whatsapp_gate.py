"""Roadmap Phase 10: a WhatsApp send needs the same human yes a Gmail send needs.

Nothing outside this module imports `whatsapp_tool` today -- no tool row reaches it
from the model -- so these legs drive the function directly rather than a call the
model can make. The gate sits at that boundary on purpose: when a row is eventually
added, the ask comes with it instead of being something the next author remembers.

`_get_browser` is the seam. Patched, no leg here can open a Chrome window, load
web.whatsapp.com, or message anyone, and "the browser was never asked for" is the
assertion that proves the gate ran.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import kali_bus
import whatsapp_tool


class WhatsAppSendGateTests(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.dialog = []
        patch = mock.patch.object(whatsapp_tool, "_get_browser",
                                  side_effect=self._no_browser)
        patch.start()
        self.addCleanup(patch.stop)

    def _no_browser(self):
        self.asked.append(1)
        return None

    def approve(self, answer):
        def _ask(objective, actions, kind="action", timeout=120):
            self.dialog.append((kind, objective, actions))
            return answer

        patch = mock.patch.object(kali_bus, "request_action_approval",
                                  side_effect=_ask)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_plain_call_previews_and_never_asks_for_a_browser(self):
        out = whatsapp_tool.send_message("Ali", "hello there")
        self.assertIn("Not sent", out)
        self.assertIn("hello there", out)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.dialog, [])

    def test_the_preview_tells_the_caller_how_to_ask(self):
        self.assertIn("execute=True",
                      whatsapp_tool.send_message("Ali", "hello there"))

    def test_an_execute_with_nothing_listening_sends_nothing(self):
        # The fail-closed half of §7.3, driven through the real relay rather than a
        # recorder: no listener means no dialog was ever shown.
        with mock.patch.object(kali_bus, "_listener", None):
            out = whatsapp_tool.send_message("Ali", "hello there", execute=True)
        self.assertIn("not approved", out)
        self.assertEqual(self.asked, [])

    def test_a_denial_asks_once_and_opens_nothing(self):
        self.approve(False)
        out = whatsapp_tool.send_message("Ali", "hello there", execute=True)
        self.assertIn("not approved", out)
        self.assertEqual(len(self.dialog), 1)
        self.assertEqual(self.asked, [])

    def test_an_approval_is_the_only_way_past_the_gate(self):
        self.approve(True)
        out = whatsapp_tool.send_message("Ali", "hello there", execute=True)
        # The recorder hands back no driver, so arriving at this sentence is the proof
        # that the yes was taken and the send path was entered.
        self.assertEqual(out, "ERROR: Could not start browser.")
        self.assertEqual(self.asked, [1])

    def test_the_dialog_names_the_channel_and_carries_the_text(self):
        self.approve(True)
        whatsapp_tool.send_message("Ali", "hello there", execute=True)
        kind, objective, actions = self.dialog[0]
        self.assertEqual(kind, "whatsapp")
        self.assertIn("Ali", objective)
        self.assertIn("hello there", repr(actions))

    def test_an_empty_field_is_refused_before_anything_else(self):
        # The relay must not open a window to ask permission to send nothing.
        self.approve(True)
        for args in (("", "hello"), ("Ali", ""), ("Ali", None)):
            with self.subTest(args=args):
                self.assertIn("ERROR",
                              whatsapp_tool.send_message(*args, execute=True))
        self.assertEqual(self.dialog, [])
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
