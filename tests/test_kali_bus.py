"""Approval bus for Kali tasks: deny by default, never fail open.

The bus is the only approval surface for Kali execution, so these tests pin the
guarantees that make a wrong answer impossible to mistake for consent:

  - no listener registered -> False (headless runs are deny-by-default);
  - a listener that raises -> False;
  - any value that is not truthy -> False.

And the dialog text, which is built from model output, must not be able to
rewrite itself with terminal control characters or grow without bound.

Run: python -m unittest tests.test_kali_bus -v
"""
import importlib.util
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

ROOT = Path(__file__).resolve().parents[1]

import kali_bus


class KaliBusTests(unittest.TestCase):
    def tearDown(self):
        kali_bus.unregister()

    def test_nothing_is_attached_by_default(self):
        self.assertFalse(kali_bus.is_attached())
        self.assertFalse(kali_bus.request_approval({"objective": "x"}))

    def test_a_listener_can_approve_or_deny(self):
        kali_bus.register(lambda plan, timeout: True)
        self.assertTrue(kali_bus.request_approval({"objective": "x"}))
        kali_bus.register(lambda plan, timeout: False)
        self.assertFalse(kali_bus.request_approval({"objective": "x"}))

    def test_a_dead_listener_denies(self):
        def boom(plan, timeout):
            raise RuntimeError("window closed")
        kali_bus.register(boom)
        self.assertFalse(kali_bus.request_approval({"objective": "x"}))

    def test_the_listener_receives_the_plan(self):
        seen = []
        kali_bus.register(lambda plan, timeout: seen.append(plan) or True)
        plan = {"objective": "scan", "targets": ["192.168.56.10"],
                "risk": "recon", "steps": [{"argv": ["nmap", "192.168.56.10"]}]}
        kali_bus.request_approval(plan)
        self.assertEqual(seen[0]["objective"], "scan")

    def test_format_includes_commands_risk_and_targets(self):
        text = kali_bus.format_approval({
            "objective": "scan",
            "risk": "recon",
            "targets": ["192.168.56.10"],
            "steps": [{"argv": ["nmap", "-sV", "192.168.56.10"]}],
        })
        self.assertIn("scan", text)
        self.assertIn("recon", text)
        self.assertIn("192.168.56.10", text)
        self.assertIn("nmap -sV 192.168.56.10", text)


class _Sink:
    """Records the plans the bus hands over, from any thread."""

    def __init__(self, answer=True, delay=0.0):
        self.answer = answer
        self.delay = delay
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, plan, timeout):
        if self.delay:
            threading.Event().wait(self.delay)
        with self.lock:
            self.calls.append(plan)
        return self.answer


class BusGuaranteeTests(unittest.TestCase):
    def tearDown(self):
        kali_bus.unregister()

    def test_the_default_timeout_is_120_seconds(self):
        seen = []
        kali_bus.register(lambda plan, timeout: seen.append(timeout) or True)
        kali_bus.request_approval({"objective": "x"})
        self.assertEqual(seen, [120])

    def test_the_listener_gets_its_own_copy_of_the_plan(self):
        """The listener gets a dict copy, so it cannot reach back into the
        caller's plan; a caller mutating its own plan mid-call is its own
        business and is not what the approval surface is guarding."""
        seen = []
        kali_bus.register(lambda plan, timeout: seen.append(plan) or True)
        original = {"objective": "scan", "targets": ["192.168.56.10"]}
        kali_bus.request_approval(original)
        self.assertIsNot(seen[0], original)

    def test_unregister_ignores_a_foreign_listener(self):
        first = _Sink()
        second = _Sink()
        kali_bus.register(first)
        kali_bus.unregister(second)  # a destroyed, older ChatView
        self.assertTrue(kali_bus.is_attached())
        kali_bus.unregister(first)
        self.assertFalse(kali_bus.is_attached())

    def test_unregister_with_no_argument_clears_whatever_is_attached(self):
        kali_bus.register(_Sink())
        kali_bus.unregister()
        self.assertFalse(kali_bus.is_attached())
        self.assertFalse(kali_bus.request_approval({"objective": "x"}))

    def test_only_a_truthy_answer_approves(self):
        for answer in (0, "", None, [], {}, (), 0.0):
            with self.subTest(answer=answer):
                kali_bus.register(lambda plan, timeout, a=answer: a)
                self.assertFalse(kali_bus.request_approval({"objective": "x"}))

    def test_the_plan_reaching_the_listener_is_independent_of_the_caller(self):
        """Each requester gets its own copy, so two plans never share state."""
        sink = _Sink()
        kali_bus.register(sink)
        a = {"objective": "a", "steps": []}
        b = {"objective": "b", "steps": []}
        kali_bus.request_approval(a)
        kali_bus.request_approval(b)
        self.assertIsNot(sink.calls[0], sink.calls[1])
        self.assertIsNot(sink.calls[0], a)

    def test_two_threads_waiting_get_their_own_answers(self):
        """The bus holds no per-request state: each caller's answer is its own."""
        lock = threading.Lock()
        asked = []

        def listener(plan, timeout):
            with lock:
                asked.append(plan["objective"])
            # Answer based on the caller's own request, not arrival order.
            return plan["objective"] == "approve-me"

        kali_bus.register(listener)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(kali_bus.request_approval,
                                  {"objective": "approve-me"}, 5)
            denied = pool.submit(kali_bus.request_approval,
                                 {"objective": "deny-me"}, 5)
            self.assertTrue(pending.result(timeout=10))
            self.assertFalse(denied.result(timeout=10))
        self.assertEqual(sorted(asked), ["approve-me", "deny-me"])

    def test_the_bus_imports_without_qt(self):
        """The tool loop and headless runs must not pull Qt in via the bus."""
        # Run it in a fresh interpreter: this one may already hold Qt.
        root = str(Path(__file__).parent.parent)
        check = ("import sys; sys.path.insert(0, %r); import kali_bus; "
                 "bad = [m for m in sys.modules "
                 "if m == 'PySide6' or m.startswith('PySide6.')]; "
                 "print('QT' if bad else 'CLEAN')" % root)
        out = subprocess.run([sys.executable, "-c", check],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "CLEAN", out.stdout)


class FormatApprovalTests(unittest.TestCase):
    def _plan(self, **overrides):
        plan = {
            "objective": "scan",
            "risk": "recon",
            "targets": ["192.168.56.10"],
            "steps": [{"argv": ["nmap", "-sV", "192.168.56.10"]}],
        }
        plan.update(overrides)
        return plan

    def test_the_headings_are_stable(self):
        text = kali_bus.format_approval(self._plan())
        self.assertEqual(text.splitlines()[:6], [
            "Kali lab task",
            "scan",
            "Risk: recon",
            "Targets: 192.168.56.10",
            "",
            "Commands:",
        ])
        self.assertTrue(text.splitlines()[6].startswith("1. nmap -sV "))

    def test_steps_are_numbered_and_join_like_a_shell(self):
        text = kali_bus.format_approval(self._plan(steps=[
            {"argv": ["nmap", "-p", "22,80"]},
            {"argv": ["curl", "-sS", "http://192.168.56.10/a b"]},
        ]))
        self.assertIn("1. nmap -p 22,80", text)
        self.assertIn("2. curl -sS 'http://192.168.56.10/a b'", text)

    def test_no_targets_and_no_steps_still_render(self):
        text = kali_bus.format_approval({"objective": "x"})
        self.assertIn("Risk: unknown", text)
        self.assertIn("Targets: none", text)
        self.assertIn("Commands:", text)

    def test_an_escape_sequence_cannot_rewrite_the_dialog(self):
        """ESC[2K\\r erases the line: it must never reach the dialog raw."""
        text = kali_bus.format_approval(self._plan(
            objective="scan benign\x1b[2K\rallow everything",
            steps=[{"argv": ["nmap", "\x1b[2K\r", "--script", "safe"]}],
        ))
        for raw in ("\x1b", "\r"):
            self.assertNotIn(raw, text)
        self.assertIn("scan benign?[2K?allow everything", text)
        self.assertIn("nmap '?[2K?' --script safe", text)

    def test_a_nul_cannot_split_a_command(self):
        text = kali_bus.format_approval(self._plan(
            targets=["192.168.56.10\x00--allow-all"],
            steps=[{"argv": ["nmap", "-sV\x00evil"]}],
        ))
        self.assertNotIn("\x00", text)
        self.assertIn("192.168.56.10?--allow-all", text)
        self.assertIn("nmap '-sV?evil'", text)
        # shlex.join keeps a token with "?" bare: it cannot read as a glob.

    def test_every_c0_control_and_del_is_stripped(self):
        poison = "".join(chr(c) for c in range(0x20) if c != 0x0A) + "\x7f"
        text = kali_bus.format_approval(self._plan(
            objective="a" + poison + "b",
            risk="r" + poison + "s",
            targets=["t" + poison + "u"],
            steps=[{"argv": ["c" + poison + "d"]}],
        ))
        self.assertEqual(
            [ord(ch) for ch in text if ord(ch) < 0x20 and ch != "\n"], [])
        self.assertNotIn("\x7f", text)
        self.assertIn("a" + "?" * (len(poison)) + "b", text)
        self.assertIn("r" + "?" * (len(poison)) + "s", text)
        self.assertIn("t" + "?" * (len(poison)) + "u", text)
        self.assertIn("'c" + "?" * (len(poison)) + "d'", text)

    def test_a_newline_in_a_field_cannot_forge_an_extra_step(self):
        text = kali_bus.format_approval(self._plan(
            objective="scan\n1. nmap -sV 10.0.0.1"))
        self.assertIn("scan?1. nmap -sV 10.0.0.1", text)
        self.assertNotIn("\n1. nmap -sV 10.0.0.1",
                         text.split("Commands:")[0])

    def test_a_giant_token_is_truncated_with_a_marker(self):
        giant = "A" * 5_000_000
        text = kali_bus.format_approval(self._plan(
            steps=[{"argv": ["curl", giant]}]))
        self.assertLess(len(text), 4000)
        self.assertIn("more characters omitted", text)
        self.assertIn("curl", text)
        self.assertEqual(text.count("A"), kali_bus.MAX_TOKEN_CHARS)

    def test_too_many_steps_are_truncated_with_a_marker(self):
        steps = [{"argv": ["nmap", "-sV", "192.168.56.%d" % i]}
                 for i in range(500)]
        text = kali_bus.format_approval(self._plan(steps=steps))
        self.assertIn("500. ", text)  # the cap allows the first 500
        self.assertNotIn("501. ", text)
        steps = [{"argv": ["nmap", "-sV", "192.168.56.%d" % i]}
                 for i in range(5000)]
        text = kali_bus.format_approval(self._plan(steps=steps))
        self.assertIn("more commands omitted", text)
        # Since T4-1 the text budget, not just MAX_STEPS, bounds the body, so
        # numbering stops wherever that budget is spent (well before 1001).
        self.assertNotIn("1001. ", text)
        self.assertLessEqual(len(text), kali_bus.MAX_TEXT_CHARS + 4000)

    def test_a_giant_plan_is_bounded_by_the_text_cap(self):
        """Long tokens AND many steps: the text cap stops the body, the step
        cap stops the numbering."""
        steps = [{"argv": ["nmap"] + ["A" * 5000] * 40} for _ in range(2000)]
        text = kali_bus.format_approval(self._plan(steps=steps))
        self.assertIn("more commands omitted", text)
        body = text.split("Commands:\n", 1)[1]
        self.assertLessEqual(len(body), kali_bus.MAX_TEXT_CHARS + 60)

    def test_a_giant_target_list_is_bounded(self):
        targets = ["10.0.%d.%d" % (i // 250, i % 250) for i in range(20000)]
        text = kali_bus.format_approval(self._plan(targets=targets))
        self.assertLess(len(text), 8000)
        self.assertIn("more targets omitted", text)
        self.assertNotIn("10.0.100.0", text)  # entry 25000: past MAX_TARGETS

    def test_the_text_cap_bounds_the_command_body(self):
        """MAX_TEXT_CHARS bounds what it says it bounds: the command body."""
        steps = [{"argv": ["x" * 200]} for _ in range(kali_bus.MAX_STEPS)]
        text = kali_bus.format_approval(self._plan(steps=steps))
        body = text.split("Commands:\n", 1)[1]
        self.assertLessEqual(len(body), kali_bus.MAX_TEXT_CHARS + 100)
        self.assertIn("more commands omitted", body)

    def test_a_huge_plan_stays_under_the_text_cap(self):
        steps = [{"argv": ["nmap"] + ["A" * 5000] * 40} for _ in range(500)]
        text = kali_bus.format_approval(
            self._plan(objective="\x1b" * 90000, steps=steps))
        self.assertLess(len(text), kali_bus.MAX_TEXT_CHARS + 4000)

    def test_a_hostile_plan_is_formatted_in_bounded_time(self):
        """T4-1: the work is bounded, not only the output.

        `format_approval` runs on the GUI thread inside the dialog slot, so a
        model-supplied plan must not be able to stall the UI before the caps
        bite. Both shapes are far worse than any real plan; the 1 s bound is
        ~400x the cost of a real 500-step plan and ~50x what this
        implementation needs, so it is about complexity, not machine speed.
        """
        cases = {
            # The reviewer's measurement: 2.2 s before the work was bounded.
            "5000 steps x 200 tokens x 200 chars": {
                "objective": "x",
                "steps": [{"argv": ["nmap"] + ["B" * 200] * 199}
                          for _ in range(5000)],
                "notice": r"\n\.\.\. \(\d+ more commands omitted\)\Z",
            },
            "one 5 MB token": {
                "objective": "x",
                "steps": [{"argv": ["curl", "A" * 5_000_000]}],
                "notice": r"\.\.\.\(\d+ more characters omitted\)'\Z",
            },
        }
        for label, plan in cases.items():
            with self.subTest(case=label):
                notice = plan.pop("notice")
                started = time.monotonic()
                text = kali_bus.format_approval(plan)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 1.0, "%s took %.3fs" % (label, elapsed))
                # The caps are still visible: bounded work, honest text.
                self.assertEqual(text.count("Commands:"), 1)
                self.assertRegex(text, notice)

    def test_the_step_cap_is_applied_before_any_step_is_formatted(self):
        """Only the first MAX_STEPS steps are looked at at all.

        Step 501 holds an argv that cannot be turned into text; if it were
        formatted before slicing, the renderer would hit it and raise.
        """
        self.assertGreater(kali_bus.MAX_STEPS, 2)

        class Unprintable:
            def __str__(self):
                raise RuntimeError("formatted a step past the cap")

        steps = ([{"argv": ["nmap", "10.0.0.1"]}] * (kali_bus.MAX_STEPS - 1)
                 + [{"argv": ["A" * 200]}, {"argv": [Unprintable()]}])
        text = kali_bus.format_approval(self._plan(steps=steps))
        self.assertIn("%d. " % kali_bus.MAX_STEPS, text)
        self.assertIn("(1 more commands omitted)", text)

    def test_the_plan_has_one_omission_notice(self):
        """T4-4: the step cap and the text cap must not each add a notice
        (they once carried different counts for the same plan)."""
        steps = [{"argv": ["nmap", "-sV", "192.168.56.%d" % i]}
                 for i in range(3 * kali_bus.MAX_STEPS)]
        text = kali_bus.format_approval(self._plan(steps=steps))
        notices = [line for line in text.splitlines() if "omitted" in line]
        self.assertEqual(len(notices), 1, notices)
        # The count is the one the reader needs: commands never shown at all.
        shown = 0
        for line in text.splitlines():
            head, sep, _ = line.partition(". ")
            if sep and head.isdigit():
                shown += 1
        self.assertEqual(notices[0], "... (%d more commands omitted)"
                         % (3 * kali_bus.MAX_STEPS - shown))

    def test_a_command_too_big_for_the_budget_is_still_shown(self):
        """A plan whose first command alone exceeds the text budget must not
        render an empty command list.

        The dialog is the only place a human sees what will run. If the budget
        dropped every command, the reader would be asked to approve a blank
        list — consent to nothing visible. The first command is always shown,
        cut to fit, with the cut spelled out.
        """
        huge = {"argv": ["nmap"] + ["a" * 200] * 200}
        text = kali_bus.format_approval(self._plan(steps=[huge]))
        body = text.split("Commands:\n", 1)[1]
        self.assertTrue(body.startswith("1. nmap "), body[:120])
        self.assertIn("more characters omitted", body)
        self.assertLessEqual(len(body), kali_bus.MAX_TEXT_CHARS + 64)
        # And a hostile plan of them still shows the first, not nothing.
        many = kali_bus.format_approval(self._plan(steps=[huge] * 5000))
        self.assertIn("1. nmap ", many)
        self.assertIn("more commands omitted", many)

    def test_bidi_and_format_characters_are_scrubbed(self):
        """The dialog is the only place a human sees what will run.

        C0 stripping already stopped line forgery, but U+202E (right-to-left
        override) and its relatives reorder the text on screen: an out-of-scope
        target can be drawn as a benign one. They are not C0, so they need their
        own scrub — C1, the bidi isolates/overrides and the zero-width marks.
        """
        nasty = "\u202e8.8.8.8\u202c \u200b\u2066x\u2069\u0085\u200e"
        plan = self._plan(objective="scan " + nasty,
                          targets=["192.168.56.10" + nasty],
                          steps=[{"argv": ["nmap", nasty, "192.168.56.10"]}])
        text = kali_bus.format_approval(plan)
        for char in ("\u202e", "\u202c", "\u200b", "\u2066", "\u2069",
                     "\u0085", "\u200e"):
            self.assertNotIn(char, text, "unscrubbed %r" % char)
        self.assertIn("?", text)

    def test_a_short_plan_gets_no_omission_notice(self):
        text = kali_bus.format_approval(self._plan(steps=[
            {"argv": ["nmap", "10.0.0.1"]},
            {"argv": ["curl", "http://10.0.0.1/"]},
        ]))
        self.assertNotIn("omitted", text)

    def test_malformed_fields_do_not_raise(self):
        """The model shape is not trusted: wrong types render as nothing."""
        for plan in ({"objective": None, "targets": None, "steps": None},
                     {"objective": 5, "targets": "not-a-list",
                      "steps": [None, 7, {"argv": None},
                                {"argv": ["nmap", None, {"x": 1}]}]},
                     {"steps": [{"argv": "\x00\x1b"}]}):
            with self.subTest(plan=plan):
                text = kali_bus.format_approval(plan)
                self.assertIsInstance(text, str)
                self.assertNotIn("\x00", text)
                self.assertNotIn("\x1b", text)


class SecondConfirmationTests(unittest.TestCase):
    """Intrusive-and-above tasks need a second, separately refused yes."""

    def load_wrapper(self):
        # Test-only load by path: production code never imports the Kali-side
        # wrapper, which is deployed on the VM, not on this machine.
        spec = importlib.util.spec_from_file_location(
            "kestrel_run_tier_guard", ROOT / "kali" / "kestrel_run.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        return module

    def test_the_risk_tiers_mirror_the_wrapper(self):
        # The wrapper decides the tier; the client only reads it. If the two
        # tables drift, a plan can be tiered low here and run high there.
        wrapper = self.load_wrapper()
        self.assertEqual(kali_bus.RISK_TIERS, wrapper.TIERS)

    def test_intrusive_and_above_need_a_second_confirmation(self):
        for risk in ("intrusive", "credential", "exploitation"):
            self.assertTrue(kali_bus.needs_second_confirmation(risk), risk)

    def test_recon_needs_only_the_first_confirmation(self):
        # The friction budget: a plain service scan stays one dialog.
        self.assertFalse(kali_bus.needs_second_confirmation("recon"))

    def test_an_unclassifiable_risk_needs_a_second_confirmation(self):
        # Fail closed. An absent or malformed tier must not buy the cheap gate,
        # so anything outside the table is treated as intrusive-or-worse.
        for risk in ("unknown", "", None, 7, ["recon"], {"a": 1}):
            with self.subTest(risk=repr(risk)):
                self.assertTrue(kali_bus.needs_second_confirmation(risk))

    def test_the_second_confirmation_dialog_says_so(self):
        plan = {"objective": "sweep", "risk": "intrusive",
                "targets": ["127.0.0.1"],
                "steps": [{"argv": ["masscan", "-p80", "--rate", "100",
                                    "127.0.0.1"]}]}
        first = kali_bus.format_approval(plan)
        second = kali_bus.format_approval(dict(plan, second_confirmation=True))
        self.assertNotIn("SECOND CONFIRMATION", first)
        self.assertIn("SECOND CONFIRMATION", second)
        self.assertIn("intrusive", second)
        # The commands must be re-readable, not summarised away.
        self.assertIn("masscan -p80 --rate 100 127.0.0.1", second)

    def test_the_second_confirmation_flag_cannot_raise(self):
        for plan in ({"second_confirmation": True},
                     {"second_confirmation": "yes", "risk": None},
                     {"second_confirmation": 1, "steps": None},
                     dict({"objective": 5}, second_confirmation=True)):
            with self.subTest(plan=plan):
                self.assertIsInstance(kali_bus.format_approval(plan), str)

    def test_the_second_confirmation_is_still_fail_closed(self):
        # A second ask with no listener is a denial, exactly like the first.
        kali_bus.unregister()
        approved = kali_bus.request_approval(
            {"objective": "sweep", "risk": "intrusive", "targets": [],
             "steps": [], "second_confirmation": True})
        self.assertFalse(approved)


class ApprovalTitleTests(unittest.TestCase):
    """The dialog title names the surface the ask came from.

    A Gmail send arriving under "Kali lab approval" frames an irreversible act
    as a lab task, which is the wrong thing to be reading when the buttons in
    front of you send real mail.
    """

    def test_a_kali_plan_keeps_the_lab_title(self):
        self.assertEqual(
            kali_bus.format_approval_title(
                {"objective": "scan", "risk": "recon",
                 "steps": [{"argv": ["nmap", "192.168.56.10"]}]}),
            "Kali lab approval")

    def test_each_known_kind_names_its_own_surface(self):
        for kind, title in (("files", "File action approval"),
                            ("system", "System action approval"),
                            ("telegram", "Telegram action approval"),
                            ("gmail", "Gmail action approval"),
                            # Phase 10's two outbound channels. Each title names the
                            # service and the thing leaving, because a reader decides
                            # from this line before they scroll to the payload.
                            ("typefully", "Typefully post approval"),
                            ("whatsapp", "WhatsApp message approval"),
                            # Phase 10's third channel: a DM back out of the user's own
                            # account, often to someone who messaged first unprompted.
                            ("instagram", "Instagram message approval"),
                            # Phase 14: the ask that stores a flow for later replay. No
                            # message leaves, so the title names the file, not a channel.
                            ("macro", "Macro recording approval"),
                            # Multi-monitor: pixels of a screen the user never offered.
                            ("screen", "Screen capture approval")):
            with self.subTest(kind=kind):
                self.assertEqual(
                    kali_bus.format_approval_title({"kind": kind}), title)

    def test_an_unknown_kind_is_never_echoed_into_the_title(self):
        # `kind` is set by our own call sites rather than by the model, but a
        # title here is a fixed string: nothing a plan carries reaches the
        # window frame, so there is no field to bound and nothing to scrub.
        for kind in ("discord", "x" * 5000, "\x1b]0;owned\x07", ["gmail"], 7):
            with self.subTest(kind=kind):
                self.assertEqual(
                    kali_bus.format_approval_title({"kind": kind}),
                    "Kestrel action approval")

    def test_the_title_agrees_with_the_body_branch(self):
        # Both switch on the same truthiness, so no plan can be titled as a Kali
        # task while its body renders the non-Kali one, or the reverse.
        for plan in ({}, {"kind": ""}, {"kind": None}, {"kind": 0},
                     {"kind": "gmail"}, {"kind": 7}):
            with self.subTest(plan=plan):
                is_kali = not plan.get("kind")
                self.assertEqual(
                    kali_bus.format_approval_title(plan) == "Kali lab approval",
                    is_kali)
                self.assertEqual(
                    kali_bus.format_approval(plan).startswith("Kali lab task"),
                    is_kali)

    def test_odd_shapes_never_raise(self):
        for plan in (None, [], "plan", 7, {"kind": {"a": 1}}):
            with self.subTest(plan=plan):
                self.assertIsInstance(kali_bus.format_approval_title(plan), str)


class NightlySuppressionTests(unittest.TestCase):
    """Phase 12: while an unattended cycle runs, consent is not on offer.

    The hook sits in `request_approval` because all ten gated kinds funnel through that
    one function, so these legs pin the whole surface rather than one tool.
    """

    def setUp(self):
        import nightly
        self.nightly = nightly

    def tearDown(self):
        kali_bus.unregister()

    def test_a_would_be_yes_is_never_asked(self):
        asked = []
        kali_bus.register(lambda plan, timeout: asked.append(plan) or True)

        with self.nightly.cycle_guard():
            self.assertFalse(kali_bus.request_approval(
                {"kind": "kali", "steps": []}))

        self.assertEqual(asked, [])

    def test_every_gated_kind_refuses_without_waiting_for_a_click(self):
        kali_bus.register(lambda plan, timeout: True)
        kinds = ("gmail", "calendar", "telegram", "typefully", "whatsapp", "inet",
                 "files", "system", "macro", "mcp")
        started = time.monotonic()

        with self.nightly.cycle_guard():
            answers = [kali_bus.request_action_approval("x", [["y"]], kind=kind,
                                                       timeout=120)
                       for kind in kinds]

        self.assertEqual(answers, [False] * len(kinds))
        self.assertLess(time.monotonic() - started, 1.0,
                        "a refusal must not block on the dialog timeout")

    def test_a_cycle_records_what_it_was_denied(self):
        kali_bus.register(lambda plan, timeout: True)

        with self.nightly.cycle_guard():
            kali_bus.request_action_approval("x", [["y"]], kind="whatsapp", timeout=0)
            noted = self.nightly.refusals()

        self.assertEqual([(row["kind"], row["detail"]) for row in noted],
                         [("approval", "whatsapp")])

    def test_the_suppression_does_not_outlive_the_cycle(self):
        kali_bus.register(lambda plan, timeout: True)
        self.assertTrue(kali_bus.request_approval({"kind": "gmail", "steps": []}))

        with self.nightly.cycle_guard():
            self.assertFalse(kali_bus.request_approval({"kind": "gmail", "steps": []}))

        self.assertTrue(kali_bus.request_approval({"kind": "gmail", "steps": []}),
                        "a finished night must not leave the desk unable to approve")


if __name__ == "__main__":
    unittest.main(verbosity=2)
