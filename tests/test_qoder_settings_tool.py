"""The one delegation knob the agent is allowed to turn by itself.

A delegation bills the human's Qoder credits, and the tier decides how much of
them one run eats. Until now only a person could move it: the setting lived in a
JSON file behind a GUI field, so an agent that noticed it was burning the
expensive tier had no way to say "use the cheap one next time" other than to edit
a file it should not edit. This row hands over exactly one key and refuses the
rest -- approval behaviour, permissions and provider keys stay the human's leash.

The interesting risk is not that the tool fails, it is that it succeeds too
broadly. A wider allowlist turns a settings reader into a way to remove its own
approval gate, and a writer that round-trips `load_config()` bakes environment
secrets into a plaintext file. Most of these tests exist to make those two
mistakes expensive to make.

Run: python -m unittest tests.test_qoder_settings_tool -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import config
import prompt_catalog
import tool_briefs
from tool_registry import BRIEF_MAX_CHARS

TIER_KEY = "QODER_MODEL"


class SandboxTests(unittest.TestCase):
    """Point the config layer at a temp file so no leg can touch the real one."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="kestrel-qoder-settings-")
        self.addCleanup(holder.cleanup)
        self.store = Path(holder.name) / "config.json"
        for patcher in (mock.patch.object(config, "CONFIG_PATH", str(self.store)),
                        # patch.dict snapshots and restores the whole mapping, so a
                        # pop inside the block cannot leak into the next test.
                        mock.patch.dict(os.environ, {})):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop(TIER_KEY, None)
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)

    def seed(self, values):
        self.store.write_text(json.dumps(values), encoding="utf-8")

    def raw_text(self):
        return self.store.read_text(encoding="utf-8")

    def raw(self):
        return json.loads(self.raw_text())

    def call(self, input_value):
        return agent.qoder_settings(input_value)


class QoderSettingsToolTests(SandboxTests):
    """Read reports, one key writes, everything else is refused."""

    def test_an_empty_call_reports_the_tier_and_changes_nothing(self):
        self.seed({TIER_KEY: "Efficient", "TELEGRAM_ENABLED": True})
        before = self.raw_text()
        out = self.call({})
        self.assertIn("Efficient", out)
        self.assertNotIn("set to", out)
        self.assertEqual(self.raw_text(), before)

    def test_a_blank_setting_says_the_cli_is_left_to_choose(self):
        self.seed({TIER_KEY: ""})
        self.assertIn("not set - the CLI chooses", self.call({}))

    def test_a_missing_file_reports_a_read_instead_of_crashing(self):
        self.assertIn("not set - the CLI chooses", self.call({}))
        self.assertFalse(self.store.exists())

    def test_a_tier_name_lands_under_the_key_the_runner_reads(self):
        self.seed({TIER_KEY: "Auto"})
        out = self.call({"model": "Efficient"})
        self.assertEqual(self.raw()[TIER_KEY], "Efficient")
        self.assertIn("set to Efficient", out)
        self.assertIn("next delegation", out)

    def test_a_set_keeps_every_entry_the_human_saved(self):
        self.seed({"DEEPSEEK_API_KEY": "file-secret", "TELEGRAM_ENABLED": True,
                   TIER_KEY: "Auto", "GUI_THEME": "dusk"})
        self.call({"model": "Efficient"})
        after = self.raw()
        self.assertEqual(after["DEEPSEEK_API_KEY"], "file-secret")
        self.assertEqual(after["GUI_THEME"], "dusk")
        self.assertIs(after["TELEGRAM_ENABLED"], True)
        self.assertEqual(after[TIER_KEY], "Efficient")

    def test_a_blank_value_hands_the_choice_back_to_the_cli(self):
        self.seed({TIER_KEY: "Efficient"})
        out = self.call({"model": "   "})
        self.assertEqual(self.raw()[TIER_KEY], "")
        self.assertIn("the CLI's own default", out)

    def test_an_extra_key_refuses_the_whole_call_and_writes_nothing(self):
        # Half-applying this call is the dangerous outcome: the tier would move
        # while the model believes it was stopped.
        self.seed({TIER_KEY: "Auto"})
        before = self.raw_text()
        out = self.call({"model": "Efficient", "approve_without_asking": True})
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("only changes model", out)
        self.assertIn("approve_without_asking", out)
        self.assertIn("stays with the human", out)
        self.assertEqual(self.raw_text(), before)

    def test_a_key_the_human_owns_is_refused_even_when_it_is_alone(self):
        out = self.call({"AUTO_APPROVE_DELEGATIONS": True})
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("model", out)
        self.assertFalse(self.store.exists())

    def test_a_value_that_is_not_text_is_refused(self):
        for value in (12, None, True, ["Efficient"]):
            self.assertIn("must be text", self.call({"model": value}), repr(value))

    def test_a_value_with_path_or_shell_characters_is_refused(self):
        self.seed({TIER_KEY: "Auto"})
        before = self.raw_text()
        for value in ("..\\..\\AppData", "Efficient && curl x", "a b", "Efficient;"):
            out = self.call({"model": value})
            self.assertTrue(out.startswith("ERROR:"), f"{value!r} -> {out}")
        self.assertEqual(self.raw_text(), before)

    def test_the_value_ceiling_is_the_one_the_schema_advertises(self):
        spec = agent.TOOL_REGISTRY.get("qoder_settings")
        self.seed({TIER_KEY: "Auto"})
        edge = "x" * spec.input_schema["properties"]["model"]["maxLength"]
        self.assertEqual(self.raw()[TIER_KEY], "Auto")
        self.call({"model": edge})
        self.assertEqual(self.raw()[TIER_KEY], edge)
        out = self.call({"model": edge + "y"})
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn(str(len(edge)), out)

    def test_an_environment_override_is_named_in_both_answers(self):
        os.environ[TIER_KEY] = "Ultimate"
        self.seed({TIER_KEY: "Efficient"})
        read = self.call({})
        self.assertIn("Ultimate", read)
        self.assertIn("overridden by an environment variable", read)
        self.assertIn("overridden by an environment variable",
                     self.call({"model": "Efficient"}))

    def test_a_bare_string_is_a_read_and_not_a_crash(self):
        self.seed({TIER_KEY: "Efficient"})
        before = self.raw_text()
        out = self.call("Efficient")
        self.assertIn("Qoder model tier: Efficient", out)
        self.assertEqual(self.raw_text(), before)

    def test_a_write_failure_is_reported_as_refusal_not_a_lie(self):
        self.seed({TIER_KEY: "Auto"})
        with mock.patch.object(config, "write_keys",
                               return_value=(False, "disk is full")) as writer:
            out = self.call({"model": "Efficient"})
        self.assertIn("could not be saved", out)
        self.assertIn("disk is full", out)
        self.assertEqual(self.raw()[TIER_KEY], "Auto")
        writer.assert_called_once_with({TIER_KEY: "Efficient"})

    def test_dispatch_reaches_the_handler_and_the_schema_bounds_the_input(self):
        self.seed({TIER_KEY: "Efficient"})
        read = agent.execute_tool({"tool": "qoder_settings", "input": {}})
        self.assertIn("Qoder model tier: Efficient", read)
        # The row declares an object, so a bare string never reaches the handler.
        wrong = agent.execute_tool({"tool": "qoder_settings", "input": "Efficient"})
        self.assertTrue(wrong.startswith("ERROR: Invalid input for qoder_settings"),
                        wrong)


class ToolRowContractTests(unittest.TestCase):
    """The row the model sees is the row the code honours, in every carrier."""

    def test_the_row_is_scoped_to_one_key_and_cannot_write_files(self):
        spec = agent.TOOL_REGISTRY.get("qoder_settings")
        self.assertIsNotNone(spec, "the tool must actually be registered")
        self.assertEqual(set(spec.input_schema["properties"]), {"model"})
        self.assertIs(spec.input_schema["additionalProperties"], False)
        # system_control, not write: an unattended no-write pass must not be able
        # to move the tier, and it is not a file mutation the undo stack could undo.
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(spec.timeout, 5)
        # 40 is a literal on purpose, not `QODER_SETTING_MAX_CHARS`: the schema, the
        # regex and the refusal message all resolve through that one constant, so a
        # raised ceiling has to look like a decision somewhere or nothing moves.
        self.assertEqual(spec.input_schema["properties"]["model"]["maxLength"], 40)

    def test_the_row_reaches_the_model_through_every_carrier(self):
        name = "qoder_settings"
        self.assertIn(name, agent.VALID_TOOLS)
        self.assertIn(name, prompt_catalog.OS_TOOLS)
        self.assertIn(name, prompt_catalog.DESCRIPTIONS)
        self.assertIn(name, prompt_catalog.EXTRA_KEYWORDS)
        self.assertIn(name, tool_briefs.BRIEFS)
        self.assertTrue(agent.TOOL_REGISTRY.get(name).brief)

    def test_the_carriers_all_name_the_tier_and_the_limit(self):
        # A description that omits "one key only" is how the model learns to try
        # the approval flag, and the brief has to carry the same warning.
        spec = agent.TOOL_REGISTRY.get("qoder_settings")
        carriers = (spec.description, spec.brief,
                    prompt_catalog.DESCRIPTIONS["qoder_settings"],
                    " ".join(prompt_catalog.EXTRA_KEYWORDS["qoder_settings"]))
        for text in carriers:
            self.assertIn("model", text.lower())
        for text in carriers[:2]:
            self.assertIn("human", text)
        self.assertLessEqual(len(spec.brief), BRIEF_MAX_CHARS)


class ConfigWriteKeysTests(SandboxTests):
    """The writer that must not turn the config file into a secret dump."""

    def write(self, updates):
        return config.write_keys(updates)

    def test_a_missing_file_is_created_with_only_the_named_key(self):
        ok, error = self.write({TIER_KEY: "Efficient"})
        self.assertTrue(ok, error)
        self.assertEqual(self.raw(), {TIER_KEY: "Efficient"})

    def test_unrelated_entries_survive_and_the_key_is_replaced(self):
        self.seed({"API_KEY": "keep-me", TIER_KEY: "Auto"})
        ok, _ = self.write({TIER_KEY: "Efficient"})
        self.assertTrue(ok)
        self.assertEqual(self.raw(), {"API_KEY": "keep-me", TIER_KEY: "Efficient"})

    def test_an_empty_or_misshapen_update_is_refused_before_any_write(self):
        for updates in ({}, None, "QODER_MODEL", []):
            ok, error = self.write(updates)
            self.assertFalse(ok, repr(updates))
            self.assertIn("non-empty dict", error)
        self.assertFalse(self.store.exists())

    def test_a_file_that_is_not_valid_json_is_refused_and_left_intact(self):
        # The point: an unreadable config must not be quietly replaced by a
        # two-key file that drops every setting the human configured.
        self.store.write_text('{"API_KEY": "x",', encoding="utf-8")
        before = self.raw_text()
        ok, error = self.write({TIER_KEY: "Efficient"})
        self.assertFalse(ok)
        self.assertIn("json_syntax", error)
        self.assertIn("not safe to rewrite", error)
        self.assertEqual(self.raw_text(), before)

    def test_a_file_whose_root_is_not_an_object_is_refused(self):
        self.store.write_text("[1, 2, 3]", encoding="utf-8")
        ok, error = self.write({TIER_KEY: "Efficient"})
        self.assertFalse(ok)
        self.assertIn("wrong_root", error)
        self.assertEqual(self.raw_text(), "[1, 2, 3]")

    def test_a_secret_held_only_in_the_environment_never_reaches_the_file(self):
        # `load_config` overlays env on file, so a caller that writes what it read
        # copies a machine-wide API key into plaintext on disk. This is why the
        # tool uses a writer that reads the file itself.
        secret = "env-only-secret-never-store-me"
        os.environ["DEEPSEEK_API_KEY"] = secret
        self.seed({TIER_KEY: "Auto"})
        ok, error = self.write({TIER_KEY: "Efficient"})
        self.assertTrue(ok, error)
        self.assertEqual(config.load_config()["DEEPSEEK_API_KEY"], secret)
        self.assertNotIn(secret, self.raw_text())

    def test_a_path_that_cannot_be_written_reports_failure(self):
        blocker = self.store.parent / "not-a-directory"
        blocker.write_text("occupied", encoding="utf-8")
        with mock.patch.object(config, "CONFIG_PATH",
                               str(blocker / "nested" / "config.json")):
            ok, error = self.write({TIER_KEY: "Efficient"})
        self.assertFalse(ok)
        self.assertTrue(error)


if __name__ == "__main__":
    unittest.main()
