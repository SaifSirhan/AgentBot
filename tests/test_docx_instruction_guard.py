"""Instruction prose must never be written into a Word document (spec §14 item 84).

On 2026-12-22 a turn asked `documents[edit]` to lay out a weekly logbook table.
`document_tools.edit_docx` matched its paragraph branch on the bare substring
"append" appearing anywhere in the instruction, then took everything after that
word as the paragraph text because its capture regex had no delimiter to work
with. The document gained this paragraph, verbatim:

    a new table at the end of the document, matching the style of the existing
    weekly log tables (3 columns: ...). Header row: ... Do not include the word
    counts.

...and no table. The instruction had been `append a new table at the end of the
document, ...`, and the tool wrote the request back at the user.

Two rules close that. A verb now needs its marker at the head of the instruction
with an explicit delimiter, so prose that merely mentions "append" cannot select
a branch, and the `text = instruction` fallback is gone: an unparsed payload is
refused, not dumped. On top of that, text that reads as a directive about the
document's own structure is refused by both editors, and `office_editor` gained
the structured `add_table` act the caller actually wanted.

Run: python -m unittest tests.test_docx_instruction_guard -v
"""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import document_tools
import gen_tool_briefs
import office_editor
import prompt_catalog

from docx import Document
from tool_registry import BRIEF_MAX_CHARS

# The paragraph the corrupted document actually ended up holding, byte for byte.
REPORTED_PROSE = '''a new table at the end of the document, matching the style of the existing weekly log tables (3 columns: DATE, ACTIVITY, SIGNATURE & REMARK FROM ORGANIZATION SV). Header row: \u2013\u2013DATE", "ACTIVITY", "SIGNATURE & REMARK FROM ORGANIZATION SV". Then two rows: "21/12" | "Membuat persediaan dan pengujian sistem untuk pembentangan. Menguji aliran Akses Pusat Data dan membaiki isu kebenaran peranan pangkalan data supaya hanya Ketua dan pentadbir boleh meluluskan permohonan akses pusat data." | "" and "22/12" | "Menghadiri mesyuarat bersama Pengarah dan penyelia. Menerima maklum balas untuk menambah baik modul Akses Pusat Data bagi senario akses ad-hoc dan berulang, serta cadangan penambahan QR pass dan pemantauan penghunian pusat data secara langsung." | "". Do not include the word counts.'''

# The instruction that produced it: the verb the branch matched on, then the blob.
REPORTED_INSTRUCTION = "append " + REPORTED_PROSE

WEEK_COLUMNS = ["\u2013\u2013DATE", "ACTIVITY",
                "SIGNATURE & REMARK FROM ORGANIZATION SV"]
WEEK_ROWS = [
    ["21/12", "Membuat persediaan dan pengujian sistem untuk pembentangan.", ""],
    ["22/12", "Menghadiri mesyuarat bersama Pengarah dan penyelia.", ""],
]


class EditDocxInstructionTest(unittest.TestCase):
    """`document_tools.edit_docx` parses markers, not any sentence."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.path = str(Path(self._tmp.name) / "log.docx")
        doc = Document()
        doc.add_paragraph("Log Intern")
        table = doc.add_table(rows=1, cols=3)
        for cell, value in zip(table.rows[0].cells, WEEK_COLUMNS):
            cell.text = value
        doc.save(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def _body(self):
        return [p.text for p in Document(self.path).paragraphs]

    def test_the_reported_instruction_writes_nothing(self):
        before = self._body()
        result = document_tools.edit_docx(self.path, REPORTED_INSTRUCTION)
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertEqual(self._body(), before)
        joined = "\n".join(self._body())
        self.assertNotIn("Do not include the word counts", joined)
        self.assertNotIn("Header row", joined)

    def test_mentioning_a_verb_mid_sentence_does_not_select_a_branch(self):
        # The old branch fired on `"append" in inst`, so an instruction that only
        # quoted the word wrote the whole sentence into the page.
        before = self._body()
        result = document_tools.edit_docx(
            self.path, "The report should append the totals at the end")
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertEqual(self._body(), before)

    def test_an_unparsable_instruction_reports_that_nothing_changed(self):
        result = document_tools.edit_docx(self.path, "make it nicer please")
        self.assertIn("Nothing was changed", result)

    def test_a_plain_paragraph_still_appends(self):
        # The guard is against directives, not against ordinary prose.
        result = document_tools.edit_docx(
            self.path, "add paragraph: Menghadiri mesyuarat bersama Pengarah.")
        self.assertTrue(result.startswith("Added paragraph"), result)
        self.assertIn("Menghadiri mesyuarat bersama Pengarah.", self._body())

    def test_paragraph_text_that_describes_a_table_is_refused(self):
        before = self._body()
        result = document_tools.edit_docx(self.path,
                                          "add paragraph: " + REPORTED_PROSE)
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertEqual(self._body(), before)

    def test_an_explicit_table_row_still_works(self):
        result = document_tools.edit_docx(
            self.path, "add table row: 0|21/12|Membuat persediaan.|-")
        self.assertTrue(result.startswith("Added a row"), result)
        table = Document(self.path).tables[0]
        self.assertEqual([c.text for c in table.rows[1].cells],
                         ["21/12", "Membuat persediaan.", "-"])

    def test_a_table_row_with_the_wrong_width_is_refused(self):
        rows = len(Document(self.path).tables[0].rows)
        result = document_tools.edit_docx(self.path, "add table row: 0|only-one")
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertEqual(len(Document(self.path).tables[0].rows), rows)


class OfficeEditorGuardTest(unittest.TestCase):
    """`append_paragraph` takes content; structure has its own act."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.path = str(Path(self._tmp.name) / "log.docx")
        doc = Document()
        doc.add_paragraph("Log Intern")
        doc.save(self.path)
        self.addCleanup(self._tmp.cleanup)

    def edit(self, action, data):
        return json.loads(office_editor.safe_edit_docx(self.path, action, data))

    def test_append_paragraph_refuses_the_reported_instruction(self):
        before = len(Document(self.path).paragraphs)
        result = self.edit("append_paragraph", {"text": REPORTED_PROSE})
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"]["code"], "INVALID_DATA")
        self.assertEqual(len(Document(self.path).paragraphs), before)

    def test_append_paragraph_still_takes_ordinary_prose(self):
        for text in ("Summary", "Notes",
                     "Menyiasat pepijat produksi di mana Asset Owner tidak dapat "
                     "melihat menu mereka.",
                     "Sultan of Selangor's Birthday parade was on the calendar."):
            with self.subTest(text=text[:24]):
                self.assertTrue(self.edit("append_paragraph",
                                          {"text": text})["ok"], text)

    def test_add_table_builds_a_header_and_rows(self):
        result = self.edit("add_table", {"columns": WEEK_COLUMNS,
                                         "rows": WEEK_ROWS})
        self.assertTrue(result["ok"], result)
        doc = Document(self.path)
        self.assertEqual(len(doc.tables), 1)
        table = doc.tables[0]
        self.assertEqual(len(table.rows), 3)
        self.assertEqual([c.text for c in table.rows[0].cells], WEEK_COLUMNS)
        self.assertEqual([c.text for c in table.rows[1].cells], WEEK_ROWS[0])
        self.assertEqual([c.text for c in table.rows[2].cells], WEEK_ROWS[1])

    def test_add_table_needs_explicit_structure(self):
        before = len(Document(self.path).tables)
        for data in ({"columns": WEEK_COLUMNS},
                     {"columns": [], "rows": WEEK_ROWS},
                     {"columns": WEEK_COLUMNS, "rows": []},
                     {"columns": WEEK_COLUMNS, "rows": [["too", "short"]]},
                     {"columns": WEEK_COLUMNS, "rows": ["not a list"]},
                     {"columns": WEEK_COLUMNS, "rows": WEEK_ROWS,
                      "text": REPORTED_PROSE}):
            with self.subTest(keys=sorted(data)):
                result = self.edit("add_table", data)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["error"]["code"], "INVALID_DATA")
        self.assertEqual(len(Document(self.path).tables), before)

    def test_add_table_text_is_not_the_instruction_escape_hatch(self):
        # A caller that puts the directive in a row value still gets the words on
        # the page: the structured acts are where content belongs, and the shape
        # guard protects `text`, which has no structure to check.
        result = self.edit("add_table", {"columns": WEEK_COLUMNS,
                                         "rows": [["21/12", REPORTED_PROSE, ""]]})
        self.assertTrue(result["ok"], result)


class DispatchTest(unittest.TestCase):
    """The cluster routes reach the hardened handlers, not the old behaviour."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.path = str(Path(self._tmp.name) / "log.docx")
        doc = Document()
        doc.add_paragraph("Log Intern")
        doc.save(self.path)
        self.addCleanup(self._tmp.cleanup)

    def test_documents_edit_does_not_write_the_instruction(self):
        with mock.patch.object(agent, "_stage_undo", return_value=None):
            result = agent._execute_tool_impl(
                {"tool": "documents", "action": "edit",
                 "input": self.path + "|" + REPORTED_INSTRUCTION})
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertNotIn("Do not include the word counts",
                         "\n".join(p.text for p in Document(self.path).paragraphs))

    def test_documents_edit_safe_adds_the_table(self):
        with mock.patch.object(agent, "_stage_undo", return_value=None):
            result = json.loads(agent._execute_tool_impl(
                {"tool": "documents", "action": "edit_safe",
                 "input": {"filepath": self.path, "action": "add_table",
                           "data": {"columns": WEEK_COLUMNS,
                                    "rows": WEEK_ROWS}}}))
        self.assertTrue(result["ok"], result)
        table = Document(self.path).tables[0]
        self.assertEqual([c.text for c in table.rows[0].cells], WEEK_COLUMNS)


class PromptVisibilityTest(unittest.TestCase):
    """The structured acts have to reach a prompt, or the caller improvises prose.

    Refusing the prose is only half the fix: a model that cannot see
    `add_table` falls back to describing a table, which is how the document ended
    up holding the request. Two carriers matter and both are pinned here. The
    per-turn native payload shortens a row to `spec.brief` once the budget
    compacts it (native_tools.py:205), and a brief is the first sentence of the
    description cut at 160 chars (gen_tool_briefs.py). The routed text prompt
    reads its line from `prompt_catalog.DESCRIPTIONS` instead of the registry
    (prompt_catalog.py:369). An act name absent from either is an act that does
    not exist for that turn.
    """

    ACTS = ("append_paragraph", "replace_text", "add_table", "add_table_row")

    def setUp(self):
        self.spec = agent.TOOL_REGISTRY.get("documents")

    def test_the_brief_an_unbudgeted_turn_sees_names_every_act(self):
        for act in self.ACTS:
            with self.subTest(act=act):
                self.assertIn(act, self.spec.description)

    def test_the_brief_a_budget_compacted_turn_sees_names_every_act(self):
        # The regression this exists for: the description grew past 160 chars in
        # one sentence, so the brief stopped carrying the act names even though
        # the fat description did.
        self.assertIsNotNone(self.spec.brief, "documents has no brief to compact to")
        for act in self.ACTS:
            with self.subTest(act=act):
                self.assertIn(act, self.spec.brief)

    def test_the_carriers_stay_inside_their_ceilings(self):
        self.assertLessEqual(len(self.spec.description), 500)
        self.assertLessEqual(len(self.spec.brief), BRIEF_MAX_CHARS)

    def test_the_brief_is_what_the_generator_still_derives(self):
        # tool_briefs.py is generated; a hand edit there is lost on the next run.
        self.assertEqual(self.spec.brief,
                         gen_tool_briefs.make_brief(self.spec.description))

    def test_the_routed_catalog_line_names_every_act(self):
        catalog = prompt_catalog.DESCRIPTIONS["documents"]
        for act in self.ACTS:
            with self.subTest(act=act):
                self.assertIn(act, catalog)

    def test_the_catalog_still_names_all_five_cluster_actions(self):
        text = prompt_catalog.DESCRIPTIONS["documents"].lower()
        for action in sorted(agent.DOCUMENTS_ACTIONS):
            with self.subTest(action=action):
                self.assertIn(action, text)


if __name__ == "__main__":
    unittest.main()
