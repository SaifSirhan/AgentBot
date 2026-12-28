"""Stream interpretation and the process boundary.

No screen, no network, no paid CLI: every child here is either an in-test
fake or sys.executable, and the argv run_task would hand qodercli is asserted
as data. The real two-level-tree cases are JobObjectLiveTests and
ForceKillTreeLiveTests; the second is the only one that cannot be mocked,
because a mocked tree kill cannot fail to find a child it never looked for.
"""
import ctypes
import dataclasses
import inspect
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_runner as qr


FIXTURES = Path(__file__).parent / "fixtures"

NOT_LOGGED_IN = "Not logged in · Please run /login"

# The measured 19-variable child environment (rulings.md). Drift here is the
# exit-42 crash, so the exact set is pinned rather than sampled.
MEASURED_ALLOWLIST = (
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
    "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "ProgramData",
    "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)

POISON = ("QODER_AGENT_SDK_TOKEN", "QODER_SDK_AUTH_PAYLOAD_FILE",
          "QODER_SESSION_TYPE", "ANTHROPIC_API_KEY")


def clock(*values):
    """A monotonic() stand-in: the listed ticks, then the last one forever."""
    return itertools.chain(values, itertools.repeat(values[-1])).__next__


def ticking_clock(start=0.0, step=1.0):
    """A monotonic() that keeps advancing and never runs out (F6).

    run_task takes one tick per loop iteration, so a finite sequence raises
    StopIteration out of it whenever stdout EOFs before the reap. The effect
    gate must add no tick of its own; a counter closure is the clock that
    proves it without hiding the loop's budget.
    """
    state = [float(start)]

    def tick():
        value = state[0]
        state[0] += step
        return value

    return tick


def load_stream_fixture(name):
    """Return one stream fixture as the exact line list stdout would carry."""
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def lines(*payloads):
    return [json.dumps(payload) for payload in payloads]


def init_event(**overrides):
    payload = {
        "type": "system", "subtype": "init", "protocol_version": "1.5.0",
        "cwd": "C:\\Users\\USER\\AgentBot-qoder-workspace",
        "tools": ["Read", "Write", "Edit", "Bash"],
        "apiKeySource": "login",
    }
    payload.update(overrides)
    return payload


def result_event(**overrides):
    payload = {
        "type": "result", "subtype": "success", "is_error": False,
        "num_turns": 6, "duration_ms": 20500, "duration_api_ms": 19000,
        "result": "Done.", "session_id": "8f2c", "permission_denials": [],
        "modelUsage": {}, "stop_reason": "end_turn", "total_cost_usd": 0,
        "total_credits": 0, "usage": {}, "fast_mode_state": "off",
        "uuid": "u-1",
    }
    payload.update(overrides)
    return payload


class InterpretStreamTests(unittest.TestCase):
    def test_measured_stream_yields_the_result_facts(self):
        outcome = qr.interpret_stream(lines(
            init_event(),
            {"type": "system", "subtype": "artifacts_update"},
            {"type": "system", "subtype": "hook_diagnostics"},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Reading."}]}},
            {"type": "user", "message": {"content": "ok"}},
            result_event(),
        ))
        self.assertEqual(outcome.subtype, "success")
        self.assertIs(outcome.is_error, False)
        self.assertEqual(outcome.num_turns, 6)
        self.assertEqual(outcome.duration_ms, 20500)
        self.assertEqual(outcome.session_id, "8f2c")
        self.assertEqual(outcome.result_text, "Done.")
        self.assertEqual(outcome.events[0]["subtype"], "init")

    def test_effect_fields_stay_unset(self):
        outcome = qr.interpret_stream(lines(result_event()))
        self.assertIsNone(outcome.changed_files)
        self.assertIsNone(outcome.diff_stat)
        self.assertIsNone(outcome.verify_exit)
        self.assertIsNone(outcome.exit_code)
        self.assertIsNone(outcome.status)

    def test_unset_effect_facts_are_not_a_measured_empty_diff(self):
        """R1 reads an empty diff as no effect, so nothing may default to one.

        None is the only value that means nobody measured; () and "" mean the
        probe ran and found nothing, and a consumer must be able to tell them
        apart before Task 4 fills either.
        """
        unset = qr.RunOutcome()
        measured_empty = qr.RunOutcome(changed_files=(), diff_stat="")
        self.assertIsNone(unset.changed_files)
        self.assertIsNone(unset.diff_stat)
        self.assertEqual(measured_empty.changed_files, ())
        self.assertEqual(measured_empty.diff_stat, "")
        self.assertNotEqual(unset, measured_empty)
        # the pinned field order: failure_reason stays last, so Task 4's
        # positional construction of the earlier fields keeps working
        self.assertEqual(
            [f.name for f in dataclasses.fields(qr.RunOutcome)][-1],
            "failure_reason")

    def test_tool_uses_are_collected_from_assistant_blocks(self):
        outcome = qr.interpret_stream(lines(
            init_event(),
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "id": "t1"},
                {"type": "tool_use", "name": "Bash", "id": "t2"},
            ]}},
            result_event(),
        ))
        self.assertEqual(outcome.tool_uses, ("Edit", "Bash"))

    def test_permission_denials_are_carried_not_judged(self):
        outcome = qr.interpret_stream(lines(
            result_event(permission_denials=[
                {"tool": "Bash", "reason": "mode"}])))
        self.assertEqual(
            outcome.permission_denials,
            ({"tool": "Bash", "reason": "mode"},))
        self.assertIsNone(outcome.status)

    def test_measured_run_b_success_without_an_edit(self):
        """Trap 1: subtype success is metadata, never a completion claim."""
        outcome = qr.interpret_stream(lines(
            init_event(),
            result_event(subtype="success", is_error=False, num_turns=6),
        ))
        self.assertEqual(outcome.subtype, "success")
        self.assertIsNone(outcome.status)
        self.assertIsNone(outcome.changed_files)

    def test_unauthenticated_stdout_parses_to_no_result(self):
        """Trap 2 precursor: exit 0 with a human line and no result event."""
        outcome = qr.interpret_stream([NOT_LOGGED_IN, ""])
        self.assertIsNone(outcome.subtype)
        self.assertIsNone(outcome.session_id)
        self.assertEqual(outcome.result_text, "")
        self.assertEqual(outcome.events, ({},))

    def test_malformed_lines_are_counted_and_never_fatal(self):
        outcome = qr.interpret_stream([
            "{not json", "42", json.dumps(result_event()), "[]"])
        self.assertEqual(outcome.subtype, "success")
        self.assertEqual(len(outcome.events), 4)

    def test_last_result_event_wins(self):
        outcome = qr.interpret_stream(lines(
            result_event(session_id="first"),
            result_event(session_id="second", subtype="error_max_turns"),
        ))
        self.assertEqual(outcome.session_id, "second")
        self.assertEqual(outcome.subtype, "error_max_turns")

    def test_no_lines_is_an_empty_outcome(self):
        outcome = qr.interpret_stream([])
        self.assertIsNone(outcome.subtype)
        self.assertEqual(outcome.events, ())
        self.assertIsNone(outcome.failure_reason)

    def test_recorded_fixture_parses(self):
        """Task 10 replaces this file verbatim with the live capture.

        The exact assertions are the tripwire for that swap: the `#` header
        line is not valid JSONL, so it is one of the counted events, and
        frozen=True does not freeze the dicts held inside the tuples.
        """
        raw = load_stream_fixture("qoder_stream_small_fix.jsonl")
        outcome = qr.interpret_stream(raw)
        self.assertEqual(outcome.subtype, "success")
        self.assertIs(outcome.is_error, False)
        self.assertEqual(outcome.num_turns, 6)
        self.assertEqual(outcome.duration_ms, 20500)
        self.assertEqual(outcome.session_id, "8f2c")
        self.assertEqual(outcome.tool_uses, ("Read", "Edit"))
        self.assertEqual(len(outcome.events), 9)
        self.assertEqual(outcome.result_text,
                         "Parser now handles the empty case.")
        self.assertGreaterEqual(
            len([line for line in raw if line.strip()]), 6)


class AuthenticationTrapTests(unittest.TestCase):
    """Measured: unauthenticated -p prints one human line and exits 0."""

    def test_not_logged_in_line_is_named_as_the_reason(self):
        outcome = qr.interpret_stream([NOT_LOGGED_IN, ""])
        self.assertEqual(outcome.failure_reason, "not authenticated")
        self.assertIsNone(outcome.status)
        self.assertIsNone(outcome.subtype)
        self.assertEqual(qr.NOT_AUTHENTICATED, "not authenticated")

    def test_authenticated_stream_carries_no_failure_reason(self):
        outcome = qr.interpret_stream(lines(init_event(), result_event()))
        self.assertIsNone(outcome.failure_reason)

    def test_a_result_event_outranks_a_stray_notice_line(self):
        outcome = qr.interpret_stream(
            [NOT_LOGGED_IN] + lines(result_event()))
        self.assertIsNone(outcome.failure_reason)
        self.assertEqual(outcome.subtype, "success")

    def test_notice_detection_ignores_case_padding_and_separators(self):
        for raw in ("NOT LOGGED IN", "  Not Logged In \n",
                    "please run /login · not logged in", b"NOT\x20LOGGED IN"):
            with self.subTest(raw=raw):
                outcome = qr.interpret_stream([raw])
                self.assertEqual(outcome.failure_reason, "not authenticated")


class LedgerTypeContractTests(unittest.TestCase):
    """finish_delegation validates before writing, so types must be exact."""

    def test_zero_counters_stay_zero(self):
        """0 is a recorded fact; None means unknown and cannot clear it."""
        outcome = qr.interpret_stream(lines(
            result_event(num_turns=0, duration_ms=0)))
        self.assertEqual(outcome.num_turns, 0)
        self.assertEqual(outcome.duration_ms, 0)

    def test_string_counters_are_not_forwarded(self):
        outcome = qr.interpret_stream(lines(
            result_event(num_turns="6", duration_ms="20500")))
        self.assertIsNone(outcome.num_turns)
        self.assertIsNone(outcome.duration_ms)

    def test_blank_session_id_is_dropped(self):
        outcome = qr.interpret_stream(lines(result_event(session_id="  ")))
        self.assertIsNone(outcome.session_id)

    def test_non_string_result_text_is_empty(self):
        outcome = qr.interpret_stream(lines(result_event(result=None)))
        self.assertEqual(outcome.result_text, "")


class SessionStoreRobustnessTests(unittest.TestCase):
    """The CLI persists a wider envelope than it prints; unknown kinds arrive.

    Record kinds and key names are measured from
    ~/.qoder/projects/<slug>/<session>.jsonl for the spike run; the values
    are synthetic. No system or result record exists in that envelope.
    """

    def store_lines(self):
        return lines(
            {"type": "workspace-directories", "directories": ["/workspace"],
             "sessionId": "store-1"},
            {"type": "runtime-config", "sessionId": "store-1",
             "timestamp": 1733000000000, "model": "auto",
             "reasoningEffort": None, "contextWindow": 200000,
             "generation": 1},
            {"type": "user", "uuid": "s-1", "sessionId": "store-1",
             "timestamp": 1733000000001, "cwd": "/workspace",
             "userType": "external", "entrypoint": "cli", "version": "1.1.103",
             "gitBranch": "main", "permissionMode": "bypassPermissions",
             "isMeta": False, "isSidechain": False, "humanInput": False,
             "promptId": "p-1", "requestSetId": "r-1",
             "sourceToolAssistantUUID": None,
             "message": {"role": "user",
                         "content": [{"type": "text", "text": "Fix it"}]}},
            {"type": "attachment", "uuid": "s-2", "sessionId": "store-1",
             "timestamp": 1733000000002, "cwd": "/workspace",
             "userType": "external", "entrypoint": "cli", "version": "1.1.103",
             "gitBranch": "main", "isSidechain": False, "parentUuid": "s-1",
             "attachment": {"type": "skill_listing", "names": ["core_tools"],
                            "content": "…", "fingerprints": [],
                            "isInitial": True, "skillCount": 1}},
            {"type": "active-leaf", "sessionId": "store-1",
             "timestamp": 1733000000003, "leafUuid": "s-2",
             "explicit": False},
            {"type": "assistant", "uuid": "s-3", "sessionId": "store-1",
             "timestamp": 1733000000004, "cwd": "/workspace",
             "userType": "external", "entrypoint": "cli", "version": "1.1.103",
             "gitBranch": "main", "isSidechain": False, "parentUuid": "s-2",
             "message": {"role": "assistant", "id": "m-1", "model": "auto",
                         "stop_reason": "tool_use", "stop_sequence": None,
                         "container": None, "context_management": None,
                         "content": [
                             {"type": "thinking", "thinking": "…",
                              "signature": "sig"},
                             {"type": "tool_use", "id": "toolu_1",
                              "name": "Read", "input": {"path": "parser.py"}},
                             {"type": "text", "text": "Reading it."}]}},
            {"type": "file-history-snapshot", "messageId": "m-1",
             "isSnapshotUpdate": False,
             "snapshot": {"messageId": "m-1", "timestamp": 1733000000005,
                          "cwd": "/workspace", "trackedFileBackups": {}}},
            {"type": "assistant", "uuid": "s-4", "sessionId": "store-1",
             "timestamp": 1733000000006, "cwd": "/workspace",
             "userType": "external", "entrypoint": "cli", "version": "1.1.103",
             "gitBranch": "main", "isSidechain": False, "parentUuid": "s-3",
             "message": {"role": "assistant", "id": "m-2", "model": "auto",
                         "stop_reason": "tool_use", "stop_sequence": None,
                         "container": None, "context_management": None,
                         "content": [
                             {"type": "tool_use", "id": "toolu_2",
                              "name": "Edit", "input": {}}]}},
            {"type": "last-prompt", "sessionId": "store-1",
             "lastPrompt": "Fix it"},
        )

    def test_unknown_kinds_are_ignored_without_crashing(self):
        outcome = qr.interpret_stream(self.store_lines())
        self.assertEqual(len(outcome.events), 9)
        self.assertIsNone(outcome.subtype)
        self.assertIsNone(outcome.is_error)
        self.assertIsNone(outcome.num_turns)
        self.assertIsNone(outcome.duration_ms)
        self.assertIsNone(outcome.status)
        self.assertIsNone(outcome.failure_reason)

    def test_store_facts_are_not_invented_as_stream_facts(self):
        """No result record exists here, so nothing may claim a session."""
        outcome = qr.interpret_stream(self.store_lines())
        self.assertIsNone(outcome.session_id)
        self.assertEqual(outcome.result_text, "")
        self.assertEqual(outcome.permission_denials, ())
        self.assertIsNone(outcome.changed_files)
        self.assertIsNone(outcome.verify_exit)
        self.assertIsNone(outcome.exit_code)

    def test_shared_kinds_still_parse(self):
        """user and assistant appear in both envelopes."""
        outcome = qr.interpret_stream(self.store_lines())
        self.assertEqual(outcome.tool_uses, ("Read", "Edit"))
        kinds = tuple(event.get("type") for event in outcome.events)
        self.assertEqual(kinds.count("assistant"), 2)
        self.assertEqual(kinds.count("user"), 1)

    def test_store_lines_then_a_result_event_still_decide_the_facts(self):
        outcome = qr.interpret_stream(
            self.store_lines() + lines(result_event(session_id="8f2c")))
        self.assertEqual(outcome.session_id, "8f2c")
        self.assertEqual(outcome.num_turns, 6)
        self.assertEqual(outcome.tool_uses, ("Read", "Edit"))
        self.assertIsNone(outcome.failure_reason)


def longest_string(value):
    """The widest string anywhere inside a retained payload."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return max([longest_string(v) for v in value.values()] or [0])
    if isinstance(value, (list, tuple)):
        return max([longest_string(v) for v in value] or [0])
    return 0


class LedgerBoundaryTests(unittest.TestCase):
    """Task 2 review I1/I2: size is enforced at the parse boundary.

    task_ledger.finish_delegation raises instead of truncating, so one
    over-long field loses the whole run record.
    """

    def test_bytes_lines_are_decoded_not_repr_ed(self):
        """b'{"type"...' must not read as a clean run with no events."""
        outcome = qr.interpret_stream(
            [json.dumps(init_event()).encode("utf-8"),
             json.dumps(result_event()).encode("utf-8")])
        self.assertEqual(outcome.subtype, "success")
        self.assertEqual(outcome.session_id, "8f2c")
        self.assertEqual(len(outcome.events), 2)
        self.assertIsNone(outcome.failure_reason)

    def test_invalid_utf8_is_replaced_and_never_fatal(self):
        outcome = qr.interpret_stream(
            [b'{"type":"result","result":"bad \xff byte"}', b"\x00\x01\x02"])
        self.assertEqual(outcome.result_text, "bad \ufffd byte")
        self.assertEqual(len(outcome.events), 2)
        self.assertIsNone(outcome.status)

    def test_a_five_thousand_character_result_is_ledger_safe(self):
        outcome = qr.interpret_stream(
            lines(result_event(result="x" * 5000)))
        self.assertLessEqual(len(outcome.result_text),
                             qr.MAX_STREAM_TEXT_CHARS)
        self.assertLessEqual(len(outcome.result_text), 500)
        self.assertTrue(outcome.result_text.endswith("..."))
        self.assertTrue(outcome.result_text.startswith("xxx"))

    def test_short_values_are_not_clipped(self):
        outcome = qr.interpret_stream(lines(result_event(result="Done.")))
        self.assertEqual(outcome.result_text, "Done.")

    def test_retained_event_payloads_are_bounded(self):
        long_path = "C:/ws/" + "d" * 4000
        outcome = qr.interpret_stream(lines(
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Read",
                 "input": {"path": long_path, "deep": {"deeper": {
                     "deepest": long_path}}}}]}},
            result_event(result="y" * 5000),
        ))
        self.assertEqual(outcome.tool_uses, ("Read",))
        widest = max(longest_string(event) for event in outcome.events)
        self.assertLessEqual(widest, qr.MAX_EVENT_FIELD_CHARS)
        self.assertLess(len(json.dumps(outcome.events)), 8000)

    def test_a_later_blank_session_does_not_erase_an_earlier_one(self):
        outcome = qr.interpret_stream(lines(
            result_event(session_id="8f2c"), result_event(session_id="   ")))
        self.assertEqual(outcome.session_id, "8f2c")

    def test_an_empty_session_id_does_not_erase_an_earlier_one(self):
        """Named for the input it feeds; a later real id is already covered by
        test_last_result_event_wins, so this one keeps the empty case.

        "" is what the CLI emits when it has no session, "   " is padding;
        neither may discard an id the parser already read.
        """
        outcome = qr.interpret_stream(lines(
            result_event(session_id="first"), result_event(session_id="")))
        self.assertEqual(outcome.session_id, "first")


class EnvAndArgvTests(unittest.TestCase):
    def test_scrub_keeps_only_the_allowlist(self):
        env = {key: "v" for key in MEASURED_ALLOWLIST}
        for poisoned in POISON:
            env[poisoned] = "secret"
        scrubbed = qr.scrub_env(env, home="C:/Users/USER")
        self.assertEqual(
            set(scrubbed) - set(qr.ENV_ALLOWLIST),
            {qr.QODER_CONFIG_DIR_ENV})
        self.assertEqual(scrubbed[qr.QODER_CONFIG_DIR_ENV],
                         "C:/Users/USER" + os.sep + ".qoder")
        for poisoned in POISON:
            self.assertNotIn(poisoned, scrubbed)

    def test_the_allowlist_is_exactly_the_measured_nineteen(self):
        self.assertEqual(len(MEASURED_ALLOWLIST), 19)
        self.assertEqual(tuple(qr.ENV_ALLOWLIST_KEYS), MEASURED_ALLOWLIST)
        self.assertEqual(set(qr.ENV_ALLOWLIST), set(MEASURED_ALLOWLIST))
        self.assertEqual(dict(qr.ENV_ALLOWLIST).keys().__len__(), 19)

    def test_scrub_copies_and_never_mutates_the_source(self):
        source = {"PATH": "C:/bin"}
        scrubbed = qr.scrub_env(source, home="C:/h")
        self.assertEqual(scrubbed["PATH"], "C:/bin")
        self.assertEqual(source, {"PATH": "C:/bin"})

    def test_scrub_without_a_home_still_drops_the_poison(self):
        scrubbed = qr.scrub_env({key: "v" for key in POISON})
        self.assertEqual(scrubbed, {})

    def test_sdk_names_are_never_forwarded_even_when_capitalised(self):
        env = dict.fromkeys(qr.ENV_ALLOWLIST_KEYS, "v")
        env["QODER_AGENT_SDK_X"] = "1"
        env["QODER_CONFIG_DIR"] = "C:/elsewhere"
        scrubbed = qr.scrub_env(env, home="C:/h")
        self.assertFalse([k for k in scrubbed if k.startswith("QODER_")
                          and k != qr.QODER_CONFIG_DIR_ENV])
        self.assertEqual(scrubbed[qr.QODER_CONFIG_DIR_ENV],
                         "C:/h" + os.sep + ".qoder")

    def test_argv_is_the_measured_form(self):
        argv = qr.build_argv("Fix the parser", "C:/ws", "C:/qodercli.exe")
        self.assertEqual(argv, [
            "C:/qodercli.exe", "-p", "Fix the parser", "-w", "C:/ws",
            "-o", "stream-json", "--permission-mode", "bypass_permissions",
            "--strict-mcp-config"])

    def test_argv_holds_every_r_i_token_and_neither_forbidden_one(self):
        argv = qr.build_argv("t", "C:/ws", "cli.exe")
        joined = " ".join(argv)
        for token in ("-p", "-w", "-o stream-json",
                      "--permission-mode bypass_permissions",
                      "--strict-mcp-config"):
            self.assertIn(token, joined)
        for forbidden in ("--dangerously-skip-permissions",
                          "--disallowed-tools", "--max-turns"):
            self.assertNotIn(forbidden, joined)

    def test_a_named_model_is_passed_as_minus_m_last(self):
        argv = qr.build_argv("t", "C:/ws", "cli.exe", "Efficient")
        self.assertEqual(argv[-2:], ["-m", "Efficient"])
        self.assertEqual(argv[:-2], qr.build_argv("t", "C:/ws", "cli.exe"))

    def test_an_unset_model_passes_no_minus_m_at_all(self):
        """Blank means "ask the CLI", and a bare -m would be a broken spawn."""
        for model in ("", None, "   ", "\t\n"):
            argv = qr.build_argv("t", "C:/ws", "cli.exe", model)
            self.assertNotIn("-m", argv)
            self.assertEqual(argv, qr.build_argv("t", "C:/ws", "cli.exe"))

    def test_model_surrounding_whitespace_never_reaches_the_child(self):
        self.assertEqual(
            qr.build_argv("t", "C:/ws", "cli.exe", "  Efficient\t"),
            qr.build_argv("t", "C:/ws", "cli.exe", "Efficient"))

    def test_resolve_cli_verifies_the_version_not_the_path(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            return mock.Mock(returncode=0, stdout="1.1.103\n", stderr="")

        found = qr.resolve_cli(
            {"USERPROFILE": "C:/Users/USER"},
            is_file=lambda p: p.lower().endswith("qodercli.exe"),
            run=fake_run)
        self.assertEqual(
            found, os.path.join("C:/Users/USER", ".qoder", "bin",
                                "qodercli", "qodercli.exe"))
        # the constant itself, and in the shape this module ships it (a
        # relative path string, joined onto USERPROFILE), not a literal copy
        self.assertIsInstance(qr.CLI_RELATIVE_PATH, str)
        self.assertEqual(qr.CLI_RELATIVE_PATH, os.path.join(
            ".qoder", "bin", "qodercli", "qodercli.exe"))
        self.assertEqual(
            found, os.path.join("C:/Users/USER", qr.CLI_RELATIVE_PATH))
        self.assertEqual(calls[0][-1], "--version")
        self.assertEqual(calls[0][0], found)

    def test_resolve_cli_refuses_a_wrong_version(self):
        with self.assertRaises(qr.RunnerError):
            qr.resolve_cli(
                {"USERPROFILE": "C:/Users/USER"},
                is_file=lambda p: True,
                run=lambda argv, **k: mock.Mock(
                    returncode=0, stdout="1.0.0", stderr=""))

    def test_resolve_cli_refuses_a_missing_binary(self):
        with self.assertRaises(qr.RunnerError):
            qr.resolve_cli({"USERPROFILE": "C:/Users/USER"},
                           is_file=lambda p: False, run=None)

    def test_resolve_cli_refuses_an_environment_without_a_home(self):
        with self.assertRaises(qr.RunnerError):
            qr.resolve_cli({}, is_file=lambda p: True, run=None)

    def test_a_probe_that_cannot_run_is_a_spawn_failure(self):
        def boom(argv, **kwargs):
            raise OSError("blocked")

        with self.assertRaises(qr.RunnerError) as caught:
            qr.resolve_cli({"USERPROFILE": "C:/Users/USER"},
                           is_file=lambda p: True, run=boom)
        self.assertIn(qr.SPAWN_FAILED, str(caught.exception))


class FakeProcess:
    """Stands in for Popen; stdout is a list of lines, kill() is recorded.

    No .stdout attribute on purpose: run_task falls back to iterating the
    pipe-or-process, which is what a real binary pipe supports too.

    poll() says "still running" (None) until the fake's stdout has reached
    EOF or it was killed, the way a real child is reaped only after its last
    line. A code from construction would let the supervisor break out of the
    supervise loop on the same tick the stream ended, and the tick budget the
    two-tick test certifies would never have been exercised.
    """

    def __init__(self, stdout=(), returncode=0, hang=False, pid=4242):
        self._stdout = list(stdout)
        self.hang = hang
        self.returncode = None if hang else returncode
        self.killed = False
        self.pid = pid
        self._eof = False
        self._reaped = False

    def __iter__(self):
        return self._stream()

    def _stream(self):
        for line in self._stdout:
            yield line
        self._eof = True

    def poll(self):
        if self._reaped or self.killed:
            return self.returncode
        if self.hang or not self._eof:
            return None
        return self.returncode

    def wait(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired(["qodercli"], timeout)
        self._reaped = True
        return self.returncode

    def kill(self):
        self.killed = True
        self._reaped = True
        if self.hang:
            self.returncode = -15


class RunTaskTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        # No unit test may build a real job object or shell out to taskkill.
        self.close = mock.patch.object(qr, "close_job").start()
        self.taskkill = mock.patch.object(
            qr, "taskkill_tree", return_value=True).start()
        mock.patch.object(qr, "create_kill_job",
                          return_value=(None, False)).start()
        mock.patch.object(qr, "assign_process_to_job",
                          return_value=False).start()
        # The gate's default probe would run real git against C:/ws and only
        # fail because that folder is absent on this box. Same not-measured
        # answer, without the environment dependency: a test that wants a
        # measured diff passes its own measure seam.
        mock.patch.object(qr, "measure_effects", side_effect=qr.RunnerError(
            f"{qr.DIFF_FAILED}: no repository in a unit test")).start()
        self.addCleanup(mock.patch.stopall)

    def run_with(self, process, **overrides):
        kwargs = dict(
            task="Fix the parser", workspace="C:/ws",
            cli="C:/qodercli.exe", env=dict(qr.ENV_ALLOWLIST),
            stop_event=self.stop, popen=lambda argv, **k: process,
            monotonic=clock(0.0, 1.0, 2.0, 3.0, 4.0, 5.0),
            sleep=lambda _s: None, timeout=1800, poll=1.0)
        kwargs.update(overrides)
        return qr.run_task(**kwargs)

    def result_line(self):
        return json.dumps(result_event())

    def test_a_configured_model_reaches_the_spawned_child(self):
        """The knob is only real if it survives the trip through run_task."""
        seen = {}

        def popen(argv, **kwargs):
            seen["argv"] = argv
            return FakeProcess([self.result_line()])

        self.run_with(None, popen=popen, model="Efficient")
        self.assertEqual(seen["argv"][-2:], ["-m", "Efficient"])

    def test_an_unconfigured_model_leaves_the_argv_on_the_cli_default(self):
        seen = {}

        def popen(argv, **kwargs):
            seen["argv"] = argv
            return FakeProcess([self.result_line()])

        self.run_with(None, popen=popen)
        self.assertNotIn("-m", seen["argv"])

    def test_environment_reaches_popen_scrubbed(self):
        seen = {}

        def popen(argv, **kwargs):
            seen.update(kwargs)
            return FakeProcess([self.result_line()])

        with mock.patch.object(qr, "scrub_env",
                               return_value={"PATH": "x"}) as scrub:
            self.run_with(FakeProcess([self.result_line()]),
                          popen=popen, env={"PATH": "x", "SECRET": "y"})
        scrub.assert_called_once()
        self.assertEqual(seen["env"], {"PATH": "x"})

    def test_popen_gets_the_argv_and_undecoded_pipes(self):
        """Pipe shapes, nothing else: the child's bytes must reach us raw, and
        the read bound that keeps them bounded lives in _drain, not here."""
        seen = {}

        def popen(argv, **kwargs):
            seen["argv"] = argv
            seen.update(kwargs)
            return FakeProcess([self.result_line()])

        self.run_with(None, popen=popen)
        self.assertEqual(
            seen["argv"],
            qr.build_argv("Fix the parser", "C:/ws", "C:/qodercli.exe"))
        self.assertEqual(seen["cwd"], "C:/ws")
        self.assertIs(seen["stdout"], subprocess.PIPE)
        self.assertIs(seen["stderr"], subprocess.STDOUT)
        self.assertIs(seen["stdin"], subprocess.DEVNULL)
        self.assertFalse(seen.get("shell", False))
        self.assertNotIn("text", seen)
        self.assertNotIn("encoding", seen)
        self.assertEqual(seen["creationflags"],
                         getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_exit_code_is_recorded_and_status_is_left_to_effects(self):
        """Task 4 landed: the effect decides, the payload only travels."""
        outcome = self.run_with(
            FakeProcess([self.result_line()], returncode=0),
            monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.subtype, "success")
        self.assertEqual(outcome.status, "unobserved")

    def test_nonzero_exit_is_kept_not_judged(self):
        """Trap 2 / R1a: the exit code travels, it does not decide."""
        outcome = self.run_with(
            FakeProcess([], returncode=42), monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.exit_code, 42)
        self.assertEqual(outcome.status, "unobserved")
        self.assertNotEqual(outcome.status, "failed")

    def test_a_clean_stream_never_becomes_completed(self):
        """R1 is binding: subtype success is metadata, not a verdict."""
        outcome = self.run_with(
            FakeProcess([json.dumps(init_event()), self.result_line()],
                        returncode=0), monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.subtype, "success")
        self.assertIs(outcome.is_error, False)
        self.assertNotEqual(outcome.status, "completed")
        self.assertEqual(outcome.status, "unobserved")

    def test_stop_event_kills_and_marks_cancelled(self):
        process = FakeProcess([self.result_line()], hang=True)
        self.stop.set()
        outcome = self.run_with(process)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_latched_kill_switch_cancels(self):
        process = FakeProcess([self.result_line()], hang=True)
        outcome = self.run_with(process, kill_active=lambda: True)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_an_unreadable_kill_probe_counts_as_latched(self):
        def broken():
            raise RuntimeError("the switch cannot be read")

        process = FakeProcess([self.result_line()], hang=True)
        outcome = self.run_with(process, kill_active=broken)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_deadline_cancels(self):
        process = FakeProcess([self.result_line()], hang=True)
        outcome = self.run_with(process, monotonic=clock(0.0, 1801.0))
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_a_two_tick_clock_survives_a_clean_run(self):
        """The effect gate adds no monotonic() tick of its own."""
        outcome = self.run_with(
            FakeProcess([self.result_line()]),
            monotonic=iter([0.0, 1.0]).__next__,
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.status, "unobserved")

    def test_spawn_failure_is_reported_without_a_status(self):
        def boom(argv, **kwargs):
            raise OSError("no such file")

        with self.assertRaises(qr.RunnerError) as caught:
            self.run_with(None, popen=boom)
        self.assertIn(qr.SPAWN_FAILED, str(caught.exception))

    def test_on_event_receives_each_stdout_line(self):
        seen = []
        stdout = [json.dumps(init_event()), self.result_line()]
        self.run_with(FakeProcess(stdout), on_event=seen.append)
        self.assertEqual(seen, stdout)

    def test_a_failing_progress_callback_does_not_lose_the_run(self):
        def shout(_line):
            raise RuntimeError("the GUI is gone")

        outcome = self.run_with(FakeProcess([self.result_line()]),
                                on_event=shout)
        self.assertEqual(outcome.subtype, "success")

    def test_no_kill_active_probe_is_tolerated(self):
        outcome = self.run_with(FakeProcess([self.result_line()]),
                                kill_active=None)
        self.assertEqual(outcome.exit_code, 0)

    def test_a_missing_cli_is_resolved_from_the_scrubbed_environment(self):
        with mock.patch.object(qr, "resolve_cli",
                               return_value="C:/found") as resolve:
            outcome = self.run_with(FakeProcess([self.result_line()]),
                                    cli=None, env={"PATH": "x",
                                                   "SECRET": "y"})
        resolve.assert_called_once_with({"PATH": "x"})
        self.assertEqual(outcome.exit_code, 0)

    def test_an_unresolvable_cli_raises_before_any_process_exists(self):
        def missing(env, **kwargs):
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: no binary")

        started = []
        with mock.patch.object(qr, "resolve_cli", side_effect=missing):
            with self.assertRaises(qr.RunnerError):
                self.run_with(None, cli=None,
                              popen=lambda argv, **k: started.append(argv))
        self.assertEqual(started, [])

    def test_task_4_hooks_are_accepted(self):
        """The gate's four seams: run_task now calls both probes."""
        outcome = self.run_with(
            FakeProcess([self.result_line()]), base_commit="340ff99",
            verify_cmd="python -m unittest", monotonic=ticking_clock(),
            measure=lambda *a, **k: (("parser.py",), " parser.py | 4 +++"),
            verify=lambda *a, **k: 0)
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.changed_files, ("parser.py",))
        self.assertEqual(outcome.diff_stat, " parser.py | 4 +++")
        self.assertEqual(outcome.verify_exit, 0)

    def test_raw_stdout_is_saved_to_the_path_the_caller_gives(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "stream.jsonl")
            stdout = [json.dumps(init_event()) + "\n",
                      self.result_line() + "\n"]
            outcome = self.run_with(FakeProcess(stdout), raw_path=path)
            with open(path, "rb") as handle:
                saved = handle.read()
            self.assertEqual(saved, "".join(stdout).encode("utf-8"))
            self.assertEqual(outcome.subtype, "success")

    def test_binary_output_is_saved_verbatim_and_still_parsed(self):
        blob = b'{"type":"result","result":"bad \xff byte"}\n'
        events = []
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "stream.jsonl")
            outcome = self.run_with(FakeProcess([blob]), raw_path=path,
                                    on_event=events.append)
            with open(path, "rb") as handle:
                saved = handle.read()
        self.assertEqual(saved, blob)
        self.assertEqual(outcome.result_text, "bad \ufffd byte")
        expected = b'{"type":"result","result":"bad \xff byte"}'.decode(
            "utf-8", "replace")
        self.assertEqual(events, [expected])

    def test_a_chatty_stream_caps_the_parse_input_but_not_the_raw_file(self):
        """F3: the retained copy is bounded; the recovery artifact is not.

        Every byte still reaches raw_path, because the raw file is what a
        truncated run is re-read from.
        """
        heartbeat = json.dumps({"type": "system", "subtype": "heartbeat"})
        stdout = [heartbeat] * (qr.MAX_STREAM_LINES + 7)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "stream.jsonl")
            outcome = self.run_with(FakeProcess(stdout), raw_path=path)
            with open(path, "rb") as handle:
                saved = handle.read()
        self.assertEqual(saved, "".join(stdout).encode("utf-8"))
        self.assertEqual(len(outcome.events), qr.MAX_STREAM_LINES)
        self.assertIn(qr.STREAM_TRUNCATED, outcome.failure_reason)
        self.assertIn(str(qr.MAX_STREAM_LINES), outcome.failure_reason)
        self.assertLessEqual(len(outcome.failure_reason),
                             qr.MAX_STREAM_TEXT_CHARS)

    def test_truncation_never_erases_the_reason_the_stream_gave(self):
        """One reason field, both facts, still not a status (R1)."""
        stdout = [NOT_LOGGED_IN] + ["{not json"] * (qr.MAX_STREAM_LINES + 1)
        outcome = self.run_with(
            FakeProcess(stdout), monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertIn(qr.NOT_AUTHENTICATED, outcome.failure_reason)
        self.assertIn(qr.STREAM_TRUNCATED, outcome.failure_reason)
        self.assertEqual(outcome.status, "unobserved")

    def test_a_stream_under_the_cap_records_no_truncation(self):
        stdout = [json.dumps({"type": "system"})] * (qr.MAX_STREAM_LINES - 1)
        outcome = self.run_with(
            FakeProcess(stdout), monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(len(outcome.events), qr.MAX_STREAM_LINES - 1)
        self.assertIsNone(outcome.failure_reason)
        self.assertEqual(outcome.status, "unobserved")

    def test_a_killed_run_keeps_what_it_had_printed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "stream.jsonl")
            process = FakeProcess([self.result_line() + "\n"], hang=True)
            self.stop.set()
            outcome = self.run_with(process, raw_path=path)
            with open(path, "rb") as handle:
                saved = handle.read()
        self.assertEqual(saved, (self.result_line() + "\n").encode("utf-8"))
        self.assertEqual(outcome.status, "cancelled")
        self.assertEqual(outcome.subtype, "success")

    def test_an_unwritable_raw_path_fails_before_the_child_starts(self):
        started = []

        def popen(argv, **kwargs):
            started.append(argv)
            return FakeProcess([self.result_line()])

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "missing", "stream.jsonl")
            with self.assertRaises(qr.RunnerError) as caught:
                self.run_with(None, popen=popen, raw_path=path)
        self.assertIn(qr.SPAWN_FAILED, str(caught.exception))
        self.assertEqual(started, [])

    def test_closing_the_assigned_job_is_the_tree_kill(self):
        process = FakeProcess([self.result_line()], hang=True)
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)), \
                mock.patch.object(qr, "assign_process_to_job",
                                  return_value=True):
            self.stop.set()
            outcome = self.run_with(process)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")
        self.close.assert_called_once_with("job")
        self.taskkill.assert_not_called()

    def test_taskkill_is_the_fallback_when_the_job_refuses(self):
        process = FakeProcess([self.result_line()], hang=True)
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)), \
                mock.patch.object(qr, "assign_process_to_job",
                                  return_value=False):
            self.stop.set()
            self.run_with(process)
        self.taskkill.assert_called_once_with(4242)

    def test_the_job_handle_is_closed_on_a_clean_run(self):
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)):
            self.run_with(FakeProcess([self.result_line()]))
        self.close.assert_called_once_with("job")

    def test_a_clean_run_under_an_assigned_job_never_reaches_taskkill(self):
        """The F1 gate: a working job stays the only tree kill, always."""
        process = FakeProcess([self.result_line()])
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)), \
                mock.patch.object(qr, "assign_process_to_job",
                                  return_value=True):
            outcome = self.run_with(
                process, monotonic=ticking_clock(),
                measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.status, "unobserved")
        self.taskkill.assert_not_called()
        self.close.assert_called_once_with("job")

    def test_an_exception_after_spawn_kills_the_unassigned_child(self):
        """F1: create_kill_job raises with a live child and no job to close."""
        process = FakeProcess([self.result_line()])
        spawned = []

        def popen(argv, **kwargs):
            spawned.append(process)
            return process

        with mock.patch.object(qr, "create_kill_job",
                               side_effect=OSError("no kernel32")):
            with self.assertRaises(OSError):
                self.run_with(process, popen=popen)
        self.assertEqual(spawned, [process], "the fault is post-spawn")
        self.assertTrue(process.killed, "nothing may outlive the run")
        self.taskkill.assert_called_once_with(4242)

    def test_a_clock_that_runs_out_mid_loop_still_kills_and_releases(self):
        """The reviewer's repro: StopIteration after EOF, assignment refused.

        F6 leaves one clock tick per iteration, so the exception still leaves
        the function; what must not survive is a privileged child.
        """
        process = FakeProcess([self.result_line()], hang=True)
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)):
            with self.assertRaises(StopIteration):
                self.run_with(process,
                              monotonic=iter([0.0, 1.0]).__next__)
        self.assertTrue(process.killed, "nothing may outlive the run")
        self.taskkill.assert_called_once_with(4242)
        self.close.assert_called_once_with("job")

    def test_an_assigned_job_still_bears_the_kill_on_the_exception_path(self):
        """No opportunistic taskkill: the gate stays on assignment."""
        process = FakeProcess([self.result_line()], hang=True)
        with mock.patch.object(qr, "create_kill_job",
                               return_value=("job", True)), \
                mock.patch.object(qr, "assign_process_to_job",
                                  return_value=True):
            with self.assertRaises(StopIteration):
                self.run_with(process,
                              monotonic=iter([0.0, 1.0]).__next__)
        self.taskkill.assert_not_called()
        self.close.assert_called_once_with("job")

    # ---- Task 4 item 3: the tree kill is gated on liveness, not only on
    # assignment. A child that exited on its own has a recyclable pid, and
    # taskkill /T /PID of a recycled number kills a stranger's tree.

    def test_a_clean_unassigned_run_never_reaches_taskkill(self):
        """The stream ended by itself: nothing to kill, and nothing to reap."""
        process = FakeProcess([self.result_line()])
        outcome = self.run_with(process)
        self.assertEqual(outcome.exit_code, 0, "the child was already gone")
        self.taskkill.assert_not_called()

    def test_a_cancelled_unassigned_run_still_kills_the_tree_once(self):
        """The tree kill moves to the moment the pid is certainly ours."""
        process = FakeProcess([self.result_line()], hang=True)
        self.stop.set()
        outcome = self.run_with(process)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")
        self.taskkill.assert_called_once_with(4242)

    # ---- Task 4 item 2: the R1 gate, reached through run_task's seams.

    def test_r1a_effect_beats_exit_code(self):
        """A non-zero CLI exit with a diff and a passing verify completes."""
        process = FakeProcess([json.dumps(result_event())], returncode=7)
        outcome = self.run_with(
            process, verify_cmd="python -m unittest",
            monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " parser.py | 4 +++"),
            verify=lambda *a, **k: 0)
        self.assertEqual(outcome.exit_code, 7)
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.changed_files, ("parser.py",))
        self.assertEqual(outcome.diff_stat, " parser.py | 4 +++")
        self.assertEqual(outcome.verify_exit, 0)

    def test_success_with_an_empty_diff_is_failed(self):
        """Measured run B: subtype success, is_error false, nothing changed.

        R1's verbatim obligation: the payload is metadata and may never select
        a status, so this run reads failed off the disk, not success off the
        stream.
        """
        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            monotonic=ticking_clock(),
            measure=lambda ws, bc: ((), ""))
        self.assertEqual(outcome.subtype, "success")
        self.assertIs(outcome.is_error, False)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.changed_files, ())
        self.assertEqual(outcome.diff_stat, "")

    def test_changes_without_a_verify_command_are_unobserved(self):
        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"))
        self.assertEqual(outcome.status, "unobserved")
        self.assertIsNone(outcome.verify_exit)
        self.assertEqual(outcome.changed_files, ("parser.py",))

    def test_changes_with_a_failing_verify_are_failed(self):
        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            verify_cmd="python -m unittest", monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"),
            verify=lambda *a, **k: 1)
        self.assertEqual(outcome.status, "failed")
        self.assertEqual(outcome.verify_exit, 1)

    def test_a_verify_command_that_cannot_start_is_unobserved(self):
        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            verify_cmd="python -m unittest", monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"),
            verify=lambda *a, **k: None)
        self.assertEqual(outcome.status, "unobserved")
        self.assertIsNone(outcome.verify_exit)

    def test_the_probes_are_handed_the_workspace_and_base_commit(self):
        seen = []

        def measure(ws, bc):
            seen.append(("measure", ws, bc))
            return (("parser.py",), " 1 file changed")

        def verify(command, ws, **kwargs):
            seen.append(("verify", command, ws))
            return 0

        self.run_with(FakeProcess([json.dumps(result_event())]),
                      base_commit="340ff99", verify_cmd="python -m unittest",
                      monotonic=ticking_clock(), measure=measure,
                      verify=verify)
        self.assertEqual(seen, [("measure", "C:/ws", "340ff99"),
                                ("verify", "python -m unittest", "C:/ws")])

    def test_cancelled_run_skips_the_probes(self):
        called = []
        process = FakeProcess([json.dumps(result_event())], hang=True)
        self.stop.set()
        outcome = self.run_with(
            process, verify_cmd="python -m unittest",
            monotonic=ticking_clock(),
            measure=lambda ws, bc: called.append("measure") or ((), ""),
            verify=lambda *a, **k: called.append("verify") or 0)
        self.assertEqual(outcome.status, "cancelled")
        self.assertEqual(called, [])
        self.assertIsNone(outcome.changed_files, "not measured is not empty")
        self.assertIsNone(outcome.diff_stat)

    def test_an_unmeasurable_diff_stays_unmeasured(self):
        """F2: a probe that cannot answer must not read as an empty diff."""
        def broken(ws, bc):
            raise qr.RunnerError(f"{qr.DIFF_FAILED}: no repository")

        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            verify_cmd="python -m unittest", monotonic=ticking_clock(),
            measure=broken, verify=lambda *a, **k: 0)
        self.assertIsNone(outcome.changed_files)
        self.assertIsNone(outcome.diff_stat)
        self.assertEqual(outcome.status, "unobserved")
        self.assertIn(qr.DIFF_FAILED, outcome.failure_reason)

    def test_a_malformed_probe_result_measures_nothing(self):
        """A half-shaped seam may not leave a stat on an unmeasured run.

        tuple(changed) raises inside the try, so the except has to clear both
        effect fields: an unobserved outcome carrying a diff-stat is a gate
        lie, and a non-tuple changed_files breaks the None-vs-empty split.
        """
        def malformed(ws, bc):
            return (7, " parser.py | 4 +++")

        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            monotonic=ticking_clock(), measure=malformed)
        self.assertIsNone(outcome.changed_files, "not measured is not a value")
        self.assertIsNone(outcome.diff_stat)
        self.assertEqual(outcome.status, "unobserved")

    def test_a_raising_verify_seam_does_not_lose_a_measured_run(self):
        """Production run_verify cannot raise; a broken seam must not cost the
        whole record for a run that has a real measured diff."""
        def angry(command, ws, **kwargs):
            raise RuntimeError("the seam is broken")

        outcome = self.run_with(
            FakeProcess([json.dumps(result_event())]),
            verify_cmd="python -m unittest", monotonic=ticking_clock(),
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"),
            verify=angry)
        self.assertEqual(outcome.changed_files, ("parser.py",))
        self.assertIsNone(outcome.verify_exit, "no answer is not a zero")
        self.assertEqual(outcome.status, "unobserved")


class GitFactTests(unittest.TestCase):
    """measure_effects(): the verdict's only evidence is the disk."""

    @staticmethod
    def fake_run(responses):
        def run(argv, **kwargs):
            for fragment, payload in responses.items():
                if fragment in " ".join(argv):
                    return mock.Mock(returncode=payload[0],
                                     stdout=payload[1], stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")
        return run

    def test_changed_files_are_the_name_only_list(self):
        run = self.fake_run({
            "--name-only": (0, "parser.py\ntests/test_parser.py\n"),
            "--stat": (0, " parser.py | 4 +++\n"
                          " 1 file changed, 4 insertions(+)"),
        })
        changed, stat = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ("parser.py", "tests/test_parser.py"))
        self.assertIn("1 file changed", stat)

    def test_empty_diff_is_an_empty_tuple_not_none(self):
        run = self.fake_run({"--name-only": (0, "\n"), "--stat": (0, "")})
        changed, stat = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ())
        self.assertEqual(stat, "")

    def test_a_git_failure_raises_rather_than_claiming_unchanged(self):
        run = self.fake_run({"--name-only": (128, ""), "--stat": (128, "")})
        with self.assertRaises(qr.RunnerError):
            qr.measure_effects("C:/ws", "340ff99", run=run)

    def test_untracked_new_files_count_as_changes(self):
        """Provisional answer to spec OQ6: a new file is an effect."""
        def run(argv, **kwargs):
            joined = " ".join(argv)
            if "--name-only" in joined:
                return mock.Mock(returncode=0, stdout="", stderr="")
            if "--others" in joined:
                return mock.Mock(returncode=0, stdout="new_module.py\n",
                                 stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        changed, _ = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ("new_module.py",))

    def test_the_probe_is_read_only_and_names_the_base_commit(self):
        asked = []

        def run(argv, **kwargs):
            asked.append(tuple(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertIn(("git", "diff", "--name-only", "340ff99"), asked)
        self.assertIn(("git", "diff", "--stat", "340ff99"), asked)
        self.assertIn(("git", "ls-files", "--others", "--exclude-standard"),
                      asked)
        for argv in asked:
            self.assertEqual(argv[0], "git")
            self.assertNotIn("checkout", argv)
            self.assertNotIn("add", argv)
            self.assertNotIn("commit", argv)

    def test_no_base_commit_diffs_against_head(self):
        asked = []

        def run(argv, **kwargs):
            asked.append(tuple(argv))
            return mock.Mock(returncode=0, stdout="", stderr="")

        qr.measure_effects("C:/ws", None, run=run)
        self.assertIn(("git", "diff", "--name-only", "HEAD"), asked)

    def test_a_long_diff_stat_is_clipped_not_forwarded(self):
        """Note 3: finish_delegation raises past the ceiling, so clip it."""
        run = self.fake_run({
            "--name-only": (0, "parser.py\n"),
            "--stat": (0, "x" * (qr.MAX_STREAM_TEXT_CHARS + 900)),
        })
        _, stat = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(len(stat), qr.MAX_STREAM_TEXT_CHARS)
        self.assertTrue(stat.endswith(qr._ELLIPSIS))

    def test_a_probe_that_cannot_run_is_a_runner_error(self):
        def run(argv, **kwargs):
            raise OSError("no git on this box")

        with self.assertRaises(qr.RunnerError) as caught:
            qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertIn(qr.DIFF_FAILED, str(caught.exception))


class VerifyGateTests(unittest.TestCase):
    def test_verify_exit_code_is_returned(self):
        seen = {}

        def popen(argv, **kwargs):
            seen["argv"] = argv
            seen["cwd"] = kwargs["cwd"]
            seen["creationflags"] = kwargs.get("creationflags")
            return mock.Mock(wait=lambda timeout=None: 3, pid=1)

        self.assertEqual(
            qr.run_verify("python -m unittest", "C:/ws", popen=popen), 3)
        self.assertEqual(seen["argv"][0], "cmd.exe")
        self.assertEqual(seen["cwd"], "C:/ws")
        self.assertEqual(seen["creationflags"],
                         getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         "a verify may not flash a console under pythonw")

    def test_a_command_that_cannot_start_is_none(self):
        def popen(argv, **kwargs):
            raise OSError("blocked")

        self.assertIsNone(qr.run_verify("nope", "C:/ws", popen=popen))

    def test_a_blank_command_never_starts_a_child(self):
        """The fake records, because a raising fake asserts nothing.

        run_verify answers `except Exception: return None` around the spawn, so
        an AssertionError thrown from the fake is swallowed and turned into the
        very None the test is checking for. Only a recorded call list separates
        "the guard returned" from "cmd.exe ran an empty command".
        """
        started = []

        def popen(argv, **kwargs):
            started.append(argv)
            return mock.Mock(wait=lambda timeout=None: 0, pid=1)

        self.assertIsNone(qr.run_verify(None, "C:/ws", popen=popen))
        self.assertIsNone(qr.run_verify("   ", "C:/ws", popen=popen))
        self.assertEqual(started, [], "a blank verify command must not spawn")

    def test_a_verify_that_outlives_its_ceiling_is_none_not_hang(self):
        """The kill must reach cmd.exe's child, not just the wrapper.

        A verify command is human-editable on the approval card, so a hang is
        the expected case here, and `cmd.exe /c` runs the real test runner one
        level below the wrapper: killing only the wrapper orphaned it, holding
        the workspace. The pid assertion is the property -- the whole tree dies
        -- and the wrapper kill is checked only because it genuinely still
        happens, as the backstop after the tree kill. Ordering itself is not
        observable here (taskkill_tree is mocked); ForceKillTreeLiveTests owns
        that proof with a real tree.
        """
        killed = []

        class Slow:
            pid = 9

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired(["cmd.exe"], timeout)

            def kill(self):
                killed.append(True)

        # No unit test may shell out to a real taskkill.
        with mock.patch.object(qr, "taskkill_tree", return_value=True) as tree:
            self.assertIsNone(qr.run_verify(
                "slow", "C:/ws", popen=lambda a, **k: Slow()))
        tree.assert_called_once_with(9)
        self.assertEqual(killed, [True], "the wrapper is still killed too")


class StatusMatrixTests(unittest.TestCase):
    """decide_status(): R1 in one place, and exit_code is not an argument."""

    def test_the_function_takes_no_exit_code(self):
        """R1a is structural: a weird return value cannot reach the verdict."""
        names = set(inspect.signature(qr.decide_status).parameters)
        self.assertEqual(names,
                         {"cancelled", "changed_files", "verify_cmd",
                          "verify_exit"})

    def test_cancelled_wins_over_everything(self):
        self.assertEqual(qr.decide_status(
            cancelled=True, changed_files=("a.py",), verify_cmd="t",
            verify_exit=0), "cancelled")

    def test_empty_diff_is_failed_even_on_success(self):
        """Measured run B: subtype success, num_turns 6, nothing changed."""
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=(), verify_cmd="t",
            verify_exit=0), "failed")

    def test_changes_without_a_verify_command_are_unobserved(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd=None,
            verify_exit=None), "unobserved")

    def test_changes_with_a_passing_verify_are_completed(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd="t",
            verify_exit=0), "completed")

    def test_changes_with_a_failing_verify_are_failed(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd="t",
            verify_exit=1), "failed")

    def test_an_unmeasured_effect_is_not_an_empty_diff(self):
        """None means the probe never answered: never the empty-diff row."""
        for verify_cmd, verify_exit in (("t", 0), (None, None), ("t", None)):
            self.assertEqual(qr.decide_status(
                cancelled=False, changed_files=None, verify_cmd=verify_cmd,
                verify_exit=verify_exit), "unobserved")

    def test_cancelled_beats_an_unmeasured_effect(self):
        self.assertEqual(qr.decide_status(
            cancelled=True, changed_files=None, verify_cmd=None,
            verify_exit=None), "cancelled")

    def test_the_vocabulary_is_the_ledgers(self):
        """The ledger owns these names; no new status is invented here."""
        decided = [
            qr.decide_status(cancelled=True, changed_files=("a.py",),
                             verify_cmd="t", verify_exit=0),
            qr.decide_status(cancelled=False, changed_files=("a.py",),
                             verify_cmd="t", verify_exit=0),
            qr.decide_status(cancelled=False, changed_files=(),
                             verify_cmd="t", verify_exit=0),
            qr.decide_status(cancelled=False, changed_files=("a.py",),
                             verify_cmd=None, verify_exit=None),
        ]
        self.assertEqual(set(decided),
                         {"cancelled", "completed", "failed", "unobserved"})


class JobLayerTests(unittest.TestCase):
    def test_create_kill_job_is_unusable_without_kernel32(self):
        self.assertEqual(qr.create_kill_job(kernel32=False), (None, False))

    def test_create_kill_job_reports_a_failed_creation(self):
        kernel32 = mock.Mock()
        kernel32.CreateJobObjectW.return_value = 0
        self.assertEqual(qr.create_kill_job(kernel32=kernel32), (None, False))
        kernel32.SetInformationJobObject.assert_not_called()

    def test_a_rejected_limit_falls_back_to_unusable_and_closes(self):
        kernel32 = mock.Mock()
        kernel32.CreateJobObjectW.return_value = 7
        kernel32.SetInformationJobObject.return_value = 0
        self.assertEqual(qr.create_kill_job(kernel32=kernel32), (None, False))
        kernel32.CloseHandle.assert_called_once_with(7)

    def test_the_limit_is_written_as_kill_on_close_at_class_nine(self):
        kernel32 = mock.Mock()
        kernel32.CreateJobObjectW.return_value = 7
        kernel32.SetInformationJobObject.return_value = 1
        job, usable = qr.create_kill_job(kernel32=kernel32)
        self.assertEqual((job, usable), (7, True))
        args = kernel32.SetInformationJobObject.call_args[0]
        self.assertEqual(args[0], 7)
        self.assertEqual(args[1], qr.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION)
        self.assertEqual(args[3], ctypes.sizeof(qr._ExtendedLimits))
        self.assertEqual(ctypes.sizeof(qr._ExtendedLimits), 144)

    def test_the_limit_flag_lands_where_windows_reads_it(self):
        self.assertEqual(
            qr._ExtendedLimits.BasicLimitInformation.offset
            + qr._BasicLimits.LimitFlags.offset, 16)
        self.assertEqual(qr.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, 0x2000)

    def test_assignment_needs_both_handles(self):
        kernel32 = mock.Mock()
        self.assertFalse(qr.assign_process_to_job(None, 5, kernel32=kernel32))
        self.assertFalse(qr.assign_process_to_job(5, None,
                                                  kernel32=kernel32))
        kernel32.AssignProcessToJobObject.assert_not_called()

    def test_assignment_reports_what_the_api_reports(self):
        kernel32 = mock.Mock()
        kernel32.AssignProcessToJobObject.return_value = 1
        self.assertTrue(qr.assign_process_to_job("job", 5,
                                                kernel32=kernel32))
        kernel32.AssignProcessToJobObject.return_value = 0
        self.assertFalse(qr.assign_process_to_job("job", 5,
                                                 kernel32=kernel32))

    def test_assignment_never_raises_at_the_caller(self):
        kernel32 = mock.Mock()
        kernel32.AssignProcessToJobObject.side_effect = OSError("boom")
        self.assertFalse(qr.assign_process_to_job("job", 5,
                                                 kernel32=kernel32))

    def test_close_job_swallows_a_kernel32_error(self):
        kernel32 = mock.Mock()
        kernel32.CloseHandle.side_effect = OSError("boom")
        qr.close_job("job", kernel32=kernel32)
        kernel32.CloseHandle.assert_called_once_with("job")
        qr.close_job(None, kernel32=kernel32)
        self.assertEqual(kernel32.CloseHandle.call_count, 1)

    def test_taskkill_builds_the_measured_command(self):
        seen = []

        def run(argv, **kwargs):
            seen.append(argv)
            return mock.Mock(returncode=0)

        self.assertTrue(qr.taskkill_tree(4242, run=run))
        self.assertEqual(seen, [["taskkill", "/PID", "4242", "/T", "/F"]])

    def test_taskkill_reports_a_nonzero_result(self):
        run = mock.Mock(return_value=mock.Mock(returncode=128))
        self.assertFalse(qr.taskkill_tree(4242, run=run))

    def test_taskkill_never_raises_and_never_invents_a_pid(self):
        self.assertFalse(qr.taskkill_tree(None, run=mock.Mock()))
        self.assertFalse(qr.taskkill_tree("not-a-pid", run=mock.Mock()))

        def boom(argv, **kwargs):
            raise OSError("no taskkill")

        self.assertFalse(qr.taskkill_tree(1, run=boom))


PARENT_SCRIPT = """
import os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "parent.txt"), "w") as handle:
    handle.write(str(os.getpid()))
while not os.path.exists(os.path.join(here, "go")):
    time.sleep(0.05)
child = subprocess.Popen([sys.executable, os.path.join(here, "grand.py")])
with open(os.path.join(here, "child.txt"), "w") as handle:
    handle.write(str(child.pid))
time.sleep(120)
"""

GRAND_SCRIPT = "import time\ntime.sleep(120)\n"


@unittest.skipIf(os.name != "nt", "Job Objects are a Windows mechanism")
class JobObjectLiveTests(unittest.TestCase):
    """A real two-level process tree: no CLI, no credits.

    Proves R7 end to end on this machine: the job handle that run_task closes
    takes the grandchild with it. Only a non-Windows host may skip it (the
    class gate); a Windows host that cannot build a kill-on-close job fails
    here, because that is the guard every delegated run depends on.
    """

    def wait_for(self, path, limit=5.0):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if os.path.exists(path):
                return Path(path).read_text().strip()
            time.sleep(0.05)
        return None

    def test_closing_the_job_kills_the_grandchild_too(self):
        folder = tempfile.mkdtemp(prefix="s4-job-")
        started = []
        job = None
        try:
            parent = os.path.join(folder, "parent.py")
            with open(parent, "w", encoding="utf-8") as handle:
                handle.write(PARENT_SCRIPT)
            with open(os.path.join(folder, "grand.py"), "w",
                      encoding="utf-8") as handle:
                handle.write(GRAND_SCRIPT)
            job, usable = qr.create_kill_job()
            if not usable:
                self.fail(
                    "kill-on-close is unavailable on this Windows host: "
                    "create_kill_job() returned no usable handle, so nothing "
                    "would kill a delegated process tree. Fix the cause "
                    "(CreateJobObjectW / SetInformationJobObject with class 9 "
                    "and JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE refused, or a "
                    "kernel32 that will not load) before any run is "
                    "delegated; do not ship the job path on a machine where "
                    "it cannot be proven.")
            process = subprocess.Popen([sys.executable, parent], cwd=folder)
            started.append(process)
            parent_pid = self.wait_for(os.path.join(folder, "parent.txt"))
            self.assertEqual(parent_pid, str(process.pid))
            self.assertTrue(qr.assign_process_to_job(job, process._handle),
                            "AssignProcessToJobObject must succeed here")
            open(os.path.join(folder, "go"), "w").close()
            child_pid = self.wait_for(os.path.join(folder, "child.txt"))
            self.assertIsNotNone(child_pid, "the grandchild never started")
            self.assertTrue(qr.process_is_alive(int(parent_pid)),
                            "positive control: the parent must be alive")
            self.assertTrue(qr.process_is_alive(int(child_pid)),
                            "positive control: the grandchild must be alive")
            qr.close_job(job)
            job = None
            process.wait(timeout=8)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if not qr.process_is_alive(int(child_pid)):
                    break
                time.sleep(0.05)
            self.assertFalse(qr.process_is_alive(int(parent_pid)),
                             "closing the job must kill the parent")
            self.assertFalse(qr.process_is_alive(int(child_pid)),
                             "closing the job must kill the whole tree")
        finally:
            for process in started:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=8)
            for name in ("parent.txt", "child.txt"):
                path = os.path.join(folder, name)
                if os.path.exists(path):
                    pid = int(Path(path).read_text().strip() or 0)
                    if qr.process_is_alive(pid):
                        qr.taskkill_tree(pid)
            if job is not None:
                qr.close_job(job)
            self.remove(folder)

    def remove(self, folder):
        for _ in range(20):
            try:
                shutil.rmtree(folder)
                return
            except OSError:
                time.sleep(0.1)
        self.fail(f"temporary tree survived: {folder}")

    def test_a_real_child_survives_until_the_handle_closes(self):
        """process_is_alive must not report every live pid as dead."""
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(qr.process_is_alive(process.pid))
        finally:
            process.kill()
            process.wait(timeout=8)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and qr.process_is_alive(
                process.pid):
            time.sleep(0.05)
        self.assertFalse(qr.process_is_alive(process.pid))


class _ProcessEntry32W(ctypes.Structure):
    """PROCESSENTRY32W as an x64 host lays it out.

    th32DefaultHeapID is a ULONG_PTR, not a DWORD: size it wrong and
    th32ParentProcessID is read from the middle of the name and every parent
    match comes back empty -- the silent failure mode for the test below.
    """
    _fields_ = [("dwSize", ctypes.c_uint32),
                ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260)]


_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def _snapshot_kernel32():
    """A prototyped kernel32 for the process list, or None off Windows.

    The snapshot handle must travel as a full-width POINTER: with the default
    c_int restype it is truncated on the way out and handed back to
    Process32FirstW as a different number.
    """
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_errno=True)
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32,
                                                      ctypes.c_uint32]
        entry = ctypes.POINTER(_ProcessEntry32W)
        kernel32.Process32FirstW.restype = ctypes.c_bool
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, entry]
        kernel32.Process32NextW.restype = ctypes.c_bool
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p, entry]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    except Exception:
        return None
    return kernel32


def _child_pids(parent_pid, exe_name=None, kernel32=None):
    """Every live pid whose toolhelp parent is parent_pid.

    Test-only: the process under assertion is one the test never spawned and
    cannot guess. `cmd.exe /c <command>` gives that command a pid of its own,
    one level below the handle Popen holds, so reaching it takes a snapshot,
    not a mock. Any enumeration failure returns [], which makes the caller's
    positive control fail out loud instead of passing on an empty list.
    """
    kernel32 = _snapshot_kernel32() if kernel32 is None else kernel32
    wanted = (exe_name or "").lower()
    if not kernel32 or not parent_pid:
        return []
    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return []
    found = []
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return []
        while True:
            if entry.th32ParentProcessID == int(parent_pid):
                name = (entry.szExeFile or "").lower()
                if not wanted or name == wanted:
                    found.append(int(entry.th32ProcessID))
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    except Exception:
        return []
    finally:
        try:
            kernel32.CloseHandle(snap)
        except Exception:
            pass
    return found


def _taskkill_answers():
    """Whether this host can run the tree kill at all.

    Probed the way taskkill_tree invokes it -- a bare name through the shell
    search -- and with /? so the probe cannot kill anything. A host without
    taskkill skips: the fallback it stands for is the thing being tested, and a
    failure here would report the machine, not the code.
    """
    try:
        probe = subprocess.run(["taskkill", "/?"], capture_output=True,
                               timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return getattr(probe, "returncode", 1) == 0


TASKKILL_ANSWERS = _taskkill_answers()


@unittest.skipIf(os.name != "nt",
                 "the taskkill fallback is a Windows process-tree mechanism")
@unittest.skipUnless(TASKKILL_ANSWERS,
                     "taskkill is not runnable on this host")
class ForceKillTreeLiveTests(unittest.TestCase):
    """The leg ordering, on a real wrapper and a real grandchild.

    This is the one test in the file that cannot be mocked. A patched
    taskkill_tree always "succeeds", so it can never show the finding the fix
    is about: process.kill() takes the cmd.exe wrapper down first, and a
    taskkill /T of an already-dead pid resolves no children at all -- measured
    here: it exits non-zero and the grandchild outlives the whole call. The
    wrapper is therefore a real cmd.exe (the exact shape run_verify spawns) and
    the orphan a real ping.exe, and the assertion is on the ping, never on the
    wrapper -- a wrapper-only assertion passes against the bug.
    """

    # -n 120 outlives the test by minutes, so a survivor is the bug's own
    # witness rather than a ping that simply finished.
    WRAPPER_ARGV = ("cmd.exe", "/c", "ping", "-n", "120", "127.0.0.1")
    GRANDCHILD = "ping.exe"

    def wait_for_grandchild(self, wrapper_pid, limit=6.0):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            kids = _child_pids(wrapper_pid, self.GRANDCHILD)
            if kids:
                return kids[0]
            time.sleep(0.05)
        return None

    def wait_until_gone(self, pid, limit=6.0):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline and qr.process_is_alive(pid):
            time.sleep(0.05)
        return not qr.process_is_alive(pid)

    def test_the_tree_kill_reaches_the_grandchild_of_a_real_wrapper(self):
        self.grandchild = None
        self.process = subprocess.Popen(
            self.WRAPPER_ARGV, stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # Every path out of here, including a failed assertion, has to leave no
        # ping behind: the tree goes first while the wrapper is alive, then the
        # survivor on its own number, which this test still holds a handle to.
        self.addCleanup(self.finish_cleanup)
        self.grandchild = self.wait_for_grandchild(self.process.pid)
        self.assertIsNotNone(
            self.grandchild,
            "cmd.exe never spawned a visible ping.exe child, so this host "
            "does not show the two-level tree the fallback exists for; fix "
            "the probe (_child_pids) before trusting this test, do not "
            "delete it")
        self.assertTrue(qr.process_is_alive(self.process.pid),
                        "positive control: the wrapper must be alive")
        self.assertTrue(qr.process_is_alive(self.grandchild),
                        "positive control: the grandchild must be alive")

        qr._force_kill_tree(self.process)

        gone = self.wait_until_gone(self.grandchild)
        self.assertTrue(
            gone,
            f"the grandchild pid {self.grandchild} outlived _force_kill_tree: "
            "the direct kill ran before the tree kill, so taskkill /T was "
            "handed a dead wrapper pid, found no children, and left the real "
            "command running in the workspace")
        self.assertFalse(qr.process_is_alive(self.process.pid),
                         "the wrapper has to die with its tree")

    def finish_cleanup(self):
        try:
            if self.process.poll() is None:
                qr.taskkill_tree(self.process.pid)
                self.process.kill()
            self.process.wait(timeout=8)
        except Exception:
            pass
        grandchild = getattr(self, "grandchild", None)
        if grandchild is not None and qr.process_is_alive(grandchild):
            qr.taskkill_tree(grandchild)


if __name__ == "__main__":
    unittest.main()
