"""Phase 5a: a tool lives in its own file, and a broken one cannot stop the app.

The gate roadmap §8 puts on discovery is *"import/validation errors and name
collisions are logged and that file is skipped, so a broken tool can't stop the
app."* A loader that raises turns one bad edit into a Kestrel that will not boot,
which is worse than the missing tool, so every test here asserts on what
`discover` returns rather than on it not throwing.

The rest pins the two things the migration must not silently cost: the `screen`
row must keep every field agent.py used to declare inline (asserted against a
literal snapshot of the old declaration, not against the new file, so a shared
mistake cannot vouch for itself), and the heavy input modules must stay out of
`sys.modules` until a call asks for them.

Run: python -m unittest tests.test_plugin_loader -v
"""
import inspect
import sys
import textwrap
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plugin_loader
from tool_registry import ToolRegistry, ToolSpec

GOOD = """
TOOL = {
    "name": "good",
    "description": "does the thing",
    "input_schema": {"type": "object", "properties": {"action": {"type": "string"}}},
    "effect_class": "read_only",
    "timeout": 5,
}


def handle(inp):
    return "handled:%s" % inp
"""


class LoaderContractTests(unittest.TestCase):
    """Discovery is total: whatever a file contains, discover answers for."""

    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp(prefix="kestrel-tools-"))
        self.registry = ToolRegistry()
        self.logs = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, stem, body):
        (self.dir / f"{stem}.py").write_text(textwrap.dedent(body), encoding="utf-8")

    def discover(self, self_dir=None):
        return plugin_loader.discover(
            self.registry, Path(self_dir or self.dir), log=self.logs.append)

    def names(self):
        return list(self.registry.names)

    def test_a_well_formed_file_lands_in_the_registry(self):
        self.write("good", GOOD)
        failures = self.discover()
        self.assertEqual(failures, [])
        self.assertEqual(self.names(), ["good"])
        spec = self.registry.get("good")
        self.assertEqual(spec.description, "does the thing")
        self.assertEqual(spec.effect_class, "read_only")
        self.assertEqual(spec.timeout, 5)
        self.assertEqual(spec.func("x"), "handled:x")

    def test_a_file_that_raises_on_import_is_skipped_and_the_rest_register(self):
        self.write("boom", 'raise RuntimeError("exploded at import")\n')
        self.write("good", GOOD)
        failures = self.discover()
        self.assertEqual(self.names(), ["good"])
        self.assertEqual([stem for stem, _ in failures], ["boom"])
        self.assertIn("RuntimeError", failures[0][1])
        self.assertIn("boom", "\n".join(self.logs))

    def test_a_missing_TOOL_is_skipped_with_a_reason(self):
        self.write("handler_only", "def handle(inp):\n    return inp\n")
        failures = self.discover()
        self.assertEqual(self.names(), [])
        self.assertIn("TOOL", failures[0][1])

    def test_a_TOOL_without_its_handler_is_skipped(self):
        self.write("silent", GOOD.rsplit("def handle", 1)[0])
        failures = self.discover()
        self.assertEqual(self.names(), [])
        self.assertIn("handle", failures[0][1])

    def test_an_incomplete_TOOL_names_the_field_that_is_missing(self):
        self.write("sparse", """
            TOOL = {
                "name": "sparse",
                "description": "no schema here",
                "effect_class": "read_only",
                "timeout": 5,
            }


            def handle(inp):
                return inp
        """)
        failures = self.discover()
        self.assertEqual(self.names(), [])
        self.assertIn("input_schema", failures[0][1])

    def test_a_bad_declaration_is_skipped_not_fatal(self):
        # `effect_class` outside the registry's vocabulary: the spec cannot be
        # built, and that has to cost this tool alone.
        self.write("wrong", GOOD.replace('"read_only"', '"telepathy"'))
        self.write("other", GOOD.replace('"name": "good"', '"name": "other"'))
        failures = self.discover()
        self.assertEqual(self.names(), ["other"])
        self.assertEqual(len(failures), 1)

    def test_two_files_with_the_same_name_skip_the_later_one(self):
        self.write("a", GOOD)
        self.write("b", GOOD)
        failures = self.discover()
        self.assertEqual(self.names(), ["good"])
        self.assertIn("collision", failures[0][1].lower())

    def test_colliding_with_an_inline_tool_skips_the_plugin(self):
        # agent.py declares most rows itself; a plugin may not quietly replace one.
        self.registry.register(ToolSpec(
            name="good", description="inline", input_schema={"type": "object"},
            effect_class="read_only", timeout=1, func=lambda inp: inp))
        self.write("a", GOOD)
        failures = self.discover()
        self.assertIn("collision", failures[0][1].lower())

    def test_a_handler_must_survive_without_being_called(self):
        self.write("cruel", """
            TOOL = {
                "name": "cruel",
                "description": "throws",
                "input_schema": {"type": "object"},
                "effect_class": "read_only",
                "timeout": 5,
            }


            def handle(inp):
                raise ValueError("handler blew up")
        """)
        self.discover()
        # Registration is not execution: discovery succeeded, and the failure
        # belongs to whoever calls the tool, which is agent.py's dispatch path.
        self.assertEqual(self.names(), ["cruel"])
        with self.assertRaises(ValueError):
            self.registry.get("cruel").func("x")

    def test_leading_underscore_files_are_not_tools(self):
        self.write("_template", 'raise RuntimeError("templates never run")')
        self.write("__init__", 'raise RuntimeError("package init never runs")')
        self.write("good", GOOD)
        self.assertEqual(self.discover(), [])
        self.assertEqual(self.names(), ["good"])

    def test_a_missing_directory_is_nothing_to_load(self):
        self.assertEqual(self.discover(self_dir=self.dir / "absent"), [])
        self.assertEqual(self.names(), [])

    def test_a_file_that_cannot_be_decoded_does_not_stop_the_sweep(self):
        self.write("good", GOOD)
        (self.dir / "broken.py").write_bytes(b"\xff\xfe\x00 not source\n")
        failures = self.discover()
        self.assertEqual(self.names(), ["good"])
        self.assertEqual([stem for stem, _ in failures], ["broken"])


class ScreenToolFileTests(unittest.TestCase):
    """The pilot tool: one file, the same row, no heavy import at load time.

    These literals are the declaration as agent.py held it inline before the
    move (see the old block at agent.py:8446-8466); updating one here is a
    deliberate prompt change, not a refactor that passed unnoticed.
    """

    DESCRIPTION = (
        "See the desktop: read/describe = text, analyze = vision, "
        "screenshot = app capture (GUI hidden), save = PNG, "
        "dump_tree = window UIA, displays = every monitor.")
    ACTIONS: ClassVar = ["analyze", "describe", "displays", "dump_tree", "read",
                         "save", "screenshot"]
    EFFECTS: ClassVar = {
        "read": "read_only",
        "describe": "read_only",
        "dump_tree": "read_only",
        "displays": "read_only",
        "save": "write",
        "analyze": "system_control",
        "screenshot": "system_control",
    }
    POLLING = frozenset({"screenshot", "dump_tree"})

    @classmethod
    def setUpClass(cls):
        import agent
        cls.agent = agent

    def test_the_screen_file_declares_the_row_agent_used_to_hold(self):
        registry = ToolRegistry()
        self.assertEqual(
            plugin_loader.discover(registry, plugin_loader.TOOLS_DIR), [])
        spec = registry.get("screen")
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(spec.timeout, 90)
        self.assertEqual(spec.description, self.DESCRIPTION)
        self.assertEqual(
            sorted(spec.input_schema["properties"]["action"]["enum"]),
            sorted(self.ACTIONS))
        self.assertEqual(spec.input_schema["required"], ["action"])
        self.assertEqual(spec.input_schema["additionalProperties"], False)
        self.assertEqual(dict(spec.action_effects), self.EFFECTS)
        self.assertEqual(spec.polling_actions, self.POLLING)

    def test_the_apps_screen_row_is_the_one_the_loader_registered(self):
        spec = self.agent.TOOL_REGISTRY.get("screen")
        self.assertIsNotNone(spec, "the plugin row must actually be registered")
        self.assertEqual(spec.description, self.DESCRIPTION)
        self.assertEqual(spec.timeout, 90)
        self.assertEqual(dict(spec.action_effects), self.EFFECTS)
        self.assertEqual(spec.polling_actions, self.POLLING)

    def test_the_screen_row_still_shares_the_catalog_place(self):
        # No `mcp` row here: that one enters the registry only when a turn is
        # granted an external tool, so an unconfigured app keeps this inventory.
        # `presence` joined on 2026-12-14 as the second file-declared row beside
        # `screen`, and `goals` the same day as the third, which is what this
        # inventory is actually asserting: that the loader's registry and the
        # catalog agree on which names a file owns.
        self.assertEqual(list(self.agent.TOOL_REGISTRY.names), [
            "calendar", "capability_health", "delegate_task", "desktop", "documents",
            "execute_python", "files", "gmail", "goals", "images", "info",
            "input_control",
            "kali_scope", "kali_task", "media", "memory", "presence",
            "qoder_settings", "screen",
            "screen_copilot", "security_lab", "skills", "sprite_control", "system",
            "tasks", "telegram", "web"])

    def test_dispatch_still_goes_through_the_live_host_module(self):
        # `tests/test_screen_cluster.py` patches `agent.read_screen`, not the
        # plugin's own reference, so the plugin has to look the handler up on the
        # host at call time or the whole suite starts driving real captures.
        with mock.patch.object(self.agent, "read_screen",
                               side_effect=lambda: "patched OCR"):
            out = self.agent.TOOL_REGISTRY.get("screen").func(
                {"action": "read", "input": ""})
        self.assertEqual(out, "patched OCR")

    def test_dispatch_follows_the_host_passed_to_discover(self):
        # tests/test_autonomous_task_integration.py execs agent.py under a private
        # name that never enters sys.modules. A plugin that looked for an
        # importable `agent` there would drive the real desktop instead of the
        # copy under test, so the host is whoever called discover().
        host = {
            "_cluster_input_text": lambda data: data.get("input", ""),
            "_live_tool_func": lambda func: func,
            "read_screen": lambda: "from the calling copy",
        }
        registry = ToolRegistry()
        plugin_loader.discover(registry, plugin_loader.TOOLS_DIR, host=host)
        # Discovery rebinds the one shared tool module, so hand it back to the
        # app's agent or a later test in this class dispatches into `host`.
        tool_module = inspect.getmodule(registry.get("screen").func)
        self.addCleanup(setattr, tool_module, "HOST", vars(self.agent))
        with mock.patch.object(self.agent, "read_screen",
                               return_value="from the process-wide agent"):
            out = registry.get("screen").func({"action": "read"})
        self.assertEqual(out, "from the calling copy")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(self.agent, "read_screen",
                               side_effect=AssertionError("must not run")):
            out = self.agent.TOOL_REGISTRY.get("screen").func(
                {"action": "teleport", "input": ""})
        self.assertIn("ERROR: unknown screen action", str(out))
        self.assertIn("dump_tree", str(out))

    def test_a_capture_action_still_demands_its_window(self):
        with mock.patch.object(self.agent, "uia_dump_tree",
                               side_effect=AssertionError("must not run")):
            out = self.agent.TOOL_REGISTRY.get("screen").func(
                {"action": "dump_tree", "input": "   "})
        self.assertIn("needs a window", str(out))

    def test_the_screen_tool_file_imports_no_desktop_heavyweight(self):
        # The point of the split is that reading a tool file costs nothing.
        code = ("import sys, plugin_loader\n"
                "from tool_registry import ToolRegistry\n"
                "before = set(sys.modules)\n"
                "plugin_loader.discover(ToolRegistry(), plugin_loader.TOOLS_DIR)\n"
                "leaked = [m for m in ('pyautogui','cv2','PIL.ImageGrab')\n"
                "            if m in sys.modules and m not in before]\n"
                "print(leaked)")
        self.assertEqual(probe(code, first=""), "[]")


class LazyHeavyImportTests(unittest.TestCase):
    """Boot must not pay for the input stack a turn may never touch."""

    def test_importing_agent_leaves_pyautogui_unloaded(self):
        self.assertEqual(probe("print('pyautogui' in sys.modules)"), "False")

    def test_importing_agent_leaves_the_deferred_tool_modules_unloaded(self):
        # gmail_tool drags in the whole google api chain, telegram_user drags in
        # telethon and aiohttp, and pytesseract drags in pandas.
        code = ("names = ('gmail_tool', 'telegram_user', 'yt_dlp',\n"
                "         'pytesseract', 'pandas')\n"
                "print([n for n in names if n in sys.modules])")
        self.assertEqual(probe(code), "[]")

    def test_a_deferred_name_resolves_to_the_module_on_first_use(self):
        self.assertEqual(
            probe("ok = all(agent._heavy(n) is sys.modules[n]\n"
                  "          and getattr(agent, n) is sys.modules[n]\n"
                  "          for n in ('gmail_tool', 'telegram_user'))\n"
                  "print(ok)"),
            "True")

    def test_the_yt_dlp_flag_still_reports_importability(self):
        # audit_tools._probe_stream_media reads this name and calls a False "yt-dlp
        # is not importable", so the flag has to keep meaning "the import worked";
        # only when it is computed moves.
        self.assertEqual(
            probe("v = agent.YTDLP_AVAILABLE\n"
                  "print(v, 'yt_dlp' in sys.modules, "
                  "agent.yt_dlp is sys.modules['yt_dlp'])"),
            "True True True")

    def test_importing_screen_defers_pytesseract_and_pandas(self):
        code = "print('pytesseract' in sys.modules, 'pandas' in sys.modules)"
        self.assertEqual(probe(code, first="import sys, screen\n"), "False False")

    def test_the_deferred_ocr_still_pins_the_tesseract_path(self):
        code = (
            "import sys\n"
            "pyt = type(sys)('pytesseract')\n"
            "pyt.pytesseract = type('Cfg', (), {'tesseract_cmd': None})()\n"
            "pyt.image_to_string = lambda img: 'read text'\n"
            "pyt.TesseractNotFoundError = type('TesseractNotFoundError', "
            "(Exception,), {})\n"
            "pil = type(sys)('PIL')\n"
            "pil.ImageGrab = type('G', (), "
            "{'grab': staticmethod(lambda **k: 'shot')})()\n"
            "sys.modules.update({'pytesseract': pyt, 'PIL': pil,\n"
            "                    'PIL.ImageGrab': pil.ImageGrab})\n"
            "import screen\n"
            "out = screen.capture_and_read_screen()\n"
            "print(out, '|', pyt.pytesseract.tesseract_cmd)")
        self.assertEqual(
            probe(code, first=""),
            "read text | C:\\Program Files\\Tesseract-OCR\\tesseract.exe")

    def test_a_missing_ocr_dependency_is_an_error_string_not_a_crash(self):
        # Deferring the import moves the failure from boot to the call, and the
        # docstring promises an ERROR string rather than an exception. `None` in
        # sys.modules is how Python spells "this import is forbidden".
        code = ("import sys\n"
                "sys.modules.update({'pytesseract': None, 'PIL': None})\n"
                "import screen\n"
                "out = screen.capture_and_read_screen()\n"
                "print(out.startswith('ERROR:'))")
        self.assertEqual(probe(code, first=""), "True")

    def test_a_deferred_module_still_answers_its_own_caller(self):
        # PEP 562 only intercepts attribute access, so a bare global read of a
        # deferred name inside agent.py misses `__getattr__` and raises NameError.
        # `None` in sys.modules keeps the probe off the network: the flag resolves
        # to False, and the caller must still reach its refusal.
        code = ("import sys\n"
                "sys.modules['yt_dlp'] = None\n"
                "import agent\n"
                "print(agent.stream_media('anything'))")
        self.assertIn("yt-dlp is not installed", probe(code, first=""))

    def test_a_second_request_for_a_heavy_module_returns_the_same_object(self):
        self.assertEqual(
            probe("a = agent._heavy('pyautogui')\n"
                  "b = agent._heavy('pyautogui')\n"
                  "print(a is b, a is sys.modules['pyautogui'])"),
            "True True")

    def test_the_host_attribute_still_resolves_for_a_test_that_patches_it(self):
        # `tests/test_volume_tool.py` does `patch.object(agent.pyautogui, "press")`,
        # which needs the attribute to be the real module object once loaded.
        self.assertEqual(
            probe("m = agent._heavy('pyautogui')\nprint(agent.pyautogui is m)"),
            "True")

    def test_a_patched_attribute_wins_over_the_real_import(self):
        import agent
        fake = mock.MagicMock()
        with mock.patch.object(agent, "pyautogui", fake, create=True):
            self.assertIs(agent._heavy("pyautogui"), fake)

    def test_an_unknown_attribute_still_raises_like_a_normal_module(self):
        import agent
        with self.assertRaises(AttributeError):
            # B009: the constant name is the point -- __getattr__ must reject it.
            getattr(agent, "definitely_not_a_module")  # noqa: B009


def probe(code, first="import sys, agent\n"):
    """Run `code` in a fresh process, with `first` executed before it."""
    import os
    import subprocess
    cwd = str(Path(__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": cwd,
           "PYTHONPYCACHEPREFIX": str(Path(os.environ.get("TEMP", cwd))
                                      / "kestrel-probe-cache")}
    r = subprocess.run([sys.executable, "-B", "-c", first + code],
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, cwd=cwd, env=env, timeout=300,
                       check=False)
    out = r.stdout.strip()
    return out if out else (r.stderr[-500:] or f"rc={r.returncode}")


if __name__ == "__main__":
    unittest.main()
