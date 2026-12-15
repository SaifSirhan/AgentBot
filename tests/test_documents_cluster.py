"""Step 6, cluster 7: the `documents` namespace collapse (spec §4, §9.16).

Run: python -m unittest tests.test_documents_cluster -v

Nothing here may open Word, write a file, or import a live COM object. Three of
the five handlers launch Word through pywin32 and one edits a real document, so
every dispatch leg patches the handler at the `agent` level. A collapse is a
routing change: the only evidence it needs is which handler the envelope reaches,
with what argument, under which class.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, InputValidationError, MAX_BATCH_ACTIONS,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"
OFFICE_MANUAL = ROOT / "skills" / "windows-office" / "SKILL.md"
AGENT_PY = ROOT / "agent.py"

ACTIONS = ("edit", "edit_safe", "read", "inspect", "language")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "edit_document": "edit",
    "edit_docx_safe": "edit_safe",
    "read_word_doc": "read",
    "inspect_docx": "inspect",
    "set_word_language": "language",
}
RETIRED_INV = {action: name for name, action in RETIRED.items()}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "edit": "edit_document",
    "edit_safe": "edit_docx_safe",
    "read": "read_word_doc",
    "inspect": "inspect_docx",
    "language": "set_word_language",
}

# The class each act keeps. Four mutate; `inspect_docx` was the one name in
# `LEGACY_READ_ONLY_TOOLS`, so it is the only read the collapse may advertise.
# `read_word_doc` is NOT a read here: it was absent from that legacy set before
# the cluster existed, and an act that opens Word through COM is not a read the
# machine can prove. A collapse may not buy a member an evidence exemption.
EFFECTS = {
    "edit": "write",
    "edit_safe": "write",
    "read": "write",
    "inspect": "read_only",
    "language": "write",
}

# The empty-argument checks each handler already ran, stated where the model can
# see them. `set_word_language` has no floor because its branch defaulted a blank
# to "en-US"; a minimum there would turn a tolerance into a refusal.
FLOORS = {"edit": 1, "edit_safe": 0, "read": 1, "inspect": 1, "language": 0}

# One representative input per action, in the format its handler parses.
DOCX = r"C:\Users\USER\Documents\report.docx"
SAMPLE = {
    "edit": DOCX + "|Fix the typos in the summary",
    "edit_safe": {"filepath": DOCX, "action": "append_paragraph",
                  "data": {"text": "Notes"}},
    "read": DOCX,
    "inspect": DOCX,
    "language": "en-US",
}

# Counts this cluster must move. All five members were inline dispatcher branches
# with no spec, so unlike `media` this collapse *adds* a registration: the census
# goes 22 to 23, which is the `gmail` situation rather than the `media` one.
DECLARATIONS_BEFORE = 22
# Live, like the alias total below: `documents` took the census from 22 to 23 and
# the `desktop` cluster added one more, then `input_control` traded four member
# specs for one cluster row to reach 21, `images` added a cluster row to reach 22,
# `security_lab` added one more, `info` merged the two specs `weather` and
# `news` carried into one cluster row, `skills` added a cluster row of its own to
# reach 23 and the Phase 6b `calendar` cluster added one more, so the AST count this
# suite reads is 24. `presence` raised it to 25 on 2026-12-14.
DECLARATIONS_AFTER = 26
ALIASES_BEFORE = 74
# Read live, so it tracks the collapses after this one: 79 where `documents`
# stopped, 82 once the three `desktop` names joined the table, 89 once the seven
# `input_control` names did, 93 once the four `images` names did, 97 once the four
# `security_lab` names did, 102 once the five `info` names did and 112 once the
# ten `skills` names did.
ALIASES_AFTER = 112
# Two different "advertised" carriers, measured separately at c1bbfef rather than
# conflated: the static tool line in the plan prompt (`_PROMPT_TOOL_NAMES`, 54
# names) and the per-turn native payload (56 rows, recorded in the roadmap
# section). This leg pins the first; the second loses the same five and gains the
# same one.
STATIC_BEFORE = 54
# 50 where `documents` left the static line, 48 once `desktop` took the three
# window spellings out and put one cluster name back (50 - 3 + 1, measured), 42
# once `input_control` took its seven members out and put one back (48 - 7 + 1),
# 39 once `images` took its four members out and put one back (42 - 4 + 1), 36
# once `security_lab` took its four members out and put one back (39 - 4 + 1),
# 32 once `info` took its five members out and put one back (36 - 5 + 1) and 23
# once `skills` took its ten members out and put one back (32 - 10 + 1) and 24 once
# `calendar` added a row without taking any spelling out. `presence` adds a name and
# retires none: 25.
STATIC_AFTER = 26

# The keyword rows exactly as `bb40d84`-and-later HEAD carried them, transcribed
# from `git show c1bbfef:prompt_catalog.py`. The collapse must reproduce this
# union and nothing else. `set_word_language` had no row, so folding the members
# in adds no keyword for it: parity, not improvement.
RETIRED_KEYWORDS = {
    "edit_docx_safe": ("file", "word", "docx", "document", "edit"),
    "edit_document": ("file", "document", "edit", "docx", "xlsx", "pptx", "pdf"),
    "inspect_docx": ("docx", "word", "document"),
    "read_word_doc": ("word", "docx", "document", "read"),
}

# The audit rows the cluster makes redundant, per the note above SPECIAL_TARGETS:
# "a name that reaches a cluster is not listed here".
REDUNDANT_TARGETS = ("edit_document", "inspect_docx", "read_word_doc",
                     "set_word_language")


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "documents", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("documents")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


class DocumentsRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(agent.TOOL_REGISTRY.get("documents"))

    def test_the_collapse_adds_exactly_one_declaration(self):
        # Five members had no spec, so this cluster is the third of step 6 to
        # raise the census; the count is measured, not remembered.
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_AFTER)

    def test_no_documents_member_is_registered(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old))

    def test_the_cluster_declares_the_worst_member_class(self):
        self.assertEqual(_spec().effect_class, "write")

    def test_each_action_keeps_its_own_class(self):
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action}), effect)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "not_an_act"}), "write")

    def test_the_inspect_act_is_not_raised_to_the_cluster_class(self):
        # `inspect_docx` sat in LEGACY_READ_ONLY_TOOLS. Folding it upward would
        # make a pure read demand mutation evidence it never asked for.
        self.assertEqual(_spec().action_effects["inspect"], "read_only")

    def test_the_read_act_keeps_its_pre_collapse_verdict(self):
        self.assertEqual(_spec().action_effects["read"], "write")

    def test_the_cluster_reports_no_polling_action(self):
        self.assertFalse(effective_is_polling(_spec(), {"action": "read"}))
        self.assertFalse(bool(_spec().polling_actions))
        self.assertFalse(_spec().is_polling)

    def test_the_timeout_carries_the_45_seconds_the_clusters_use(self):
        # No member ever declared a limit: all five were inline branches. The
        # number is advertised text, not enforcement.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])

    def test_the_input_field_is_left_to_the_handler(self):
        # The cluster schema does not constrain `input`, so the act's own
        # handler stays the gatekeeper. `edit_docx_safe` declared no schema and
        # answered a bad envelope with {"ok": false, "error": {"code":
        # "INVALID_DATA"}}; a typed arm here would swap that typed refusal for
        # a dispatcher string on shapes the handler used to receive, which is a
        # behavior change rather than a rename. `memory` and `media` type the
        # field only because those members already advertised strict schemas.
        self.assertEqual(_spec().input_schema["properties"]["input"], {})
        for value in (None, "x", 123, [], {}, {"filepath": DOCX}):
            with self.subTest(value=value):
                _spec().validate({"action": "edit_safe", "input": value})
        # What the schema still refuses: an action outside the five, and any
        # key beside the two the description advertises.
        for bad in ({"action": "convert"},
                    {"action": "read", "input": DOCX, "filepath": DOCX},
                    {"input": DOCX}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputValidationError):
                    _spec().validate(bad)

    def test_the_description_stays_under_the_native_cap(self):
        # native_tools truncates a domain description past its cap, and a
        # truncated action list teaches a tool the model cannot call.
        self.assertLessEqual(len(_spec().description), 500)

    def test_the_cluster_is_an_object_input_tool(self):
        self.assertIn("documents", agent.OBJECT_INPUT_TOOLS)

    def test_the_retired_object_member_keeps_its_row(self):
        self.assertIn("edit_docx_safe", agent.OBJECT_INPUT_TOOLS)

    def test_the_handler_names_all_resolve(self):
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler, None)),
                                f"agent.{handler} is not callable")

    def test_the_action_table_has_five_members(self):
        self.assertEqual(len(agent.DOCUMENTS_ACTIONS), len(ACTIONS))
        self.assertEqual(sorted(agent.DOCUMENTS_ACTIONS), sorted(ACTIONS))

    def test_the_action_table_and_the_registry_enum_agree(self):
        self.assertEqual(sorted(agent.DOCUMENTS_ACTIONS),
                         sorted(_spec().input_schema["properties"]
                                ["action"]["enum"]))

    def test_the_effect_table_covers_the_action_table(self):
        self.assertEqual(set(agent.DOCUMENTS_ACTION_EFFECTS),
                         set(agent.DOCUMENTS_ACTIONS))

    def test_the_handler_names_in_the_table_are_agent_attributes(self):
        for action, row in agent.DOCUMENTS_ACTIONS.items():
            with self.subTest(action=action):
                self.assertIn(row[0], vars(agent))


class DocumentsAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(tool_registry.ALIASES.get(old),
                                 ("documents", action))

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)

    def test_no_name_to_name_row_exists(self):
        for value in tool_registry.ALIASES.values():
            self.assertIsInstance(value, tuple)

    def test_call_action_resolves_each_retired_spelling_first(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, SAMPLE[action]),
                                 ("documents", action))

    def test_call_action_prefers_the_alias_over_a_sibling_action_key(self):
        # `inspect_docx` is a read and `edit_docx_safe` is a write. A stray
        # sibling key must not move a retired name into another act.
        self.assertEqual(call_action("inspect_docx", {"action": "edit"}),
                         ("documents", "inspect"))
        self.assertEqual(call_action("set_word_language", {"action": "read"}),
                         ("documents", "language"))

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                taken = []
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *a, **k: taken.append((a, k))):
                    agent.execute_tool({"tool": old, "input": SAMPLE[action]})
                self.assertEqual(len(taken), 1)

    def test_the_input_text_reaches_the_handler_unchanged(self):
        taken = []
        with mock.patch.object(agent, "read_word_doc",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool(_call("read", DOCX))
        self.assertEqual(taken, [(DOCX,)])


class DocumentsDispatchTests(unittest.TestCase):
    def test_each_action_dispatches_to_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *a, **k: seen.append(a) or "SMOKE"):
                    out = agent.execute_tool(_call(action))
                self.assertEqual(out, "SMOKE")
                self.assertEqual(len(seen), 1)

    def test_no_member_reaches_the_legacy_chain(self):
        # The five arms are gone from `_execute_tool_impl`; a name that still
        # had one would answer without the cluster's schema or effect class.
        import inspect as _inspect
        source = _inspect.getsource(agent._execute_tool_impl)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
                self.assertNotIn(f'tool == "{old}"', source)

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        # The ToolSpec enum is the gate for a dispatched call, so the refusal
        # arrives as a schema error rather than the wrapper's own sentence. What
        # has to hold either way is that no handler is reached.
        taken = []
        with mock.patch.object(agent, "edit_document",
                               side_effect=lambda *a, **k: taken.append(a)):
            out = agent.execute_tool({"tool": "documents", "action": "convert",
                                      "input": DOCX})
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertEqual(taken, [])
        # Below the schema, on the wrapper itself, the same call is refused by
        # name, so a caller that reaches the function directly still learns why.
        self.assertTrue(agent.documents_tool({"action": "convert"}).startswith(
            "ERROR: unknown documents action"))

    def test_the_unknown_action_refusal_lists_the_five_actions(self):
        out = agent.execute_tool({"tool": "documents", "action": "convert",
                                  "input": DOCX})
        for action in ACTIONS:
            self.assertIn(action, out)

    def test_the_dispatcher_resolves_its_handler_live(self):
        # Wrappers bind handler names at call time so a patched agent attribute
        # still answers; a captured early reference would silently test nothing.
        with mock.patch.object(agent, "set_word_language",
                               return_value="SMOKE: language"):
            self.assertEqual(agent.execute_tool(_call("language")),
                             "SMOKE: language")

    def test_a_retired_spelling_still_reaches_its_own_error(self):
        with mock.patch.object(agent, "inspect_docx",
                               return_value="ERROR: file not found"):
            out = agent.execute_tool({"tool": "inspect_docx", "input": DOCX})
        self.assertEqual(out, "ERROR: file not found")

    def test_the_edit_act_still_routes_by_extension(self):
        # Routing is the retired branch's own logic, moved verbatim: a .xlsx
        # argument must reach the spreadsheet editor, not the Word one.
        import document_tools
        for ext, name in ((".docx", "edit_docx"), (".xlsx", "edit_xlsx"),
                          (".pptx", "edit_pptx"), (".pdf", "edit_pdf")):
            with self.subTest(ext=ext):
                with mock.patch.object(document_tools, name,
                                       return_value=f"SMOKE: {name}"):
                    out = agent.execute_tool(
                        _call("edit", f"C:\\tmp\\book{ext}|change it"))
                self.assertEqual(out, f"SMOKE: {name}")

    def test_an_unsupported_extension_still_reports_itself(self):
        out = agent.execute_tool(_call("edit", "C:\\tmp\\notes.txt|change it"))
        self.assertIn("unsupported format", out)

    def test_the_schema_refuses_a_missing_action(self):
        out = agent.execute_tool({"tool": "documents", "input": DOCX})
        self.assertIn("ERROR: Invalid input for documents", out)

    def test_the_language_act_still_defaults_a_blank(self):
        # Parity: the retired branch passed `inp.strip() or "en-US"`. The default
        # belongs to the handler shim, and a floor would turn that tolerance
        # into a refusal, so this leg patches below the shim to see it survive.
        import office_control
        taken = []
        with mock.patch.object(office_control, "set_word_language",
                               side_effect=lambda *a, **k: taken.append(a) or "OK"):
            agent.execute_tool(_call("language", "   "))
        self.assertEqual(taken, [("en-US",)])


class DocumentsFloorTests(unittest.TestCase):
    def test_read_and_inspect_refuse_an_empty_argument(self):
        for action in ("read", "inspect"):
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=AssertionError("ran")):
                    out = agent.execute_tool(_call(action, ""))
                self.assertTrue(out.startswith("ERROR:"), out)

    def test_a_floor_error_names_the_cluster_not_the_old_function(self):
        out = agent.execute_tool(_call("read", ""))
        self.assertIn("documents", out)
        for old in RETIRED:
            self.assertNotIn(old, out)

    def test_the_edit_act_refuses_an_empty_argument(self):
        with mock.patch.object(agent, "edit_document",
                               side_effect=AssertionError("ran")):
            out = agent.execute_tool(_call("edit", ""))
        self.assertTrue(out.startswith("ERROR:"), out)

    def test_the_floor_table_matches_the_wrapper(self):
        # Table shape is the `files` one: (handler name, minimum input length,
        # what the input must hold). Every member takes an argument, so there is
        # no `takes_text` column to carry a value none of them uses.
        for action, floor in FLOORS.items():
            with self.subTest(action=action):
                self.assertEqual(agent.DOCUMENTS_ACTIONS[action][1], floor)


class DocumentsEditSafeObjectTests(unittest.TestCase):
    def test_the_object_reaches_the_handler_untouched(self):
        taken = []
        with mock.patch.object(agent, "edit_docx_safe",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool(_call("edit_safe"))
        self.assertEqual(taken, [(SAMPLE["edit_safe"],)])

    def test_the_retired_call_is_renested_under_input(self):
        taken = []
        with mock.patch.object(agent, "edit_docx_safe",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool({"tool": "edit_docx_safe",
                                "input": dict(SAMPLE["edit_safe"])})
        self.assertEqual(taken, [(SAMPLE["edit_safe"],)])

    def test_object_input_members_gained_exactly_one_pair(self):
        self.assertIn(("documents", "edit_safe"), agent.OBJECT_INPUT_MEMBERS)
        # Three came from retired names; gmail's Phase 6 write acts added three
        # that have no retired spelling but take the same structured argument, and
        # `calendar`'s Phase 6b write acts added two more.
        self.assertEqual(len(agent.OBJECT_INPUT_MEMBERS), 8)

    def test_a_string_input_for_the_edit_safe_act_is_not_a_dict(self):
        # `edit_docx_safe` parses a JSON string itself, so text must still reach
        # it as text rather than being wrapped in another object.
        payload = json.dumps(SAMPLE["edit_safe"])
        taken = []
        with mock.patch.object(agent, "edit_docx_safe",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool(_call("edit_safe", payload))
        self.assertEqual(taken, [(payload,)])

    def test_the_edit_safe_act_does_not_open_word(self):
        # A text argument for `edit_safe` is not re-nested into an object: it
        # reaches the handler, which answers with its own INVALID_DATA refusal.
        # The claim pinned here is that Word is never opened, and that the
        # collapse answers exactly as the retired spelling did.
        import office_editor
        seen = []
        with mock.patch.object(office_editor, "safe_edit_docx",
                               side_effect=lambda *a, **k: seen.append(a)):
            out = agent.execute_tool(_call("edit_safe", "not json"))
            retired = agent.execute_tool({"tool": "edit_docx_safe",
                                          "input": "not json"})
        self.assertEqual(seen, [])
        self.assertIs(json.loads(out)["ok"], False)
        self.assertEqual(out, retired)

    def test_a_malformed_envelope_still_reaches_the_handler_both_ways(self):
        # The unconstrained `input` field is what keeps these nine shapes
        # arriving at `edit_docx_safe`, which answers each with its own typed
        # refusal. Pinning both spellings together means a later edit that
        # tightens the schema has to change this answer on purpose. The editor
        # is patched so the check cannot touch Word or the disk.
        import office_editor
        shapes = (
            None, 123, [], {}, "not json", "null",
            {"action": "append_paragraph"},
            {"filepath": DOCX, "action": "append_paragraph"},
            {"filepath": DOCX, "action": "append_paragraph",
             "data": {}, "extra": 1},
        )
        for value in shapes:
            with self.subTest(value=value):
                seen = []
                # Built inline, not through `_call`: that helper reads a `None`
                # argument as "use the valid sample", which would send this leg
                # the one envelope that reaches the editor.
                cluster_call = {"tool": "documents", "action": "edit_safe",
                                "input": value}
                retired_call = {"tool": "edit_docx_safe", "input": value}
                with mock.patch.object(office_editor, "safe_edit_docx",
                                       side_effect=lambda *a, **k: seen.append(a)):
                    cluster = agent.execute_tool(cluster_call)
                    retired = agent.execute_tool(retired_call)
                self.assertEqual(seen, [])
                self.assertEqual(cluster, retired)
                self.assertFalse(cluster.startswith("ERROR:"), cluster)
                self.assertEqual(
                    json.loads(cluster)["error"]["code"], "INVALID_DATA")


class DocumentsBatchTests(unittest.TestCase):
    def test_two_inspects_batch_in_parallel(self):
        mode, refusal = batch_execution_mode(
            [_call("inspect"), _call("inspect")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_a_retired_spelling_batches_like_the_cluster(self):
        mode_old, _ = batch_execution_mode(
            [{"tool": "inspect_docx", "input": DOCX},
             {"tool": "inspect_docx", "input": DOCX}], agent.TOOL_REGISTRY)
        self.assertEqual(mode_old, BATCH_PARALLEL)

    def test_an_edit_never_batches_as_a_read(self):
        mode, refusal = batch_execution_mode(
            [_call("inspect"), _call("edit")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_read_act_does_not_buy_a_parallel_batch(self):
        mode, _ = batch_execution_mode(
            [_call("read"), _call("read")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_documents_batch_still_respects_the_cap(self):
        calls = [_call("inspect")] * (MAX_BATCH_ACTIONS + 1)
        mode, refusal = batch_execution_mode(calls, agent.TOOL_REGISTRY)
        self.assertIsNone(mode)


class DocumentsGroupTests(unittest.TestCase):
    def test_documents_is_not_a_group_safe_tool(self):
        self.assertNotIn("documents", agent.SAFE_GROUP_TOOLS)

    def test_no_retired_documents_spelling_is_group_safe(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)

    def test_every_action_is_refused_in_a_group_turn(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            for action in ACTIONS:
                with self.subTest(action=action):
                    out = agent.execute_tool(_call(action))
                    self.assertIn("disabled in group chats", out)
        finally:
            agent.GROUP_MODE = previous

    def test_the_group_permission_resolves_a_retired_spelling_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertFalse(agent._group_call_allowed(old, {"input": DOCX}))

    def test_a_group_execution_refusal_names_the_cluster(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            out = agent.execute_tool(_call("edit"))
        finally:
            agent.GROUP_MODE = previous
        self.assertIn("disabled in group chats", out)
        self.assertIn("'documents'", out)

    def test_a_group_refusal_does_not_bracket_an_action(self):
        # `_group_refusal` brackets only for tools listed in GROUP_SAFE_ACTIONS,
        # which is how the `media` refusal reads too. `documents` is blocked
        # whole in groups, so no action belongs in its refusal.
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            reply = agent._group_refusal("documents", {"action": "edit"})
        finally:
            agent.GROUP_MODE = previous
        self.assertNotIn("documents[", reply)

    def test_the_read_act_is_blocked_in_groups_as_the_prose_says(self):
        # The group block spells out `documents[inspect]` as blocked. Prose that
        # the gates contradict would be the worse of the two, so the behavior is
        # pinned next to the sentence.
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            out = agent.execute_tool(_call("inspect"))
        finally:
            agent.GROUP_MODE = previous
        self.assertIn("disabled in group chats", out)
        self.assertNotIn("inspect_docx", out)

    def test_the_group_prose_names_the_cluster(self):
        text = Path(AGENT_PY).read_text(encoding="utf-8")
        self.assertIn("documents[inspect]", text)
        self.assertNotIn("execute_python, inspect_docx", text)


class DocumentsGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard()

    def test_no_documents_action_gets_a_polling_allowance(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn(action, agent.SYSTEM_POLLING_ACTIONS)

    def test_every_action_has_its_own_guard_identity(self):
        seen = {_identity("documents", SAMPLE[action], action)
                for action in ACTIONS}
        self.assertEqual(len(seen), len(ACTIONS))

    def test_two_acts_over_one_file_do_not_share_a_guard_identity(self):
        # `edit_safe` is the structured member, so it reaches the guard with a
        # dict payload. Two acts over the same document must not share a streak:
        # the object's own filepath is not the cluster's act.
        shared = SAMPLE["edit_safe"]
        self.assertNotEqual(_identity("documents", shared, "edit_safe"),
                            _identity("documents", shared, "read"))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, SAMPLE[action]),
                                 _identity("documents", SAMPLE[action], action))

    def test_one_edit_under_two_spellings_counts_once(self):
        guard = self._guard()
        cycle = ({"tool": "edit_document", "input": SAMPLE["edit"]},
                 _call("edit"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "EDITED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_one_edit_safe_object_under_two_spellings_counts_once(self):
        # The structured member is the case the fold must not miss: the retired
        # spelling arrives as a dict, the cluster spelling as an envelope.
        guard = self._guard()
        cycle = ({"tool": "edit_docx_safe", "input": dict(SAMPLE["edit_safe"])},
                 _call("edit_safe"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "EDITED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_an_edit_streak_does_not_shelter_an_inspect_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("documents", _call("edit"), "EDITED")
        self.assertEqual(guard.check("documents", _call("inspect")).value,
                         "PASS")


class DocumentsVerificationTests(unittest.TestCase):
    """A collapse may not lose an evidence verb or a path receipt it started with."""

    def evidence(self, action, text=None):
        return verification_adapter._actions_for(
            "documents", {"action": action,
                          "input": SAMPLE[action] if text is None else text})

    def test_the_two_members_with_evidence_keep_it_through_the_cluster(self):
        for action in ("edit", "edit_safe"):
            with self.subTest(action=action):
                self.assertEqual(
                    verification_adapter.DOMAIN_ACTION_EVIDENCE[
                        ("documents", action)],
                    verification_adapter.TOOL_EVIDENCE[RETIRED_INV[action]])

    def test_the_retired_rows_are_still_in_the_tool_table(self):
        for old in ("edit_document", "edit_docx_safe"):
            with self.subTest(name=old):
                self.assertIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_only_the_inspect_act_evidences_a_read(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                read = "read" in self.evidence(action)
                self.assertEqual(read, action == "inspect")

    def test_the_read_act_is_not_read_only(self):
        self.assertFalse(verification_adapter.tool_is_read_only(
            "documents", {"action": "read", "input": DOCX}))

    def test_the_inspect_act_is_read_only(self):
        self.assertTrue(verification_adapter.tool_is_read_only(
            "documents", {"action": "inspect", "input": DOCX}))

    def test_a_retired_spelling_answers_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    verification_adapter._actions_for(old, SAMPLE[action]),
                    self.evidence(action))
                self.assertEqual(
                    verification_adapter.tool_is_read_only(old, SAMPLE[action]),
                    verification_adapter.tool_is_read_only(
                        "documents", {"action": action, "input": SAMPLE[action]}))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(gv._requirement_met(
                    gv.call_action(RETIRED_INV[action]),
                    {("documents", action)}))
                self.assertTrue(gv._requirement_met(
                    gv.call_action("documents", {"action": action}),
                    {gv.call_action(RETIRED_INV[action],
                                    {"input": SAMPLE[action]})}))

    def test_a_sibling_action_does_not_meet_a_narrower_requirement(self):
        import goal_verification as gv
        self.assertFalse(gv._requirement_met(
            gv.call_action("documents", {"action": "edit"}),
            {("documents", "edit_safe")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("documents", {"action": "read"}),
            {("documents", "inspect")}))

    def test_the_write_acts_are_path_calls_under_both_spellings(self):
        import goal_verification as gv
        for action in ("edit", "edit_safe"):
            with self.subTest(action=action):
                self.assertTrue(gv._is_path_call(
                    "documents", {"action": action, "input": SAMPLE[action]}))
                self.assertTrue(gv._is_path_call(RETIRED_INV[action],
                                                 {"input": SAMPLE[action]}))

    def test_a_cluster_path_call_still_yields_the_document_path(self):
        # `_tool_paths` was keyed by the retired name alone. A `documents` call
        # that counts as a path call but returns no path would skip the content
        # receipt while still passing the "a document was written" gate.
        import goal_verification as gv
        self.assertEqual(
            gv._tool_paths("documents", {"action": "edit",
                                         "input": SAMPLE["edit"]}), [DOCX])
        self.assertEqual(
            gv._tool_paths("documents", {"action": "edit_safe",
                                         "input": SAMPLE["edit_safe"]}), [DOCX])

    def test_the_retired_spelling_still_yields_the_document_path(self):
        import goal_verification as gv
        self.assertEqual(gv._tool_paths("edit_document",
                                        {"input": SAMPLE["edit"]}), [DOCX])
        self.assertEqual(gv._tool_paths("edit_docx_safe",
                                        {"input": SAMPLE["edit_safe"]}), [DOCX])

    def test_the_edit_safe_success_receipt_is_required_under_both_spellings(self):
        # `{"ok": false}` was a failure because the act was special-cased by
        # name. Losing that arm would let a refused edit read as a success.
        import goal_verification as gv
        body = json.dumps({"ok": False, "error": "locked"})
        self.assertFalse(gv._tool_succeeded("edit_docx_safe", body))
        self.assertFalse(verification_adapter._tool_succeeded(
            "documents", body, {"action": "edit_safe",
                                "input": SAMPLE["edit_safe"]}))

    def test_a_edit_safe_call_selects_the_docx_verifier(self):
        engine = verification_adapter.build_engine([
            ("documents",
             {"action": "edit_safe", "input": SAMPLE["edit_safe"]},
             json.dumps({"ok": True, "sha256": "0" * 64}))])
        self.assertTrue(engine.executions[0].success)

    def test_the_inspect_act_still_falls_through_the_legacy_row(self):
        self.assertIn("inspect_docx", verification_adapter.LEGACY_READ_ONLY_TOOLS)


class DocumentsPromptTests(unittest.TestCase):
    def test_the_file_group_includes_the_cluster(self):
        self.assertIn("documents", pc.FILE_TOOLS)

    def test_the_file_group_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.FILE_TOOLS)

    def test_the_catalog_describes_one_tool_not_five(self):
        self.assertIn("documents", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)

    def test_the_keyword_table_has_one_documents_row(self):
        self.assertIn("documents", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)

    def test_the_keyword_row_is_exactly_the_union_of_the_retired_rows(self):
        # Parity, measured: folding four rows into one may drop a duplicate
        # token but not a distinct word a user says, and it may not quietly add
        # a routing improvement to a namespace collapse.
        expected = set()
        for tokens in RETIRED_KEYWORDS.values():
            expected.update(tokens)
        self.assertEqual(set(pc.EXTRA_KEYWORDS["documents"]), expected)

    def test_the_spreadsheet_formats_are_routing_keywords(self):
        # Recorded so the gap stays visible the way media recorded mpv/vlc:
        # `.xlsx`, `.pptx` and `.pdf` were only ever keywords of `edit_document`.
        for token in ("xlsx", "pptx", "pdf"):
            with self.subTest(token=token):
                self.assertIn(token, pc.EXTRA_KEYWORDS["documents"])

    def test_the_description_names_the_cluster_for_all_five_acts(self):
        text = pc.DESCRIPTIONS["documents"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_routed_catalog_carries_the_cluster_not_the_members(self):
        names = {t.name for t in
                 pc.build_tools(frozenset(agent._available_tool_names()))}
        self.assertIn("documents", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_static_prompt_advertises_fifty_names(self):
        # 54 measured in `_PROMPT_TOOL_NAMES` at c1bbfef, minus five members plus
        # one cluster. The per-turn native payload is a separate carrier (56 rows
        # before, 52 after) and is recorded in the roadmap section the way the
        # earlier clusters recorded theirs, not pinned here.
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), STATIC_AFTER)
        self.assertIn("documents", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # Row shape is arm-independent, so the arm is named rather than inherited:
        # an unmatched "hello" prunes `documents` for real now that retrieval
        # ships (§5.2 step 6).
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        lines = [l for l in prompt.splitlines() if l.startswith("- ")]
        named = {l[2:].split(":", 1)[0] for l in lines}
        self.assertIn("documents", named)
        row = [l for l in lines if l.startswith("- documents:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[write, 5 actions, 45s]", row[0])
        for old in RETIRED:
            self.assertNotIn(old, named, old)

    def test_the_python_rule_group_points_at_the_cluster(self):
        # The FILE_TOOLS group is live prompt text. A turn about editing a
        # document must not still be taught a retired spelling.
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""):
            prompt = agent._build_plan_prompt(
                "Fix the typos in my docx file", "")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, prompt)

    def test_the_step_line_names_the_cluster_and_its_action(self):
        self.assertIn("documents[edit_safe]", native_tools.step_head(
            "documents", {"action": "edit_safe", "input": SAMPLE["edit_safe"]}))

    def test_a_retired_step_line_gains_the_resolved_action(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    native_tools.step_head(old, {"input": "x"}),
                    f"{old}[{action}]")

    def test_a_retired_object_name_keeps_its_own_head(self):
        self.assertEqual(
            native_tools.step_head("edit_docx_safe",
                                   {"input": dict(SAMPLE["edit_safe"])}),
            "edit_docx_safe[edit_safe]")


class DocumentsManualTests(unittest.TestCase):
    def setUp(self):
        self.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_names_the_cluster_for_every_act(self):
        lines = self.text.splitlines()
        at = next(i for i, line in enumerate(lines)
                  if line.startswith("  documents("))
        row = lines[at]
        for line in lines[at + 1:]:
            if not line.startswith("    "):
                break
            row += "\n" + line
        self.assertIn("documents(action=", row)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', row)

    def test_the_manual_keeps_the_files_boundary(self):
        # The reason this cluster is named carefully: a .docx body edit is
        # `documents[edit_safe]`, while plain text is `files[write]`.
        section = self.text.split("documents(action=")[1][:700].lower()
        self.assertIn("files[", section)

    def test_the_office_skill_names_the_cluster(self):
        text = OFFICE_MANUAL.read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, text)
        self.assertIn("documents", text)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)


class DocumentsStaticSurfaceTests(unittest.TestCase):
    """The repo's prose surfaces, measured rather than assumed."""

    def prose_surfaces(self):
        files = [ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md",
                 ROOT / "TESTING.md", ROOT / "requirements.txt"]
        files += sorted((ROOT / "skills").glob("*/SKILL.md"))
        return files

    def test_no_prose_surface_names_a_retired_spelling(self):
        for doc in self.prose_surfaces():
            if not doc.exists():
                continue
            text = doc.read_text(encoding="utf-8", errors="replace")
            for old in RETIRED:
                with self.subTest(doc=str(doc.relative_to(ROOT)), name=old):
                    self.assertNotIn(old, text)

    def test_the_audit_no_longer_special_cases_a_cluster_member(self):
        import audit_tools
        for name in REDUNDANT_TARGETS:
            with self.subTest(name=name):
                self.assertNotIn(name, audit_tools.SPECIAL_TARGETS)

    def test_the_office_probes_keep_their_retired_keys(self):
        # The probe rows answer "is pywin32 importable", which is a capability
        # question about the host, not a routing one. VALID_TOOLS still carries
        # both names, so the keys stay where the media `stream` key stayed.
        import audit_tools
        for name in ("read_word_doc", "set_word_language"):
            with self.subTest(name=name):
                self.assertIn(name, audit_tools.PROBES)

    def test_the_eval_fixtures_still_name_the_retired_tools(self):
        # Left alone on purpose: evals.py routes every fixture name through
        # call_action, so `edit_docx_safe` selects the same pair the cluster
        # produces. Retargeting them would test the fixture, not the collapse.
        for suite in ("selection_v1.json", "selection_v2.json"):
            text = (ROOT / "evals_suites" / suite).read_text(encoding="utf-8")
            for name in ("edit_docx_safe", "edit_document", "inspect_docx",
                         "read_word_doc"):
                with self.subTest(suite=suite, name=name):
                    self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
