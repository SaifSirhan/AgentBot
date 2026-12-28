"""ToolSpec validation and registry dispatch tests.

Run: python -m unittest tests.test_tool_registry -v
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from tool_registry import (
    ALIASES,
    BATCH_PARALLEL,
    BATCH_SEQUENTIAL,
    BATCH_SIZE_ERROR,
    BATCH_UNKNOWN_ERROR,
    InputValidationError,
    ToolRegistry,
    ToolSpec,
    batch_execution_mode,
    effective_effect_class,
    effective_is_polling,
    resolve_alias,
    resolve_alias_target,
    validate_input,
)


def make_spec(name="demo", func=None, schema=None, effect="read_only", timeout=5):
    return ToolSpec(
        name=name,
        description=f"The {name} tool.",
        input_schema=schema or {"type": "string"},
        effect_class=effect,
        timeout=timeout,
        func=func or (lambda value: f"ok:{value}"),
    )


class ValidateInputTests(unittest.TestCase):
    def test_accepts_a_string_and_rejects_a_list(self):
        schema = {"type": "string"}
        validate_input(schema, "print(1)")
        with self.assertRaises(InputValidationError) as caught:
            validate_input(schema, ["print(1)"])
        self.assertIn("string", str(caught.exception))
        self.assertIn("array", str(caught.exception))

    def test_string_length_and_pattern_constraints(self):
        schema = {
            "type": "string",
            "minLength": 3,
            "maxLength": 5,
            "pattern": r"^a",
        }
        validate_input(schema, "abc")
        for value in ("a", "zzz", "abcdef"):
            with self.subTest(value=value):
                with self.assertRaises(InputValidationError):
                    validate_input(schema, value)

    def test_object_required_properties_and_nested_types(self):
        schema = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "count": {"type": "integer"},
            },
            "required": ["path"],
        }
        validate_input(schema, {"path": "a.txt"})
        validate_input(schema, {"path": "a.txt", "count": 2})
        for value in ({"count": 2}, {"path": "a.txt", "count": "2"}):
            with self.subTest(value=value):
                with self.assertRaises(InputValidationError):
                    validate_input(schema, value)

    def test_boolean_is_not_accepted_as_an_integer(self):
        with self.assertRaises(InputValidationError):
            validate_input({"type": "integer"}, True)


class ToolSpecTests(unittest.TestCase):
    def test_rejects_unknown_effect_class(self):
        with self.assertRaises(ValueError):
            make_spec(effect="destructive")

    def test_rejects_non_positive_timeout(self):
        with self.assertRaises(ValueError):
            make_spec(timeout=0)

    def test_validate_delegates_to_the_input_schema(self):
        spec = make_spec(schema={"type": "string", "minLength": 2})
        spec.validate("ok")
        with self.assertRaises(InputValidationError):
            spec.validate("x")

    def test_polling_defaults_to_false(self):
        self.assertFalse(make_spec().is_polling)


class ToolRegistryTests(unittest.TestCase):
    def test_catalog_text_is_sorted_and_shows_metadata(self):
        registry = ToolRegistry()
        registry.register(make_spec(name="zeta", effect="write", timeout=9))
        registry.register(make_spec(name="alpha", timeout=3))

        text = registry.catalog_text()

        self.assertLess(text.index("alpha"), text.index("zeta"))
        self.assertIn("alpha", text)
        self.assertIn("zeta", text)
        self.assertIn("write", text)
        self.assertIn("9s", text)
        self.assertIn('{"type":"string"}', text)

    def test_duplicate_names_are_rejected(self):
        registry = ToolRegistry()
        registry.register(make_spec(name="demo"))
        with self.assertRaises(ValueError):
            registry.register(make_spec(name="demo"))

    def test_unknown_tool_is_absent(self):
        registry = ToolRegistry()
        self.assertIsNone(registry.get("missing"))
        self.assertNotIn("missing", registry)
        self.assertEqual(registry.names, ())


DOMAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["read", "find", "write"]},
        "input": {"type": "string"},
    },
    "required": ["action", "input"],
    "additionalProperties": False,
}


def domain_spec(name="files", **overrides):
    kwargs = dict(
        name=name,
        description=f"The {name} domain tool.",
        input_schema=DOMAIN_SCHEMA,
        effect_class="write",
        timeout=5,
        func=lambda value: "ok",
        action_effects={"read": "read_only", "find": "read_only",
                        "write": "write"},
        polling_actions=frozenset({"read", "find"}),
    )
    kwargs.update(overrides)
    return ToolSpec(**kwargs)


class ActionEffectMapTests(unittest.TestCase):
    def test_an_action_map_key_must_be_a_declared_action(self):
        with self.assertRaises(ValueError):
            domain_spec(action_effects={"read": "read_only",
                                        "teleport": "read_only"})

    def test_an_action_map_value_must_be_a_known_effect_class(self):
        with self.assertRaises(ValueError):
            domain_spec(action_effects={"read": "destructive"})

    def test_declared_effect_class_must_be_the_worst_action_effect(self):
        with self.assertRaises(ValueError):
            domain_spec(effect_class="read_only")
        with self.assertRaises(ValueError):
            domain_spec(effect_class="system_control")

    def test_a_polling_action_must_be_a_declared_action(self):
        with self.assertRaises(ValueError):
            domain_spec(polling_actions=frozenset({"teleport"}))

    def test_polling_actions_require_an_effect_map(self):
        with self.assertRaises(ValueError):
            domain_spec(action_effects={})
        domain_spec(action_effects={}, polling_actions=frozenset())

    def test_effective_effect_class_resolves_the_action(self):
        spec = domain_spec()
        self.assertEqual(
            effective_effect_class(spec, {"action": "read", "input": "a"}),
            "read_only")
        self.assertEqual(
            effective_effect_class(spec, {"action": "write", "input": "a"}),
            "write")

    def test_effective_effect_class_falls_back_to_the_worst(self):
        spec = domain_spec()
        for payload in ({"action": "teleport"}, {"input": "a"}, "a", None):
            with self.subTest(payload=payload):
                self.assertEqual(
                    effective_effect_class(spec, payload), "write")

    def test_effective_effect_class_ignores_the_action_without_a_map(self):
        spec = make_spec(effect="read_only")
        self.assertEqual(
            effective_effect_class(spec, {"action": "whatever"}), "read_only")

    def test_polling_is_resolved_per_action(self):
        spec = domain_spec()
        self.assertTrue(effective_is_polling(spec, {"action": "read"}))
        self.assertFalse(effective_is_polling(spec, {"action": "write"}))
        self.assertFalse(effective_is_polling(spec, {}))

    def test_a_tool_level_polling_flag_survives_without_an_action_map(self):
        watcher = ToolSpec(
            name="watcher", description="Watch.",
            input_schema={"type": "string"}, effect_class="read_only",
            timeout=5, func=lambda value: "ok", is_polling=True)
        self.assertTrue(effective_is_polling(watcher, "tick"))
        self.assertTrue(effective_is_polling(watcher, {"input": "tick"}))
        self.assertFalse(
            effective_is_polling(make_spec(effect="read_only"), "tick"))

    def test_catalog_description_is_byte_identical_without_an_action_map(self):
        spec = make_spec(name="plain", effect="write", timeout=9)
        self.assertTrue(
            spec.catalog_description().startswith("[write, 9s] "))

    def test_catalog_description_shows_the_worst_class_and_action_count(self):
        text = domain_spec().catalog_description()
        self.assertTrue(text.startswith("[write, 3 actions, 5s] "))
        self.assertNotIn("read_only", text.split(" input: ")[0])


class BatchModeActionAwareTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.registry.register(domain_spec())
        # `weather` was the second name here until the `info` collapse gave it an
        # ALIASES row: the batch resolver follows the table, so a local registry
        # that declares `weather` now sees an unregistered `info` instead. The
        # stand-in is a real flat name with no alias, which is what these legs
        # actually need.
        self.registry.register(make_spec(name="capability_health"))

    def test_bare_names_keep_working(self):
        mode, rejection = batch_execution_mode(
            ["capability_health", "files"], self.registry)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_read_action_in_a_mixed_cluster_batches_in_parallel(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "files", "action": "read", "input": "a.txt"},
             {"tool": "capability_health", "input": "Tokyo"}], self.registry)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_a_write_action_in_the_same_cluster_forces_sequential(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "files", "action": "write", "input": "a.txt"},
             {"tool": "capability_health", "input": "Tokyo"}], self.registry)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_an_autonomous_loop_args_dict_is_understood(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "files", "args": {"action": "read", "input": "a"}}],
            self.registry)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_a_dict_without_a_tool_key_fails_closed(self):
        mode, rejection = batch_execution_mode(
            [{"action": "read"}], self.registry)
        self.assertIsNone(mode)
        self.assertEqual(rejection, BATCH_UNKNOWN_ERROR)

    def test_more_than_three_action_dicts_is_rejected(self):
        item = {"tool": "capability_health", "input": "x"}
        mode, rejection = batch_execution_mode([item] * 4, self.registry)
        self.assertIsNone(mode)
        self.assertEqual(rejection, BATCH_SIZE_ERROR)


class ResolveAliasTargetTests(unittest.TestCase):
    def test_a_retired_name_keeps_a_structured_object_under_input(self):
        # It used to prove the name-to-name case: `remember_fact` was the last
        # alias that handed its payload back unmodified, and the untouched path a
        # plain name still needs is `test_an_unknown_name_passes_through`. The
        # memory collapse retired that shape, so the row carries the live
        # contract: the provenance object stays nested under `input` instead of
        # spreading across the envelope the cluster schema checks.
        self.assertEqual(
            resolve_alias_target("remember_fact",
                                 {"fact": "x", "source": "web"}),
            ("memory", {"action": "remember",
                        "input": {"fact": "x", "source": "web"}}))

    def test_an_unknown_name_passes_through(self):
        # The example was `weather` until the `info` collapse put that name in the
        # table, which makes it the opposite of unknown. A name the table has never
        # heard of must come back untouched, and the guard is what stops this leg
        # passing against a name that later acquires a row.
        self.assertNotIn("not_a_tool_at_all", ALIASES)
        self.assertEqual(
            resolve_alias_target("not_a_tool_at_all", "x"),
            ("not_a_tool_at_all", "x"))

    def test_a_collapsed_alias_injects_the_action(self):
        self.assertEqual(
            resolve_alias_target("read_file", "a.txt"),
            ("files", {"action": "read", "input": "a.txt"}))

    def test_resolve_alias_still_returns_a_name_for_a_collapsed_alias(self):
        self.assertEqual(resolve_alias("read_file"), "files")


class AgentRegistryIntegrationTests(unittest.TestCase):
    # The registry holds what a model can be shown. The retired spellings the
    # namespace collapses left behind are dispatchable aliases, not
    # declarations, so they are absent here and represented by the one cluster
    # that answers them.
    CORE_TOOLS = {
        "execute_python",
        "system",
        "web",
        "files",
        # `click_coordinates`, `type_text`, `uia_click` and `uia_type` were listed
        # here until the `input_control` cluster folded all four into dispatchable
        # aliases, so the one cluster row replaces them.
        "input_control",
        "screen",
        # `weather` and `news` were declared here by name and `air_quality`,
        # `hardware_scan` and `recommend_models` were dispatcher branches with no
        # spec at all; the `info` row is the first registration for those three,
        # and all five retired spellings stay dispatchable aliases.
        "info",
        "memory",
        "telegram",
        "gmail",
        # Phase 6b's `calendar` row is the first registration for anything: none of
        # `calendar_list`-style names ever existed as a spec or an alias, so the row
        # is pure addition to the advertised line and to this inventory.
        "calendar",
        "screen_copilot",
        "sprite_control",
        "media",
        "documents",
        "desktop",
        # `generate_image`, `describe_image`, `reply_with_gif` and `send_gif` were
        # never declared at all; the `images` cluster row is their first
        # registration, and the four retired spellings stay dispatchable aliases.
        "images",
        # `scan_file`, `scan_process`, `quarantine_file` and `list_quarantine` were
        # dispatcher branches with no spec at all; the `security_lab` row is their
        # first registration and the four names stay dispatchable aliases.
        "security_lab",
        # `skill_manage`, `clipboard_read`, `clipboard_write`, `watch_folder`,
        # `stop_watching`, `watch_system_condition`, `post_to_social`,
        # `send_maps_url`, `send_maps_list` and `whitelist` were dispatcher branches
        # with no spec at all; the `skills` row is the first registration for all
        # ten, and the names stay dispatchable aliases. `load_skill` is the eleventh
        # candidate and is not here: it keeps its own dispatcher branch because the
        # router looks the name up in the catalog on every routed turn.
        "skills",
        "kali_task",
        "kali_scope",
        "tasks",
        "delegate_task",
        # The one delegation knob the agent may move by itself; approval behaviour,
        # permissions and provider keys stay outside this tool's allowlist.
        "qoder_settings",
        "capability_health",
        # Phase 13: the first row a file declares instead of `_build_tool_registry`.
        # `tools/presence.py` carries its own spec and dispatcher, so this inventory is
        # the only place in the suite that says the row exists at all.
        "presence",
        # Phase 15: the same shape for the standing-goal surface (`tools/goals.py`).
        "goals",
    }

    def setUp(self):
        import agent

        self.agent = agent
        agent._clear_turn_route()
        agent._clear_copilot_runtime()
        agent.reset_python_failures()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_core_tools_are_registered(self):
        self.assertEqual(set(self.agent.TOOL_REGISTRY.names), self.CORE_TOOLS)

    def test_task_tools_have_native_string_schemas_and_mutation_effects(self):
        # The five task specs are one cluster now. The envelope the model must
        # fill is what the schema enforces; the 200-character title ceiling
        # lives in task_ledger.MAX_TITLE_LENGTH, where the handler checks it.
        registry = self.agent.TOOL_REGISTRY
        spec = registry.get("tasks")
        self.assertIsNotNone(spec)
        schema = spec.input_schema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]["action"]["enum"]),
                         set(self.agent.TASKS_ACTIONS))
        self.assertEqual(schema["properties"]["input"]["type"], "string")
        self.assertEqual(spec.effect_class, "write")
        # Per-action effects are what keep a listing parallel-batchable inside a
        # write-class cluster.
        for action in ("list", "reminders"):
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}),
                    "read_only")
        for action in ("add", "complete", "focus", "activate", "remind",
                       "remind_at", "schedule", "todo"):
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), "write")
        for bad in ("Ship chat integration",
                    {"action": "delete_all", "input": "x"},
                    {"action": "add", "input": "x", "title": "y"},
                    {"action": "add", "input": None}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputValidationError):
                    spec.validate(bad)
        spec.validate({"action": "add", "input": "Ship chat integration"})
        spec.validate({"action": "list"})

    def test_task_tool_descriptions_are_in_the_prompt_catalog(self):
        # The five names left the prompt with the collapse; a model is shown the
        # cluster only.
        self.assertIn("tasks", self.agent.TOOL_DESCRIPTIONS)
        for retired in ("add_task", "complete_task", "focus_task",
                        "activate_task", "list_tasks"):
            with self.subTest(tool=retired):
                self.assertNotIn(retired, self.agent.TOOL_DESCRIPTIONS)

    def test_lifecycle_tools_have_router_metadata(self):
        import prompt_catalog

        tools = {
            tool.name: tool
            for tool in prompt_catalog.build_tools(
                frozenset(self.agent.VALID_TOOLS))
        }
        self.assertIn("tasks", tools)
        # A retired spelling stays routable so an old prompt or macro still
        # reaches a working handler, but with its description gone from the
        # catalog it advertises nothing: the cluster is the only teacher.
        for retired in ("focus_task", "activate_task"):
            with self.subTest(tool=retired):
                self.assertEqual(
                    tools[retired].description, retired.replace("_", " "))
        self.assertIn("exact title", tools["tasks"].description)
        self.assertIn("focus", tools["tasks"].keywords)
        self.assertIn("activate", tools["tasks"].keywords)

    def test_task_mutations_force_sequential_batches_but_listing_is_parallel(self):
        from tool_registry import (
            BATCH_PARALLEL,
            BATCH_SEQUENTIAL,
            batch_execution_mode,
        )

        registry = self.agent.TOOL_REGISTRY
        for name in ("add_task", "complete_task", "focus_task",
                     "activate_task"):
            with self.subTest(tool=name):
                mode, rejection = batch_execution_mode(
                    ["read_file", name], registry)
                self.assertIsNone(rejection)
                self.assertEqual(mode, BATCH_SEQUENTIAL)
        mode, rejection = batch_execution_mode(
            ["read_file", "list_tasks"], registry)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_the_volume_action_validates_the_envelope_not_a_range(self):
        # Widening and narrowing at once, both deliberate. The retired
        # `set_volume` spec accepted only an integer from 0 through 100, so
        # "mute" could not be sent even though the handler implements it. The
        # cluster declares a string argument and leaves the range check in the
        # handler, where it has always been.
        spec = self.agent.TOOL_REGISTRY.get("system")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.effect_class, "system_control")
        spec.validate({"action": "volume", "input": "mute"})
        spec.validate({"action": "volume", "input": "45"})
        for value in ({"action": "volume", "input": 42}, {"action": "loud"}, {}):
            with self.subTest(value=value):
                with self.assertRaises(InputValidationError):
                    spec.validate(value)

    def test_a_bad_volume_envelope_is_rejected_before_dispatch(self):
        with mock.patch.object(self.agent, "set_volume") as volume:
            result = self.agent.execute_tool(
                {"tool": "set_volume", "input": 42})

        volume.assert_not_called()
        self.assertTrue(result.startswith(
            "ERROR: Invalid input for system. Expected "))
        self.assertIn('"type": "string"', result)

    def test_a_retired_volume_call_reaches_the_handler_as_text(self):
        with mock.patch.object(
                self.agent, "set_volume", return_value="Volume set to 42%."
        ) as volume:
            result = self.agent.execute_tool(
                {"tool": "set_volume", "input": "42"})

        volume.assert_called_once_with("42")
        self.assertEqual(result, "Volume set to 42%.")

    def test_remember_schema_accepts_source_and_rejects_unknown_values(self):
        # A cluster gives one `input` field to five actions, so the provenance
        # contract the retired `remember` spec advertised is checked inside the
        # envelope rather than as the whole payload.
        spec = self.agent.TOOL_REGISTRY.get("memory")
        self.assertIsNotNone(spec)
        spec.validate({"action": "remember", "input": "I like green tea."})
        spec.validate({"action": "remember",
                       "input": {"fact": "The sky is green.", "source": "web"}})
        for value in (
                {"action": "remember",
                 "input": {"fact": "x", "source": "twitter"}},
                {"action": "remember", "input": {"source": "web"}},
                {"action": "remember",
                 "input": {"fact": "x", "source": "web", "extra": 1}}):
            with self.subTest(value=value):
                with self.assertRaises(InputValidationError):
                    spec.validate(value)

    def test_read_artifact_reads_saved_text(self):
        import os
        import tempfile

        from artifact_store import read_artifact, save_artifact

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                artifact_id = save_artifact("full page text", "search_web")
                result = self.agent.execute_tool(
                    {"tool": "read_artifact", "input": artifact_id})
                self.assertEqual(
                    read_artifact(artifact_id), "full page text")

        self.assertEqual(result, "full page text")

    def test_read_artifact_missing_id_returns_an_error(self):
        result = self.agent.execute_tool(
            {"tool": "read_artifact", "input": "0" * 32})

        self.assertTrue(result.startswith("ERROR:"), result)

    def test_uia_tools_have_expected_effects_and_polling(self):
        registry = self.agent.TOOL_REGISTRY
        # `uia_dump_tree` is now the screen cluster's read-only, polling action.
        screen = registry.get("screen")
        self.assertEqual(
            effective_effect_class(screen, {"action": "dump_tree"}), "read_only")
        self.assertTrue(effective_is_polling(screen, {"action": "dump_tree"}))
        for name in ("uia_click", "uia_type"):
            with self.subTest(name=name):
                # Both are `input_control` actions now, so their class resolves per
                # action exactly as the `screen` rows above do. The claims are the
                # ones the retired specs made: a write, never a poll.
                cluster = registry.get("input_control")
                payload = {"action": name}
                self.assertEqual(effective_effect_class(cluster, payload), "write")
                self.assertFalse(effective_is_polling(cluster, payload))

    def test_polling_tools_are_flagged_in_the_registry(self):
        registry = self.agent.TOOL_REGISTRY
        # The two polling file names are actions of the `files` cluster now, so
        # the grace period has to be resolved per action.
        files = registry.get("files")
        for action in ("read", "find"):
            with self.subTest(action=action):
                self.assertTrue(effective_is_polling(files, {"action": action}))
        self.assertFalse(effective_is_polling(files, {"action": "write"}))
        self.assertTrue(effective_is_polling(
            registry.get("screen"), {"action": "screenshot"}))
        self.assertFalse(registry.get("execute_python").is_polling)

    def test_registry_catalog_mentions_every_core_tool(self):
        text = self.agent.TOOL_REGISTRY.catalog_text()
        for name in self.CORE_TOOLS:
            self.assertIn(name, text)

    def test_execute_python_rejects_a_list_before_running(self):
        with mock.patch.object(self.agent, "_execute_python_once") as run:
            result = self.agent.execute_tool(
                {"tool": "execute_python", "input": ["print(1)"]})

        run.assert_not_called()
        self.assertTrue(result.startswith(
            "ERROR: Invalid input for execute_python. Expected "))
        self.assertIn('"type": "string"', result)

    def test_valid_execute_python_input_reaches_the_function(self):
        with mock.patch.object(
                self.agent, "_execute_python_once", return_value="ran"):
            result = self.agent.execute_tool(
                {"tool": "execute_python", "input": "print(1)"})

        self.assertEqual(result, "ran")

    def test_unregistered_tool_falls_back_to_the_legacy_chain(self):
        result = self.agent.execute_tool({"tool": "chat", "input": "hello"})
        self.assertEqual(result, "AI: hello")

    def test_a_stray_folder_key_no_longer_reaches_the_writer(self):
        # `write_file`'s schema only ever advertised a string input, so a sibling
        # `folder` was a side channel the model could invent. Under the cluster
        # the payload carries 'filename|content' and nothing else, and the write
        # lands in the default root instead of a folder that was never declared.
        with mock.patch.object(
                self.agent, "write_file", return_value="written") as write:
            result = self.agent.execute_tool({
                "tool": "write_file",
                "input": "note.txt|hello",
                "folder": "reports",
            })

        self.assertEqual(result, "written")
        write.assert_called_once_with("note.txt", "hello", None)

    def test_current_time_accepts_empty_input(self):
        with mock.patch.object(
                self.agent, "current_time", return_value="now"):
            result = self.agent.execute_tool(
                {"tool": "current_time", "input": ""})

        self.assertEqual(result, "now")

    def test_screen_copilot_is_sequential_system_control_with_a_strict_schema(self):
        spec = self.agent.TOOL_REGISTRY.get("screen_copilot")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(spec.input_schema["required"], ["target", "goal"])
        self.assertIs(spec.input_schema["additionalProperties"], False)
        spec.validate({"target": "Notepad", "goal": "Open the file menu"})
        for value in (
                {},
                {"target": "Notepad"},
                {"goal": "Open the file menu"},
                {"target": "", "goal": "Open the file menu"},
                {"target": "Notepad", "goal": ""},
                {"target": "Notepad", "goal": "Open", "actions": ["click"]},
                {"target": "Notepad", "goal": 1},
                "Notepad|Open the file menu"):
            with self.subTest(value=value):
                with self.assertRaises(InputValidationError):
                    spec.validate(value)

    def test_screen_copilot_batches_only_sequentially(self):
        from tool_registry import BATCH_SEQUENTIAL, batch_execution_mode

        mode, rejection = batch_execution_mode(
            ["read_file", "screen_copilot"], self.agent.TOOL_REGISTRY)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_screen_copilot_fails_closed_without_an_interactive_bridge(self):
        with mock.patch.object(
                self.agent.copilot_tool, "run_copilot_capability") as run:
            result = self.agent.execute_tool({
                "tool": "screen_copilot",
                "input": {"target": "Notepad", "goal": "Open the file menu"},
            })

        run.assert_not_called()
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("requires interactive approval", result)

    def test_screen_copilot_uses_the_turn_bridge_and_safe_progress_callback(self):
        approval_handler = mock.Mock()
        progress = mock.Mock()
        self.agent._set_copilot_runtime(
            approval_handler=approval_handler,
            progress_handler=progress,
        )
        with mock.patch.object(
                self.agent.copilot_tool, "run_copilot_capability",
                return_value="Screen Copilot status: completed") as run:
            result = self.agent.execute_tool({
                "tool": "screen_copilot",
                "input": {"target": "Notepad", "goal": "Open the file menu"},
            })

        self.assertEqual(result, "Screen Copilot status: completed")
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["approval_handler"], approval_handler)
        self.assertIs(kwargs["progress_handler"], progress)
        self.assertEqual(run.call_args.args[0], {
            "target": "Notepad", "goal": "Open the file menu"})

    def test_public_turn_streams_copilot_progress_through_on_step(self):
        from screen_copilot import (
            CopilotResult,
            ProcessIdentity,
            TargetWindow,
            WindowBounds,
        )

        target = TargetWindow(
            hwnd=101,
            title="Notepad",
            process=ProcessIdentity(
                pid=202, executable=r"C:\Apps\notepad.exe", started_at=3,
                elevated=False),
            visible=True,
            bounds=WindowBounds(10, 20, 310, 220),
        )
        approval_handler = mock.Mock()
        progress = []
        service_calls = []

        def run_task(**kwargs):
            service_calls.append(kwargs)
            kwargs["progress_handler"]({
                "event": "planning", "step": 1, "action": "",
                "status": "started",
            })
            return CopilotResult(
                status="completed", summary="Approved plan finished.",
                task_id="task-1", steps=1, changed=True, last_action="click")

        def run_turn(*_args, **_kwargs):
            return [self.agent.execute_tool({
                "tool": "screen_copilot",
                "input": {"target": "Notepad", "goal": "Open the file menu"},
            })]

        with mock.patch.object(
                self.agent.screen_copilot, "list_copilot_targets",
                return_value=[target]), \
                mock.patch.object(
                    self.agent.screen_copilot, "run_copilot_task",
                    side_effect=run_task), \
                mock.patch.object(
                    self.agent, "_run_agent_turn_impl", side_effect=run_turn):
            step_log = self.agent.run_agent_turn(
                "hello", [], on_step=progress.append,
                copilot_approval_handler=approval_handler)

        self.assertEqual(progress, ["Copilot: Planning step 1…"])
        self.assertIs(service_calls[0]["approval_handler"], approval_handler)
        self.assertIn("Screen Copilot status: completed", "\n".join(step_log))

    def test_screen_copilot_rejects_bad_input_before_running_the_adapter(self):
        self.agent._set_copilot_runtime(
            approval_handler=mock.Mock(), progress_handler=mock.Mock())
        with mock.patch.object(
                self.agent.copilot_tool, "run_copilot_capability") as run:
            result = self.agent.execute_tool({
                "tool": "screen_copilot",
                "input": {"target": "Notepad", "goal": "x", "hwnd": 123},
            })

        run.assert_not_called()
        self.assertTrue(result.startswith(
            "ERROR: Invalid input for screen_copilot."), result)

    def test_screen_copilot_availability_requires_a_bridge(self):
        self.agent._clear_copilot_runtime()
        self.assertNotIn("screen_copilot", self.agent._available_tool_names())
        self.agent._set_copilot_runtime(approval_handler=mock.Mock())
        self.assertIn("screen_copilot", self.agent._available_tool_names())
        self.agent._clear_copilot_runtime()
        self.assertNotIn("screen_copilot", self.agent._available_tool_names())

    def test_pre_cancelled_turn_does_not_leave_an_approval_bridge(self):
        stop_event = mock.Mock()
        stop_event.is_set.return_value = True

        self.agent.run_agent_turn(
            "hello", [], stop_event=stop_event,
            copilot_approval_handler=mock.Mock())

        self.assertNotIn("screen_copilot", self.agent._available_tool_names())

    def test_screen_copilot_cannot_be_granted_without_a_bridge(self):
        granted, message = self.agent._grant_requested_tool("screen_copilot")
        self.assertFalse(granted)
        self.assertIn("requires interactive approval", message)

    def test_screen_copilot_router_visibility_tracks_the_bridge(self):
        self.agent._clear_copilot_runtime()
        prompt, selected = self.agent._route_prompt(
            "use screen_copilot to control the open Notepad window")
        self.assertNotIn("- screen_copilot:", prompt)
        self.assertNotIn(
            "screen_copilot", {tool.name for tool in selected})
        self.agent._set_copilot_runtime(approval_handler=mock.Mock())
        prompt, selected = self.agent._route_prompt(
            "use screen_copilot to control the open Notepad window")
        self.assertIn("- screen_copilot:", prompt)
        self.assertIn("screen_copilot", {tool.name for tool in selected})

    def test_screen_copilot_is_not_in_the_unconditional_fallback_catalog(self):
        self.assertNotIn("screen_copilot", self.agent.TOOL_DESCRIPTIONS)


class PromptCatalogIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import agent
        import prompt_catalog
        import prompt_router

        cls.agent = agent
        cls.prompt_router = prompt_router
        cls.tools = prompt_catalog.build_tools(frozenset(agent.VALID_TOOLS))

    def route(self, request):
        return self.prompt_router.build_dynamic_prompt(
            request,
            self.tools,
            count_tokens=lambda text: len(text) // 4,
            max_tokens=20000,
            tool_registry=self.agent.TOOL_REGISTRY,
        )

    def line_for(self, prompt, name):
        return next(
            line for line in prompt.splitlines()
            if line.startswith(f"- {name}:"))

    def schema_for(self, prompt, name):
        line = self.line_for(prompt, name)
        return json.loads(line.split(" input: ", 1)[1])

    def test_execute_python_prompt_line_includes_the_registry_schema(self):
        result = self.route("use execute_python to run this")
        schema = self.schema_for(result.system_prompt, "execute_python")
        self.assertEqual(schema["minLength"], 1)
        self.assertEqual(schema["type"], "string")

    def test_task_tools_route_with_descriptions_and_registry_schemas(self):
        result = self.route(
            "add, list, and complete tasks in my task ledger")

        line = self.line_for(result.system_prompt, "tasks")
        # Only the cluster is declared. Each retired name still gets a line, but
        # a fallback one: no schema, no action guidance, nothing to route with.
        for retired in ("add_task", "complete_task", "list_tasks"):
            with self.subTest(tool=retired):
                old = self.line_for(result.system_prompt, retired)
                self.assertNotIn("input:", old)
                self.assertNotIn("exact title", old)
        # One line carries every action word, so a model routing to the cluster
        # still learns what each action takes.
        for action in ("add", "list", "complete", "focus", "activate",
                       "remind", "remind_at", "schedule", "todo", "reminders"):
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', line)
        self.assertIn("200", line)
        self.assertIn("exact title", line)
        schema = self.schema_for(result.system_prompt, "tasks")
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(self.agent.TASKS_ACTIONS))

    def test_unregistered_tools_keep_their_old_description(self):
        # `make_folder` was this case until the `files` cluster retired it, so
        # the fixture now uses a name the registry has never declared.
        result = self.route("use load_skill to read a manual")
        line = self.line_for(result.system_prompt, "load_skill")
        self.assertNotIn("input:", line)
        self.assertIn("full manual", line)

    def test_normal_route_stays_within_the_6100_token_budget(self):
        self.agent._clear_turn_route()
        self.agent._clear_copilot_runtime()
        self.addCleanup(self.agent._clear_turn_route)
        self.addCleanup(self.agent._clear_copilot_runtime)

        prompt, _selected = self.agent._route_prompt("hello")

        # 6,100, not 4,100: Phase 1 raised the ceiling by 2,000 to give the
        # cluster collapses room (spec §14 item 12). Revisit in Phase 2.
        self.assertLessEqual(
            len(prompt) / 4, 6100,
            f"routed prompt is {len(prompt)} chars (~{len(prompt) / 4:.0f} tokens)")

    def test_agent_route_prompt_uses_the_registry_and_stays_in_budget(self):
        prompt, _selected = self.agent._route_prompt(
            "use execute_python to write a python script")
        self.assertIn("- execute_python:", prompt)
        self.assertEqual(self.schema_for(prompt, "execute_python")["type"],
                         "string")
        self.assertLessEqual(
            len(prompt) // 4, self.agent.MAX_PROMPT_TOKENS)

    def test_delegate_task_routes_with_compact_object_schema(self):
        result = self.route("delegate the active task to Qoder")
        self.assertIn("- delegate_task:", result.system_prompt)
        schema = self.schema_for(result.system_prompt, "delegate_task")
        self.assertEqual(schema["type"], "object")
        self.assertEqual(set(schema["properties"]),
                         {"task_title", "goal", "verify_cmd"})

    def test_delegate_task_prompt_catalog_metadata_is_pinned(self):
        import prompt_catalog

        self.assertIn("delegate_task", prompt_catalog.OS_TOOLS)
        self.assertEqual(
            prompt_catalog.DESCRIPTIONS["delegate_task"],
            "Delegate the active persistent task to Qoder with one approval "
            "and bounded monitoring; does not complete the task.")
        self.assertEqual(
            prompt_catalog.EXTRA_KEYWORDS["delegate_task"],
            ("task", "tasks", "delegate", "qoder", "active", "monitor",
             "coding", "build", "workspace"))

    def test_delegation_descriptions_never_advertise_the_ide_route(self):
        # This branch deleted the Qoder IDE keystroke route; a delegation
        # tool's always-loaded DESCRIPTIONS entry that still says "IDE" is
        # stale copy contradicting the on-demand ToolSpec. This is the
        # guard that would have caught that bug; without it the same stale
        # wording returns silently next time the route is reworded.
        import re
        import prompt_catalog

        names = [name for name in prompt_catalog.DESCRIPTIONS
                 if "delegat" in name.lower()]
        self.assertTrue(names)  # never vacuous
        for name in names:
            self.assertIsNone(
                re.search(r"\bIDE\b", prompt_catalog.DESCRIPTIONS[name],
                          re.IGNORECASE),
                f"{name} DESCRIPTIONS entry still advertises the deleted IDE "
                "route")

    def test_rag_citation_directive_remains_in_static_prompt(self):
        # _route_prompt returns only the router catalog and its rule sections;
        # agent.CORE_RULES holds this directive and is appended by
        # _build_plan_prompt, so the assembled static prompt is what to guard.
        # The directive is unchanged; the memory collapse renamed its carrier.
        self.agent._clear_turn_route()
        self.addCleanup(self.agent._clear_turn_route)
        prompt = self.agent._build_plan_prompt("hello", "")
        self.assertIn("use memory[search] and cite the retrieved source", prompt)


class ValidToolsLiteralTests(unittest.TestCase):
    # `VALID_TOOLS` is a set, so a spelling repeated inside the literal is silent at
    # runtime and only visible as a gap between the literal's element count and the
    # built set's length. The `security_lab` census found `whitelist` written twice
    # (spec §14 item 39); this leg is what stops that returning unnoticed.
    @classmethod
    def setUpClass(cls):
        import ast
        from pathlib import Path

        tree = ast.parse((Path(__file__).resolve().parent.parent / "agent.py")
                         .read_text(encoding="utf-8"))
        cls.elements = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "VALID_TOOLS"
                    for t in node.targets):
                cls.elements = [e.value for e in node.value.elts
                                if isinstance(e, ast.Constant)]
                break
        if not cls.elements:
            raise AssertionError("no VALID_TOOLS literal found in agent.py")

    def test_the_literal_spells_no_name_twice(self):
        dupes = sorted({n for n in self.elements if self.elements.count(n) > 1})
        self.assertEqual([], dupes,
                         f"VALID_TOOLS spells {dupes} more than once")

    def test_element_count_matches_the_built_set(self):
        import agent

        self.assertEqual(len(self.elements), len(agent.VALID_TOOLS))


if __name__ == "__main__":
    unittest.main()
