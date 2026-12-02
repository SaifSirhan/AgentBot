"""The `files` domain tool (roadmap Phase 1 step 4, spec §8 step 4).

Ten names that all spell a path — `read_file`, `find_files`, `write_file`,
`patch_file`, `move_files`, `make_folder`, `find_and_open_folder`,
`list_symbols`, `repo_map`, `read_artifact` — become one declaration whose
`action` decides what happens. This is the second mixed-effect cluster and the
first one that carries an approval gate, so every test here pins a property on
the *resolved action* rather than the tool name: an action that inherits the
cluster's worst class would either lose its batching parallelism or let a write
ride along with reads, and a dispatcher that reached the raw `move_files`
handler instead of `move_files_tool` would let the model approve its own
irreversible move (roadmap §7.3).

Run: python -m unittest tests.test_files_cluster -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import artifact_store
import autonomous_loop
import tool_registry
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

# The reads: each one only observes, so two of them may run at once.
READ_ACTIONS = ("find", "read", "symbols", "repo_map", "artifact")
# Each one changes the disk, so none may batch beside anything.
WRITE_ACTIONS = ("write", "patch", "move", "mkdir")
# Launches Explorer, which is what `open_app` is classed as.
CONTROL_ACTIONS = ("open_folder",)
POLLING_ACTIONS = ("read", "find")
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS + CONTROL_ACTIONS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "find_files": "find", "read_file": "read", "write_file": "write",
    "patch_file": "patch", "move_files": "move", "make_folder": "mkdir",
    "find_and_open_folder": "open_folder", "list_symbols": "symbols",
    "repo_map": "repo_map", "read_artifact": "artifact",
}


def _call(action, text="x"):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "files", "action": action, "input": text}


def _spec():
    return agent.TOOL_REGISTRY.get("files")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    return agent._guard_identity(call)


class FilesRegistrationTests(unittest.TestCase):
    def test_files_is_one_declaration_with_ten_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the files cluster is not registered")
        enum = spec.input_schema["properties"]["action"]["enum"]
        self.assertEqual(sorted(enum), sorted(ALL_ACTIONS))

    def test_declared_class_is_the_worst_action_it_can_perform(self):
        spec = _spec()
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_effect_is_resolved_per_action(self):
        spec = _spec()
        for action in READ_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)), "read_only", action)
        for action in WRITE_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)), "write", action)
        self.assertEqual(
            effective_effect_class(spec, _call("open_folder")),
            "system_control")

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as a read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("teleport")), "system_control")

    def test_only_the_two_original_pollers_poll(self):
        spec = _spec()
        for action in POLLING_ACTIONS:
            self.assertTrue(effective_is_polling(spec, _call(action)), action)
        for action in ("write", "patch", "move", "mkdir", "open_folder",
                       "symbols", "repo_map", "artifact"):
            self.assertFalse(effective_is_polling(spec, _call(action)), action)

    def test_the_cluster_is_an_object_input_tool(self):
        # Without this the object envelope is flattened to a string by
        # `native_tools.actions_from_tool_calls` and the action is lost.
        self.assertIn("files", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("files", agent.VALID_TOOLS)

    def test_no_files_member_is_advertised_alongside_the_cluster(self):
        available = set(agent._available_tool_names())
        self.assertIn("files", available)
        for old in RETIRED:
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)


class FilesBatchTests(unittest.TestCase):
    """The reason the per-action map exists (spec §5.2 / §5.5)."""

    def mode(self, *calls):
        return batch_execution_mode(list(calls), agent.TOOL_REGISTRY)[0]

    def test_two_read_actions_in_one_cluster_batch_in_parallel(self):
        self.assertEqual(self.mode(_call("read"), _call("find")),
                         BATCH_PARALLEL)

    def test_a_write_action_in_the_same_cluster_forces_sequential(self):
        self.assertEqual(self.mode(_call("read"), _call("write")),
                         BATCH_SEQUENTIAL)

    def test_a_folder_open_never_batches_as_a_read(self):
        self.assertEqual(self.mode(_call("read"), _call("open_folder")),
                         BATCH_SEQUENTIAL)

    def test_each_write_action_refuses_parallel_batching(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.mode(_call("read"), _call(action)),
                                 BATCH_SEQUENTIAL)

    def test_two_retired_read_names_still_batch_in_parallel(self):
        # A macro recorded before the collapse must not lose its concurrency.
        self.assertEqual(self.mode({"tool": "read_file", "args": {"input": "a"}},
                                   {"tool": "find_files", "args": {"input": "b"}}),
                         BATCH_PARALLEL)

    def test_a_retired_write_name_never_batches_as_a_read(self):
        self.assertEqual(self.mode({"tool": "read_file", "args": {"input": "a"}},
                                   {"tool": "write_file",
                                    "args": {"input": "a|b"}}),
                         BATCH_SEQUENTIAL)

    def test_the_pre_existing_list_files_alias_reaches_the_read_action(self):
        # `list_files` was a name-to-name alias for `find_files`. Once
        # `find_files` collapses, a single hop to the old name would land on an
        # unregistered tool and the batch would fail closed.
        self.assertEqual(self.mode({"tool": "list_files", "args": {"input": "b"}},
                                   {"tool": "read_file", "args": {"input": "a"}}),
                         BATCH_PARALLEL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # `read_file` is definitionally a read, so a stray sibling "action"
        # cannot smuggle a write into a batch.
        self.assertEqual(
            self.mode({"tool": "read_file", "action": "write", "args": {}},
                      {"tool": "find_files", "args": {}}),
            BATCH_PARALLEL)


class FilesAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "files", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_the_legacy_list_files_alias_now_names_the_cluster(self):
        name, payload = tool_registry.resolve_alias_target("list_files", "p")
        self.assertEqual(name, "files")
        self.assertEqual(payload.get("action"), "find")

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "read_file",
                               side_effect=lambda text: seen.append(text) or "TEXT"):
            cluster = agent._execute_tool_impl(_call("read", "notes.txt"))
            legacy = agent._execute_tool_impl(
                {"tool": "read_file", "input": "notes.txt"})
        self.assertEqual(cluster, "TEXT")
        self.assertEqual(legacy, "TEXT")
        self.assertEqual(seen, ["notes.txt", "notes.txt"])

    def test_each_retired_name_reaches_its_own_handler(self):
        handlers = {
            "find_files": "find_files", "write_file": "_write_file_tool",
            "patch_file": "patch_file", "make_folder": "make_folder",
            "find_and_open_folder": "find_and_open_folder",
            "list_symbols": "list_symbols", "repo_map": "repo_map",
            "read_artifact": "read_artifact_tool",
        }
        for old, handler in handlers.items():
            with self.subTest(name=old):
                # `artifact` is the one member whose minimum is longer than one
                # character, so it needs a full-length id to reach its handler.
                text = "0" * 32 if old == "read_artifact" else "whatever"
                with mock.patch.object(
                        agent, handler,
                        side_effect=lambda arg, _n=old: f"ran:{_n}"):
                    result = agent._execute_tool_impl(
                        {"tool": old, "input": text})
                self.assertEqual(result, f"ran:{old}")

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # A stored prompt written against `read_file` must not gain a write.
        with mock.patch.object(agent, "read_file",
                               side_effect=lambda text: "TEXT"):
            with mock.patch.object(agent, "_write_file_tool",
                                   side_effect=AssertionError("must not run")):
                result = agent._execute_tool_impl(
                    {"tool": "read_file", "action": "write", "input": "x"})
        self.assertEqual(result, "TEXT")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "read_file",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("teleport", "x"))
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_an_empty_input_is_refused_without_running_the_handler(self):
        # Each member carried its own `min_length`; the cluster must keep it on
        # the resolved action instead of the whole tool.
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                result = agent._execute_tool_impl(_call(action, "   "))
                self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_a_truncated_artifact_id_is_refused_not_read(self):
        with mock.patch.object(agent, "read_artifact_tool",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("artifact", "abc"))
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_an_artifact_id_reaches_the_store_unchanged(self):
        artifact_id = "0" * 32
        with mock.patch.object(agent, "read_artifact_tool",
                               side_effect=lambda arg: f"body:{arg}"):
            self.assertEqual(agent._execute_tool_impl(_call("artifact", artifact_id)),
                             f"body:{artifact_id}")

    def test_the_patch_shape_still_names_the_three_parts(self):
        with mock.patch.object(agent, "patch_file", return_value="ERROR: patch_file "
                               "needs three parts separated by |||"):
            result = agent._execute_tool_impl(_call("patch", "path|||only"))
        self.assertIn("|||", result)


class FilesApprovalGateTests(unittest.TestCase):
    """spec §8 step 4: the cluster must not become a way around §7.3."""

    def test_a_model_written_confirm_token_is_still_rejected(self):
        result = agent._execute_tool_impl(_call("move", "downloads|x|temp|confirm"))
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertIn("not user approval", result)

    def test_the_dispatcher_reaches_the_wrapper_not_the_raw_executor(self):
        # `move_files` honours a `confirm` in its own input; only the wrapper
        # refuses it. A dispatcher that skipped the wrapper would let the model
        # approve its own irreversible move through the cluster.
        with mock.patch.object(agent, "move_files",
                               side_effect=AssertionError("raw executor ran")):
            result = agent._execute_tool_impl(_call("move", "a|x|b|confirm"))
        self.assertIn("not user approval", str(result))

    def test_execute_without_an_approval_moves_nothing(self):
        with mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False):
            with mock.patch.object(agent, "move_files",
                                   side_effect=AssertionError("moved")):
                result = agent._execute_tool_impl(_call("move", "a|x|b|execute"))
        self.assertIn("not approved", str(result))

    def test_an_approved_execute_reaches_the_raw_executor_once(self):
        with mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=True) as ask:
            with mock.patch.object(agent, "move_files",
                                   return_value="Moved 1 file(s)") as move:
                result = agent._execute_tool_impl(_call("move", "a|x|b|execute"))
        self.assertEqual(result, "Moved 1 file(s)")
        ask.assert_called_once()
        move.assert_called_once_with("a|x|b|confirm")

    def test_a_preview_still_points_at_execute_not_confirm(self):
        with mock.patch.object(
                agent, "move_files",
                return_value="To execute, call: files("
                             "action=\"move\", input='a|x|b|confirm')"):
            result = agent._execute_tool_impl(_call("move", "a|x|b"))
        self.assertIn("|execute", result)
        self.assertNotIn("|confirm", result)

    def test_the_production_preview_names_the_cluster(self):
        # The preview line is the only place a model learns how to execute a
        # move, so the name it copies has to be one it was ever advertised.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            with open(os.path.join(src, "note.txt"), "w") as handle:
                handle.write("x")
            result = agent._execute_tool_impl(
                _call("move", f"{src}|txt|{os.path.join(tmp, 'dst')}"))
        self.assertIn('files(', result)
        self.assertNotIn("move_files(", result)
        self.assertIn("|execute", result)


class FilesGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_write_action_repeated_three_times_blocks_the_fourth(self):
        # spec §5.5 case 1: the cluster must not inherit a blanket exemption.
        guard = self._guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("files", _call("write", "a|b")).value, "PASS")
            guard.record("files", _call("write", "a|b"), "File written")
        self.assertEqual(
            guard.check("files", _call("write", "a|b")).value, "BLOCK")

    def test_a_polling_action_keeps_its_five_call_allowance(self):
        guard = self._guard()
        for _ in range(5):
            self.assertEqual(
                guard.check("files", _call("read", "a.txt")).value, "PASS")
            guard.record("files", _call("read", "a.txt"), "TEXT")
        self.assertEqual(
            guard.check("files", _call("read", "a.txt")).value, "BLOCK")

    def test_a_read_streak_does_not_shelter_a_write_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("files", _call("read", "a.txt"), "TEXT")
        for _ in range(3):
            guard.record("files", _call("write", "a.txt|body"), "File written")
        self.assertEqual(
            guard.check("files", _call("write", "a.txt|body")).value, "BLOCK")

    def test_a_write_loop_does_not_shelter_a_move_loop(self):
        # The two share the cluster and the same input length; only the resolved
        # action can tell them apart.
        guard = self._guard()
        for _ in range(3):
            guard.record("files", _call("write", "same"), "File written")
        for _ in range(3):
            guard.record("files", _call("move", "same"), "PREVIEW")
        self.assertEqual(guard.check("files", _call("move", "same")).value, "BLOCK")

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        # spec §5.5 case 5: alias mixing must not open a second window entry.
        self.assertEqual(_identity("read_file", "notes.txt"),
                         _identity("files", "notes.txt", "read"))
        self.assertEqual(_identity("write_file", "notes.txt|body"),
                         _identity("files", "notes.txt|body", "write"))

    def test_the_two_retired_reads_do_not_share_one_guard_identity(self):
        # They were separate tools with separate windows at HEAD; the cluster
        # keeps them distinguishable by action even with the same input text.
        self.assertNotEqual(_identity("find_files", "x"),
                            _identity("read_file", "x"))


class FilesVerificationTests(unittest.TestCase):
    def evidence(self, action):
        from verification_adapter import _actions_for
        return _actions_for("files", {"action": action, "input": "x"})

    def test_the_write_action_evidences_a_saved_claim(self):
        self.assertEqual(self.evidence("write"), frozenset({"save", "create"}))

    def test_the_patch_action_evidences_an_edit(self):
        self.assertEqual(self.evidence("patch"), frozenset({"edit"}))

    def test_the_mkdir_action_evidences_a_create(self):
        self.assertEqual(self.evidence("mkdir"), frozenset({"create"}))

    def test_the_move_action_evidences_a_move(self):
        self.assertEqual(self.evidence("move"), frozenset({"move"}))

    def test_each_read_action_evidences_reading_only(self):
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"read"}))

    def test_an_unrecognised_action_evidences_nothing(self):
        self.assertEqual(self.evidence("teleport"), frozenset())

    def test_a_retired_name_classifies_through_its_cluster(self):
        # A retired name must be a read because its alias resolves to the
        # cluster spec, not because a legacy list still happens to name it.
        import verification_adapter
        unlisted = frozenset(
            name for name in verification_adapter.LEGACY_READ_ONLY_TOOLS
            if name not in ("read_file", "find_files", "list_symbols",
                            "repo_map", "read_artifact"))
        with mock.patch.object(verification_adapter,
                               "LEGACY_READ_ONLY_TOOLS", unlisted):
            self.assertTrue(verification_adapter.tool_is_read_only(
                "read_file", "x"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "write_file", "x|y"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "move_files", "a|b|c"))

    def test_a_retired_name_keeps_the_evidence_it_had(self):
        from verification_adapter import _actions_for
        self.assertEqual(
            _actions_for("patch_file", "a|||b|||c"), frozenset({"edit"}))
        self.assertEqual(
            _actions_for("write_file", "a|b"), frozenset({"save", "create"}))
        self.assertEqual(
            _actions_for("move_files", "a|b|c"), frozenset({"move"}))


class FilesTurnBehaviourTests(unittest.TestCase):
    """spec §6: the overloaded `action` key must not echo a payload as chat."""

    def test_a_files_action_that_names_no_tool_is_not_echoed_as_chat(self):
        action, error = agent.parse_action('{"action": "find", "input": "x"}')
        self.assertIsNone(action, f"echoed as {action!r}")
        self.assertIn("not a valid tool name", error)

    def test_the_sibling_form_survives_parsing(self):
        action, error = agent.parse_action(
            '{"tool": "files", "action": "read", "input": "notes.txt"}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "files")
        self.assertEqual(action["action"], "read")

    def test_a_retired_name_in_the_action_field_still_parses(self):
        # Positive control for the narrowing: prose that tells the model to call
        # `read_file` must keep working through the alias layer.
        action, error = agent.parse_action(
            '{"action": "read_file", "input": "notes.txt"}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "read_file")

    def test_a_stray_folder_key_is_not_an_option_the_cluster_honours(self):
        # `write_file` was the one tool the dispatcher passed a sibling `folder`
        # key to. A cluster carries only `action` and `input`, so the shorthand
        # is gone: a write lands where its filename says, which means a full
        # path. Pinned because the old name's contract was tested, not documented.
        with mock.patch.object(agent, "write_file", return_value="written") as write:
            agent._execute_tool_impl(
                {"tool": "files", "action": "write", "input": "a|b",
                 "folder": "reports"})
        write.assert_called_once_with("a", "b", None)

    def test_a_retired_files_name_is_still_blocked_in_a_group_chat(self):
        # The group prompt collapsed eight names into "files (any action)", but
        # the block is a name allowlist tested before alias resolution, so a
        # retired spelling cannot ride the cluster into a group turn.
        with mock.patch.object(agent, "GROUP_MODE", True):
            retired = agent._execute_tool_impl(
                {"tool": "read_file", "input": "notes.txt"})
            cluster = agent._execute_tool_impl(
                {"tool": "files", "action": "read", "input": "notes.txt"})
        self.assertIn("disabled in group chats", retired)
        self.assertIn("disabled in group chats", cluster)


class FilesAutonomousCatalogTests(unittest.TestCase):
    """The autonomous text catalog is the cluster's only chance to teach actions."""

    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("files")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)
        self.assertNotIn('args: {"input": string}', spec)

    def test_a_retired_name_is_granted_by_a_cluster_grant(self):
        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions={"files": "args: {...}"},
            max_steps=3,
        )
        self.assertTrue(loop._declares_tool("read_file"))
        self.assertTrue(loop._declares_tool("files"))

    def test_the_artifact_carve_out_names_the_action_it_grants(self):
        """The autonomous loop keeps `read_artifact` available even when the
        router did not grant the files domain, because stored summaries point at
        it. Once the name became an alias it left the catalog, and a line built
        from the catalog falls back to the literal words "read artifact" — which
        teaches nothing. The line has to carry the parent's prose and the action.
        """
        spec = agent._autonomous_tool_spec("read_artifact")
        self.assertIn("[artifact]", spec)
        self.assertIn("Work on files", spec)
        self.assertIn('args: {"input": string}', spec)

    def test_a_retired_write_grant_does_not_open_the_reads(self):
        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions={"write_file": "args: {...}"},
            max_steps=3,
        )
        self.assertFalse(loop._declares_tool("files"))
        self.assertTrue(loop._declares_tool("write_file"))


class FilesArtifactPagingTests(unittest.TestCase):
    """The loop has to recognise a paged reader now that it is an action.

    `_prepare_observation` refuses to wrap output that is already a page of
    stored text, because a page of a page cannot be read back. It keyed on the
    retired name, so the cluster spelling saved an artifact of an artifact and
    the model got a preview instead of the bytes it asked for.
    """

    LONG = "x" * (artifact_store.ARTIFACT_THRESHOLD_CHARS + 50)

    def _page(self, tool, action=None):
        call = None if action is None else {"tool": tool, "action": action}
        # Patched so the test does not drop an artifact into the live
        # AgentMemory store; the branch under test is the decision to page.
        with mock.patch.object(artifact_store, "save_artifact",
                               return_value="a" * 32) as save:
            stored = autonomous_loop.AutonomousLoop._prepare_observation(
                tool, self.LONG, call)
        return stored, save

    def test_an_artifact_action_is_not_wrapped_in_another_artifact(self):
        stored, save = self._page("files", "artifact")
        self.assertEqual(stored, self.LONG)
        save.assert_not_called()

    def test_a_read_action_still_pages(self):
        stored, save = self._page("files", "read")
        self.assertTrue(stored.startswith("[ARTIFACT SAVED:"), stored[:120])
        save.assert_called_once()

    def test_the_retired_spelling_keeps_its_old_behaviour(self):
        stored, save = self._page("read_artifact")
        self.assertEqual(stored, self.LONG)
        save.assert_not_called()


class FilesPatternContractTests(unittest.TestCase):
    """Two advertised field words, two matchers — the naming is what keeps them
    apart, so the legs below pin the word, the refusal and the docs together."""

    def test_find_globs_where_move_matches_substrings(self):
        # `find` runs patterns through `_name_matches` (agent.py:2148), which
        # treats a pattern holding * ? [ as a glob. `move` uses a plain
        # substring test. The collapse put both behind one 'pat1,pat2' spelling,
        # so ruling 2 renamed move's field to substrings and made a glob there
        # an outright refusal — this leg used to assert the silent "No files
        # matching" answer, which is the behaviour that replaced it.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            with open(os.path.join(src, "note.txt"), "w") as handle:
                handle.write("x")
            found = agent._execute_tool_impl(
                {"tool": "files", "action": "find", "input": f"{src}|*.txt"})
            preview = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|*.txt|{os.path.join(tmp, 'dst')}"})
            substring = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|txt|{os.path.join(tmp, 'dst')}"})
            # Checked inside the block: after it exits the whole tree is gone,
            # which would read as "the preview moved the file".
            self.assertTrue(os.path.exists(os.path.join(src, "note.txt")),
                            "a preview moved the file")
            self.assertFalse(os.path.exists(os.path.join(tmp, "dst")))
        self.assertIn("note.txt", found)
        self.assertTrue(preview.startswith("ERROR:"), preview)
        self.assertIn("PREVIEW", substring)

    def test_move_refuses_globs_and_names_the_substring_word(self):
        # Ruling 2: one spelling may not mean two matchers on a destructive
        # action. `_parse_patterns` splits on comma/pipe/semicolon only (verified,
        # not assumed), so 'notes[0-9].txt' reaches `move` intact and matches
        # nothing — the model then loosens to 'notes' and moves every note file.
        # The silent no-op is the trap, so `move` refuses * ? [ outright.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            os.makedirs(src)
            for name in ("note.txt", "notes_old.txt"):
                with open(os.path.join(src, name), "w") as handle:
                    handle.write("x")
            dst = os.path.join(tmp, "dst")
            starred = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|*.txt|{dst}"})
            bracketed = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|notes[0-9].txt|{dst}"})
            questioned = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|note?.txt|{dst}"})
            literal = agent._execute_tool_impl(
                {"tool": "files", "action": "move",
                 "input": f"{src}|notes_old|{dst}"})
            # Inside the block: after it, the tree is gone and a missing folder
            # would read as "the refusal created it".
            self.assertFalse(os.path.exists(dst), "a refusal created the folder")
            self.assertTrue(os.path.exists(os.path.join(src, "note.txt")))
            self.assertIn("PREVIEW", literal)
        for label, refusal in (("starred", starred), ("bracketed", bracketed),
                               ("questioned", questioned)):
            self.assertTrue(refusal.startswith("ERROR:"), f"{label}: {refusal}")
            self.assertIn("substr", refusal, label)
            # The glob-capable action is the way out, so say so.
            self.assertIn("find", refusal, label)
        # A refusal is not an empty preview, or the model retries with a
        # narrower glob instead of a substring.
        self.assertNotIn("No files matching", starred)

    def test_move_is_advertised_as_substrings_in_every_carrier(self):
        # The refusal only helps if the advertised spelling already says what the
        # field takes; all three carriers reach the model, so all must say substr.
        hint = agent.FILES_ACTIONS["move"][2]
        self.assertIn("substr", hint)
        self.assertNotIn("pat1", hint)
        description = agent.TOOL_REGISTRY.get("files").description
        self.assertIn("substr", description)
        self.assertNotIn("src|pats|dest", description)
        # The routed prompt prefers the registry (prompt_router.py:306-310), so on
        # today's path this entry is a fallback for callers that pass no registry.
        # It still must not carry the retired word: a stale copy is what the next
        # caller reads, and a probe showed the old spelling is not model-facing.
        import prompt_catalog
        catalog = prompt_catalog.DESCRIPTIONS["files"]
        self.assertIn("substr", catalog)
        self.assertNotIn("src|pats|dest", catalog)
        # `find` keeps a pattern-shaped word so the two actions read differently.
        self.assertIn("pattern", agent.FILES_ACTIONS["find"][2])

    def test_the_manual_and_the_slash_help_use_the_same_move_word(self):
        # Neither the skill manual nor /move is executed by a test, so a drifted
        # spelling is invisible until the model copies it. Read the text.
        repo = Path(__file__).resolve().parent.parent
        manual = (repo / "skills" / "core_tools" / "SKILL.md").read_text(
            encoding="utf-8")
        move_lines = [line for line in manual.splitlines()
                      if 'action="move"' in line]
        self.assertTrue(move_lines, "the manual no longer documents files move")
        for line in move_lines:
            self.assertIn("substr", line)
            self.assertNotIn("pat1", line)
        find_lines = [line for line in manual.splitlines()
                      if 'action="find"' in line]
        self.assertTrue(any("pat1,pat2" in line for line in find_lines),
                        "find lost the glob spelling it still honours")
        gui = (repo / "agent_gui_qt.py").read_text(encoding="utf-8", errors="replace")
        # Only lines that show the argument shape; `"/move",` in the command list
        # carries no field word and must not be dragged into the contract.
        help_lines = [line for line in gui.splitlines()
                      if "/move" in line and "Source|" in line]
        self.assertEqual(len(help_lines), 3, help_lines)
        for line in help_lines:
            self.assertIn("substr", line)
            self.assertNotIn("pat1", line)


if __name__ == "__main__":
    unittest.main()
