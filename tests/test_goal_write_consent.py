"""Phase 13 consent half: a standing goal may not touch the machine unless a human said so.

Three surfaces, and the split is the point. The store is the only place this flag can be minted,
so the first group is about the field and its writer: a goal created before the flag existed
still loads (the exact-key check would otherwise reject the operator's whole file), a value
that arrives as a string is refused rather than coerced (a permissive loader turns a hostile
field into authority), and the only path that changes it is one a human is on the other end
of. The loop is where the flag is spent, so the second group is about the one function every
call passes through, `authorize`, and about a pass that cannot modify anything knowing it
cannot. The third is the ask itself: the act that lifts the ban, and what it does when there is
nobody awake to be asked.

The fixture shape is copied from `tests/test_standing_goals.py` on purpose: same temp store,
same injected clock, so the two files read as one suite. Nothing here reaches the desktop, the
network, or a model; the legs that enter the loop use the injectable `run` seam and the
provider stubs this repo already requires for anything crossing that boundary.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import agent
import kali_bus
import standing_goals as sg


# What the operator is told, and what the model is told, when a pass has no authority to
# write. One constant so the two can never drift into different sentences.
REFUSAL = ("This goal has not been granted write permission by the user. Ask the user to "
           "enable write consent for this goal.")


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "standing_goals.json"
        self.store = sg.StandingGoals(path=self.path)


class SchemaVersionTests(StoreCase):
    """The consent field is a real schema change, and both shapes stay readable.

    Bumping the stamp without accepting the old one would make the operator's existing
    `standing_goals.json` unreadable on the next boot, which is a worse outcome than the
    hole being closed. Accepting both is safe only because the missing key means "no".
    """

    def test_the_store_writes_the_new_version(self):
        self.assertEqual(sg.SCHEMA_VERSION, 2)
        self.store.add_goal("x")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)

    def test_both_supported_versions_are_readable(self):
        self.assertEqual(sg.SUPPORTED_SCHEMA_VERSIONS, frozenset({1, 2}))
        self.assertIn(sg.SCHEMA_VERSION, sg.SUPPORTED_SCHEMA_VERSIONS)

    def test_a_version_nobody_shipped_still_fails_closed(self):
        row = dict(self.store.add_goal("x"), allow_writes=True)
        for version in (3, 0, "2", None):
            with self.subTest(version=version):
                with self.assertRaises(sg.StandingGoalsError):
                    sg._validate({"version": version, "goals": [row]})

    def test_a_v1_file_becomes_v2_once_anything_writes_to_it(self):
        # One-way on purpose: the reader never rewrites the file just to restamp it, but the
        # first real change carries the current shape, so the old version drains away.
        row = self.store.add_goal("x")
        row.pop("allow_writes")
        self.path.write_text(json.dumps({"version": 1, "goals": [row]}), encoding="utf-8")
        self.assertEqual(self.store.list_goals()[0]["allow_writes"], False)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 1,
                         "a read must not touch the file")
        self.store.set_write_consent(row["id"], True, via="human")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)

    def test_the_version_stamp_is_not_what_protects_the_flag(self):
        # A file that claims version 1 while carrying `allow_writes: true` loads as granted.
        # That is deliberate: the stamp records shape, not authority, and anyone who can
        # write this JSON can write anything. What keeps a model from granting itself is
        # `set_write_consent`'s `via` check, pinned above, and the enforcement in the loop.
        row = self.store.add_goal("x")
        row.pop("allow_writes")
        self.path.write_text(
            json.dumps({"version": 1, "goals": [dict(row, allow_writes=True)]}),
            encoding="utf-8")
        self.assertTrue(self.store.list_goals()[0]["allow_writes"])
        self.assertEqual(self.store.get_goal(row["id"])["allow_writes"], True)


class ConsentFieldTests(StoreCase):
    def test_a_new_goal_cannot_modify_anything_by_default(self):
        self.assertFalse(self.store.add_goal("tidy downloads")["allow_writes"])

    def test_a_store_written_before_this_change_still_loads_and_refuses(self):
        # This is the migration: the old record has no key at all, and the exact-key
        # check would otherwise reject the operator's whole file.
        row = self.store.add_goal("legacy")
        row.pop("allow_writes")
        self.path.write_text(json.dumps({"version": 1, "goals": [row]}), encoding="utf-8")
        loaded = sg.StandingGoals(path=self.path).list_goals()
        self.assertEqual(len(loaded), 1)
        self.assertFalse(loaded[0]["allow_writes"])
        self.assertIn("allow_writes", loaded[0],
                      "the reader fills the key, so the shape pin still holds")

    def test_a_non_boolean_consent_value_is_rejected_not_coerced(self):
        # Coercing "yes" or 1 to True is how a permissive loader turns a hostile field
        # into authority. Absent is the only thing that defaults.
        row = dict(self.store.add_goal("x"), allow_writes="yes")
        with self.assertRaises(sg.StandingGoalsError):
            sg._validate({"version": 1, "goals": [row]})

    def test_a_foreign_key_is_still_rejected(self):
        # Relaxing the check for one optional key must not turn it into an open shape.
        row = dict(self.store.add_goal("x"), granted_by="telegram")
        with self.assertRaises(sg.StandingGoalsError):
            sg._validate({"version": 1, "goals": [row]})

    def test_only_the_human_path_changes_it(self):
        goal = self.store.add_goal("x")
        self.store.set_write_consent(goal["id"], True, via="human")
        self.assertTrue(self.store.list_goals()[0]["allow_writes"])

    def test_the_model_facing_caller_cannot_name_itself_a_human(self):
        goal = self.store.add_goal("x")
        for via in ("model", "agent", "", None, "Human"):
            with self.subTest(via=via):
                with self.assertRaises(sg.StandingGoalsError):
                    self.store.set_write_consent(goal["id"], True, via=via)
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])

    def test_a_grant_argument_that_is_not_a_boolean_is_refused(self):
        # The loader refuses a stored string; this is the writer's half. A caller that can
        # hand `"yes"` to the human path and get a coercion has found the same door the
        # hostile file would have used, one handle closer.
        goal = self.store.add_goal("x")
        for bad in ("yes", 1, "true", [], None):
            with self.subTest(allow=bad):
                with self.assertRaises(sg.StandingGoalsError):
                    self.store.set_write_consent(goal["id"], bad, via="human")
        self.assertFalse(self.store.list_goals()[0]["allow_writes"],
                         "a refused grant must not have written anything either")

    def test_consent_survives_a_reload(self):
        goal = self.store.add_goal("x")
        self.store.set_write_consent(goal["id"], True, via="human")
        self.assertTrue(sg.StandingGoals(path=self.path).list_goals()[0]["allow_writes"])

    def test_revoking_works_the_same_way(self):
        goal = self.store.add_goal("x")
        self.store.set_write_consent(goal["id"], True, via="human")
        self.store.set_write_consent(goal["id"], False, via="human")
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])

    def test_an_unknown_goal_id_is_a_key_error_not_a_silent_yes(self):
        with self.assertRaises(KeyError):
            self.store.set_write_consent("nope", True, via="human")


class CallClassificationTests(unittest.TestCase):
    """What one call would do, read from the action it resolves to rather than its spelling.

    The name is not the effect: a cluster answers for nine verbs and a retired alias answers
    for exactly one. A gate that read `tool` alone would either block every `files` call,
    which makes a read-only goal useless, or allow every one, which makes the gate decorative.
    """

    def test_a_write_action_on_a_cluster_is_blocked(self):
        self.assertTrue(agent._read_only_pass_blocks(
            "files", {"action": "move", "input": "a|b"}))

    def test_a_read_action_on_the_same_cluster_runs(self):
        self.assertFalse(agent._read_only_pass_blocks(
            "files", {"action": "find", "input": "Downloads"}))

    def test_a_retired_alias_cannot_smuggle_a_write_past_the_cluster_name(self):
        # ALIASES maps the old spelling to (domain, action); reading the effect from
        # the spelling instead of the resolved pair is the bug this leg exists to catch.
        # Every write alias is checked, because one retired name is a typo waiting to be
        # the only one the gate knew about.
        candidates = []
        for alias, (domain, action) in agent.ALIASES.items():
            spec = agent.TOOL_REGISTRY.get(domain)
            if spec is not None and spec.action_effects.get(action) != "read_only":
                candidates.append((alias, domain, action))
        self.assertTrue(candidates, "the alias table has no write left to test against")
        for alias, domain, action in candidates:
            with self.subTest(alias=alias):
                self.assertTrue(agent._read_only_pass_blocks(alias, {"input": "x"}),
                                f"{alias} resolves to {domain}|{action}")

    def test_a_retired_read_alias_still_runs(self):
        # The mirror of the leg above: a gate that blocked every alias would pass it too,
        # and an unattended goal that cannot read anything is a goal that reports nothing.
        reads = []
        for alias, (domain, action) in agent.ALIASES.items():
            spec = agent.TOOL_REGISTRY.get(domain)
            if spec is not None and spec.action_effects.get(action) == "read_only":
                reads.append((alias, domain, action))
        self.assertTrue(reads, "the alias table has no read left to test against")
        for alias, domain, action in reads:
            with self.subTest(alias=alias):
                self.assertFalse(agent._read_only_pass_blocks(alias, {"input": "x"}),
                                 f"{alias} resolves to {domain}|{action}")

    def test_a_nested_action_spelling_is_classified_too(self):
        # The loop accepts `{"input": {"action": ...}}` as well as a sibling key, and a
        # gate that read only the sibling would let the nested form walk straight past it.
        self.assertTrue(agent._read_only_pass_blocks(
            "files", {"input": {"action": "write", "path": "x", "content": "y"}}))

    def test_a_tool_the_registry_does_not_know_is_a_write(self):
        # Fail closed: an unclassifiable call is refused rather than guessed at.
        self.assertTrue(agent._read_only_pass_blocks("something-new", {"input": "x"}))

    def test_a_bare_cluster_name_without_an_action_is_a_write(self):
        # No action means no way to prove it reads, and the declared worst is what the
        # registry itself reports for such a call.
        self.assertTrue(agent._read_only_pass_blocks("files", {"input": "Downloads"}))

    def test_the_loops_own_plumbing_is_never_blocked(self):
        for tool, args in (("done", {"input": "finished"}),
                           ("chat", {"input": "hi"}),
                           ("scratchpad_write", {"key": "k", "text": "t"}),
                           ("scratchpad_read", {"id": "obs-1"})):
            with self.subTest(tool=tool):
                self.assertFalse(agent._read_only_pass_blocks(tool, args))

    def test_a_read_only_pass_cannot_widen_its_own_surface(self):
        # `request_tool` is the one call whose effect is somebody else's, so it is judged on
        # the row it asks for: `gmail` sends, `info` does not.
        self.assertTrue(agent._read_only_pass_blocks("request_tool", {"input": "gmail"}))
        self.assertFalse(agent._read_only_pass_blocks("request_tool", {"input": "info"}))

    def test_an_unregistered_external_name_cannot_be_requested(self):
        # `request_tool` is how a pass reaches tools this file has never seen, so an
        # unknown name has to be a refusal; the whole point of failing closed is here.
        self.assertTrue(agent._read_only_pass_blocks(
            "request_tool", {"input": "not-a-real-tool"}))
        self.assertTrue(agent._read_only_pass_blocks("request_tool", {"input": ""}))

    def test_system_control_counts_as_a_write(self):
        # Three effect classes exist and only one of them is safe to run unattended. The
        # gate is phrased as "allow the reads", so a fourth class refuses itself.
        self.assertTrue(agent._read_only_pass_blocks(
            "system", {"action": "open_app", "input": "notepad"}))


class PassDecisionTests(StoreCase):
    """Which passes run read-only, read from what the loop is actually handed."""

    def _flag(self, *, allow_writes, attached):
        seen = {}

        def fake(objective, **kwargs):
            seen.update(kwargs)
            return types.SimpleNamespace(loop_result=object())

        goal = dict(self.store.add_goal("tidy"),
                    body="Move the PDFs into Archive/", allow_writes=allow_writes)
        with mock.patch.object(kali_bus, "is_attached", return_value=attached), \
             mock.patch.object(agent, "_goal_report", return_value={}):
            agent._run_standing_goal(goal, run=fake)
        return seen["read_only_pass"]

    def test_no_consent_means_a_read_only_pass(self):
        self.assertTrue(self._flag(allow_writes=False, attached=True))

    def test_consent_without_a_listener_is_still_read_only(self):
        # Nobody can approve a surprise, so the grant is inert while the GUI is closed.
        self.assertTrue(self._flag(allow_writes=True, attached=False))

    def test_consent_plus_a_listener_is_the_only_full_pass(self):
        self.assertFalse(self._flag(allow_writes=True, attached=True))

    def test_a_goal_record_that_predates_the_flag_is_read_only(self):
        # `get` without a default is how a migration becomes a crash: a row loaded from an
        # old file has the key filled, but a caller that built one by hand may not.
        goal = dict(self.store.add_goal("tidy"))
        goal.pop("allow_writes")
        with mock.patch.object(kali_bus, "is_attached", return_value=True), \
             mock.patch.object(agent, "_goal_report", return_value={}):
            seen = {}
            agent._run_standing_goal(
                goal, run=lambda objective, **kw: (seen.update(kw) or
                                                   types.SimpleNamespace(
                                                       loop_result=object())))
        self.assertTrue(seen["read_only_pass"])


class UnattendedPassTests(StoreCase):
    """The hole, end to end: a heartbeat that wants a file moved and has no permission to move it.

    Everything real is kept real here -- the store, the router, the loop, the executor seam --
    because a gate proven only on a predicate is a gate proven on a guess about where calls
    actually go through. Two seams are stubbed and only two: the provider replies, since a leg
    must not spend a model call, and the verifier's judgement, since this leg is about whether
    the machine was touched rather than about whether the goal was met.

    The refused leg asserts on the consent line in the step log, not on the absence of a file.
    A missing file proves nothing on its own; a tool the operator never permitted could fail
    for nine reasons, and a leg that passes for any of them is a leg that tests nothing.
    """

    def setUp(self):
        super().setUp()
        for name in ("_clear_turn_route", "_clear_copilot_runtime"):
            getattr(agent, name)()
            self.addCleanup(getattr(agent, name))
        self.executed = []
        patchers = [
            mock.patch.object(agent, "GROUP_MODE", False),
            mock.patch("rag_tool.search_documents", return_value=""),
            # Both transports, per the repo rule for anything crossing this boundary:
            # a leg that reaches a provider is a leg that costs money and answers to nobody.
            mock.patch.object(agent, "_call_deepseek_native",
                              side_effect=AssertionError("leg reached a provider")),
            mock.patch.object(agent, "ask_llm_direct",
                              side_effect=AssertionError("leg reached a provider")),
            mock.patch.object(agent, "_autonomous_judge",
                              return_value=agent.autonomous_engine.Verification(
                                  False, "leg: judgement is not what is under test")),
            mock.patch.object(agent, "execute_tool",
                              side_effect=lambda action: (
                                  self.executed.append(action) or "ok")),
            mock.patch.object(sg, "default_store", return_value=self.store),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_call(self):
        return json.dumps({"tool": "files", "args": {
            "action": "write", "input": "notes.txt|the operator never approved this"}})

    def _pass(self, *, consent, attached):
        goal = self.store.add_goal("tidy downloads",
                                   body="Move the report out of Downloads into Archive")
        if consent:
            self.store.set_write_consent(goal["id"], True, via="human")
        self.target = Path(self.path.parent) / "notes.txt"
        steps = []
        with mock.patch.object(kali_bus, "is_attached", return_value=attached), \
             mock.patch.object(agent, "_autonomous_native_reply",
                               side_effect=[self._write_call(), "DONE"]):
            # The exact call `standing_goals.run_due` makes, so the gate is proven on the
            # path a heartbeat takes rather than on a neighbouring one.
            report = agent._run_standing_goal(
                self.store.get_goal(goal["id"]),
                sg.objective_text(self.store.get_goal(goal["id"])),
                on_step=steps.append)
        return steps, report

    def test_an_unconsented_goal_reaches_no_executor(self):
        steps, report = self._pass(consent=False, attached=True)
        self.assertEqual(self.executed, [], "nothing may run without consent")
        self.assertFalse(self.target.exists())
        joined = "\n".join(steps)
        self.assertIn("[blocked] files", joined,
                      "a refusal has to read as a refusal in the history, not as a failure")
        self.assertIn("not been granted write permission", joined)
        self.assertIn("not been granted write permission", report["note"],
                      "and in what the operator reads back on the goal")

    def test_the_same_goal_with_consent_and_a_listener_reaches_the_executor(self):
        steps, _report = self._pass(consent=True, attached=True)
        self.assertEqual(len(self.executed), 1, self.executed)
        self.assertEqual(self.executed[0]["input"]["action"], "write")
        self.assertNotIn("[blocked] files", "\n".join(steps))

    def test_a_granted_flag_on_a_machine_nobody_is_listening_to_still_refuses(self):
        # The second half of the ruling: consent is only meaningful while a human can see
        # what the grant authorises, so a closed GUI makes the flag inert rather than silent.
        steps, _report = self._pass(consent=True, attached=False)
        self.assertEqual(self.executed, [])
        self.assertIn("[blocked] files", "\n".join(steps))

    def test_the_heartbeat_carries_the_refusal_to_the_goal_it_refused(self):
        # The pass above is the mechanism; this one is the consequence a person sees. A
        # refusal that never reaches the record reads as a goal that quietly did nothing.
        goal = self.store.add_goal("tidy downloads",
                                   body="Move the report out of Downloads into Archive")
        with mock.patch.object(kali_bus, "is_attached", return_value=True), \
             mock.patch.object(agent, "_autonomous_native_reply",
                               side_effect=[self._write_call(), "DONE"]):
            agent.run_goal_heartbeat(store=self.store)
        stored = self.store.list_goals()[0]
        self.assertEqual(self.executed, [])
        self.assertIn("not been granted write permission", stored["notes"][0])
        self.assertTrue(stored["spent"]["checks"], "the check was charged, not skipped")


class ConsentAskTests(StoreCase):
    """The ask half: the only way a goal gains consent is a person answering a dialog.

    `goals[consent]` is the one act in the row that reaches a human, and the two things it
    must never do are grant without asking and ask where nobody can hear it. A dialog with no
    listener behind it times out as a denial, which reads to a model as "the operator said no"
    -- so the headless case returns before it opens one.
    """

    def setUp(self):
        super().setUp()
        self.goal_id = self.store.add_goal("tidy")["id"]
        # The row handler reaches the store through `default_store`, exactly as
        # tests/test_goals_cluster.py does; without this a leg would approve the real file.
        # `add` also registers the heartbeat cron row, which is never a test's to touch.
        for name in ("default_store", "ensure_heartbeat_job"):
            patcher = mock.patch.object(sg, name,
                                        return_value=self.store if name == "default_store"
                                        else "stubbed")
            patcher.start()
            self.addCleanup(patcher.stop)

    def _call(self, action, argument=""):
        return agent.TOOL_REGISTRY.get("goals").func({"action": action, "input": argument})

    def test_the_row_declares_consent_as_a_write_not_a_system_control(self):
        # The dialog inside the handler is unconditional, so the label buys no safety -- and
        # promoting the row would make `goals|list` unspeakable inside a read-only pass, which
        # is the one pass that has to be able to report what it is blocked on.
        spec = agent.TOOL_REGISTRY.get("goals")
        self.assertEqual(spec.action_effects["consent"], "write")
        self.assertEqual(spec.effect_class, "write")
        self.assertIn("consent", spec.input_schema["properties"]["action"]["enum"])

    def test_consent_needs_a_listener_even_when_the_flag_is_already_set(self):
        # A read-only pass is what an unconsented goal runs, so the act that lifts the ban
        # has to be liftable by a person: a self-classified `write` is refused at authorize.
        self.assertTrue(agent._read_only_pass_blocks("goals",
                            {"action": "consent", "input": "tidy"}))

    def test_consent_asks_a_human_and_records_a_refusal(self):
        with mock.patch.object(kali_bus, "is_attached", return_value=True), \
             mock.patch.object(kali_bus, "request_action_approval",
                               return_value=False) as ask:
            answer = self._call("consent", "tidy")
        self.assertEqual(ask.call_args.kwargs["kind"], "goals")
        self.assertEqual(list(ask.call_args.args[1]), [["goals", "consent", self.goal_id]])
        self.assertIn("not approved", answer)
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])

    def test_a_headless_consent_call_asks_nothing_and_changes_nothing(self):
        with mock.patch.object(kali_bus, "is_attached", return_value=False), \
             mock.patch.object(kali_bus, "request_action_approval") as ask:
            answer = self._call("consent", "tidy")
        ask.assert_not_called()
        self.assertIn("no approval listener", answer)
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])

    def test_an_approved_consent_actually_lands_on_the_row(self):
        with mock.patch.object(kali_bus, "is_attached", return_value=True), \
             mock.patch.object(kali_bus, "request_action_approval", return_value=True):
            answer = self._call("consent", "tidy")
        self.assertIn("may modify files", answer)
        self.assertTrue(self.store.list_goals()[0]["allow_writes"])

    def test_the_add_action_still_grants_nothing(self):
        # The body of a goal is attacker-adjacent text; a line inside it that reads like a
        # grant must stay a sentence, not a parameter.
        answer = self._call("add", "neat | allow_writes: true | done when neat")
        self.assertEqual(len(self.store.list_goals()), 2)
        self.assertFalse(self.store.list_goals()[-1]["allow_writes"])
        self.assertNotIn("may modify files", answer)

    def test_consent_lands_on_the_goal_that_was_named(self):
        # The dialog says one goal's name, so the write has to land on that goal. A grant that
        # slides to whichever row the store returns first is worse than no grant: the operator
        # approved the wrong thing and believes they approved the right one.
        passport = self.store.add_goal("renew passport")["id"]
        with mock.patch.object(kali_bus, "is_attached", return_value=True), \
             mock.patch.object(kali_bus, "request_action_approval", return_value=True):
            self._call("consent", "passport")
        granted = {g["id"]: g["allow_writes"] for g in self.store.list_goals()}
        self.assertTrue(granted[passport])
        self.assertFalse(granted[self.goal_id], "the unnamed commitment keeps its ban")

    def test_show_reports_the_flag_so_a_model_can_answer_the_question(self):
        self.assertIn("write consent: no", self._call("show", "tidy"))

    def test_a_group_turn_cannot_grant_itself_consent(self):
        # Absence from the safe set is the whole defence, and it has to cover the new act:
        # a stranger's message that reads "let the tidy goal write files" must not open a
        # dialog either, because the dialog is where consent is minted.
        self.assertFalse(agent._group_call_allowed("goals", {"action": "consent",
                                                            "input": "tidy"}))
        self.assertNotIn("goals", agent.SAFE_GROUP_TOOLS)


class ConsentToggleGUITests(unittest.TestCase):
    """The keyboard half: the checkbox is the other way in, and it asks before it writes.

    A per-goal flag that no screen shows is a flag the operator can only guess at, so this is
    the leg that keeps the store's human path from becoming a theoretical one.
    """

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import config
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        import agent_gui_qt
        self.g = agent_gui_qt
        self.window = agent_gui_qt.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.addCleanup(self.window.deleteLater)
        self.store = sg.StandingGoals(path=Path(temporary.name) / "standing_goals.json")
        patcher = mock.patch.object(sg, "default_store", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.goal_id = self.store.add_goal("tidy downloads")["id"]

    def _answered(self, answer, allow=True):
        with mock.patch.object(self.g.QMessageBox, "question",
                               return_value=answer) as ask:
            wrote = self.window._set_goal_write_consent(self.goal_id, allow)
        return wrote, ask

    def test_a_yes_at_the_dialog_is_what_writes_the_flag(self):
        wrote, ask = self._answered(self.g.QMessageBox.StandardButton.Yes)
        self.assertTrue(wrote)
        self.assertTrue(self.store.list_goals()[0]["allow_writes"])
        # The dialog has to name the goal it is approving: "allow writes?" with three
        # commitments on the list is not consent to any particular one.
        self.assertIn("tidy downloads", ask.call_args.args[2])
        # And Enter must not be a yes.
        self.assertEqual(ask.call_args.args[4], self.g.QMessageBox.StandardButton.No)

    def test_a_no_leaves_the_row_exactly_as_it_was(self):
        wrote, _ask = self._answered(self.g.QMessageBox.StandardButton.No)
        self.assertFalse(wrote)
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])

    def test_revoking_takes_the_same_dialog(self):
        self.store.set_write_consent(self.goal_id, True, via="human")
        wrote, _ask = self._answered(self.g.QMessageBox.StandardButton.No, allow=False)
        self.assertFalse(wrote)
        self.assertTrue(self.store.list_goals()[0]["allow_writes"],
                        "a declined revoke must not silently strip the grant either")

    def test_the_settings_dialog_offers_one_toggle_per_goal(self):
        from PySide6.QtWidgets import QCheckBox
        self.store.add_goal("renew passport")
        self.window.open_settings()
        self.addCleanup(self.window._close_settings)
        boxes = [b for b in self.window._settings_overlay.findChildren(QCheckBox)
                 if b.objectName().startswith("goal-consent:")]
        self.assertEqual(sorted(b.objectName() for b in boxes),
                         sorted(f"goal-consent:{g['id']}"
                                for g in self.store.list_goals()))
        tidy = [b for b in boxes if b.objectName() == f"goal-consent:{self.goal_id}"][0]
        self.assertFalse(tidy.isChecked(), "the box mirrors the stored flag, not a default")

    def test_a_toggle_the_operator_declines_does_not_stay_checked(self):
        # The view must not lie about the store after a refusal, or the next operator reads
        # a grant that was never given.
        from PySide6.QtWidgets import QCheckBox
        self.window.open_settings()
        self.addCleanup(self.window._close_settings)
        box = [b for b in self.window._settings_overlay.findChildren(QCheckBox)
               if b.objectName() == f"goal-consent:{self.goal_id}"][0]
        with mock.patch.object(self.g.QMessageBox, "question",
                               return_value=self.g.QMessageBox.StandardButton.No):
            box.setChecked(True)
        self.assertFalse(box.isChecked())
        self.assertFalse(self.store.list_goals()[0]["allow_writes"])


if __name__ == "__main__":
    unittest.main()
