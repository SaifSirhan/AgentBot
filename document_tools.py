"""
Document editing tools for AgentBot.
Edit DOCX, XLSX, PPTX, and PDF files based on natural-language instructions.
"""
from __future__ import annotations
import os, re, shutil
from pathlib import Path
from datetime import datetime

# One full copy of the file is written per instruction, so without a ceiling a
# long editing session leaves dozens of duplicates of a document the user opened
# once. Three is enough to step back past a bad edit without hoarding the disk.
KEEP_BACKUPS = 3


def _prune_backups(path, keep=KEEP_BACKUPS):
    """Delete this file's older backup copies, newest `keep` excepted.

    The stamp is read from the name rather than from the clock so the ordering is
    the one `_backup` wrote, and the pattern is anchored to it exactly: a
    lookalike a person named themselves is not this function's to remove.
    """
    p = Path(path)
    pattern = re.compile(re.escape(p.stem) + r"\.bak_(\d{8}_\d{6})"
                         + re.escape(p.suffix) + r"$")
    try:
        names = os.listdir(p.parent)
    except OSError:
        return
    copies = sorted((n for n in names if pattern.fullmatch(n)),
                    key=lambda n: pattern.fullmatch(n).group(1))
    for stale in copies[:-keep] if keep else copies:
        try:
            os.remove(p.parent / stale)
        except OSError:
            pass  # Still open in Word; the next edit of this file tries again.


def _backup(path: str) -> str:
    """Create a timestamped backup before editing. Returns the backup path."""
    p = Path(path)
    bak = p.with_suffix(f".bak_{datetime.now().strftime('%Y%m%d_%H%M%S')}{p.suffix}")
    shutil.copy2(p, bak)
    _prune_backups(p)
    return str(bak)


# ---------- DOCX ----------
# Phrases that talk about the document's own structure or issue directives to the
# editor. A logbook sentence about a database fix does not match any of them; a
# replayed prompt does. This is deliberately a marker list rather than an attempt
# to parse English: the cost of a false refusal is one more call, the cost of a
# miss is the user's document holding their own instructions back at them.
_INSTRUCTION_MARKERS = (
    r"\bnew\s+(?:table|row|column|section|heading|paragraph)\b",
    r"\bheader\s+row\b",
    r"\b(?:table|row|column|column\s+layout)s?\s*:",
    r"\b(?:do\s+not|don'?t|dont)\s+(?:include|add|write|use|forget|change)\b",
    r"\bmatching\s+the\s+(?:style|format|existing|same)\b",
    r"\b(?:add|create|build|insert|generate|append|replace)\s+(?:a|an|the|one|two|three|four|\d+)\b",
    r"\bthen\s+(?:two|three|four|five|\d+)\s+(?:rows|entries|lines|paragraphs)\b",
    r"\bthe\s+existing\s+(?:table|row|column|style|document)\b",
    r'"[^"\n]*"\s*\|',
)
_INSTRUCTION_SHAPE_RE = re.compile("|".join(_INSTRUCTION_MARKERS), re.I)


def instruction_shaped(text: str) -> bool:
    """Whether text reads as a directive to an editor rather than as content."""
    return bool(_INSTRUCTION_SHAPE_RE.search(text or ""))


def edit_docx(path: str, instruction: str) -> str:
    """Edit a Word document. Instruction is natural language.

    Supported operations: `add paragraph: <text>`, `replace "old" with "new"`,
    `heading: <text>` and `add table row: <index>|<col>|<col>`. Every one of them
    needs its own marker followed by the payload: an instruction that only
    *mentions* a verb, or that asks for a table to be laid out in prose, is
    refused instead of written into the page.
    """
    from docx import Document
    if not os.path.exists(path):
        return f"ERROR: file not found: {path}"
    if not instruction or not instruction.strip():
        return "ERROR: empty instruction. Nothing was changed."
    _backup(path)
    doc = Document(path)

    # Anchored, so the word "append" inside a sentence about a database append
    # cannot turn the whole instruction into a paragraph.
    para = re.match(r"\s*(?:add\s+paragraph|append)\s*[:\-]\s*(.+)",
                    instruction, re.I | re.S)
    if para:
        text = para.group(1).strip()
        if instruction_shaped(text):
            return ("ERROR: that reads as an instruction, not paragraph text, so "
                    "nothing was written. To add a table use documents[edit_safe] "
                    "with action 'add_table'; to add a row use 'add table row: "
                    "<index>|<col>|<col>'.")
        doc.add_paragraph(text)
        doc.save(path)
        return f"Added paragraph to {path}"

    row = re.match(
        r"\s*add\s+table\s+row\s*[:\-]\s*(\d+)\s*\|\s*(.+)", instruction,
        re.I | re.S)
    if row:
        index = int(row.group(1))
        values = [v.strip() for v in row.group(2).split("|")]
        if index >= len(doc.tables):
            return (f"ERROR: the document has {len(doc.tables)} tables, so index "
                    f"{index} is out of range. Nothing was changed.")
        table = doc.tables[index]
        if len(values) != len(table.columns):
            return (f"ERROR: table {index} has {len(table.columns)} columns but "
                    f"{len(values)} values were given. Nothing was changed.")
        for cell, value in zip(table.add_row().cells, values):
            cell.text = value
        doc.save(path)
        return f"Added a row to table {index} in {path}"

    if "replace" in instruction.lower():
        m = re.search(r'replace\s+["\'](.+?)["\']\s+with\s+["\'](.+?)["\']', instruction, re.I)
        if m:
            old, new = m.group(1), m.group(2)
            count = 0
            for para_ in doc.paragraphs:
                if old in para_.text:
                    para_.text = para_.text.replace(old, new)
                    count += 1
            doc.save(path)
            return f"Replaced {count} occurrence(s) of '{old}' with '{new}'"

    head = re.match(r"\s*(?:add\s+)?heading\s*[:\-]\s*(.+)", instruction,
                    re.I | re.S)
    if head:
        text = head.group(1).strip()
        if instruction_shaped(text):
            return ("ERROR: that reads as an instruction, not heading text, so "
                    "nothing was written.")
        doc.add_heading(text, level=1)
        doc.save(path)
        return f"Added heading '{text}' to {path}"

    return ('ERROR: could not parse DOCX instruction. Try "add paragraph: <text>", '
            'replace "old" with "new", "heading: <text>", or '
            '"add table row: <index>|<col>|<col>". Nothing was changed.')


# ---------- XLSX ----------
def edit_xlsx(path: str, instruction: str) -> str:
    """Edit an Excel spreadsheet. Instruction is natural language.
    Supported: set cell, add row, add formula, rename sheet."""
    import openpyxl
    if not os.path.exists(path):
        return f"ERROR: file not found: {path}"
    _backup(path)
    wb = openpyxl.load_workbook(path)
    ws = wb.active

    inst = instruction.lower()
    if "set" in inst and "cell" in inst:
        m = re.search(r"cell\s+([A-Z]+\d+)\s+to\s+(.+)", instruction, re.I)
        if m:
            cell, val = m.group(1), m.group(2)
            try:
                val = float(val) if re.fullmatch(r"-?\d+(\.\d+)?", val) else val
            except Exception:
                pass
            ws[cell] = val
            wb.save(path)
            return f"Set {cell} = {val} in {path}"

    if "add row" in inst or "append" in inst:
        m = re.search(r"(?:add row|append)[:\s]+(.+)", instruction, re.I)
        if m:
            vals = [v.strip() for v in m.group(1).split(",")]
            ws.append(vals)
            wb.save(path)
            return f"Appended row {vals} to {path}"

    if "formula" in inst:
        m = re.search(r'formula\s+["\'](.+?)["\']\s+(?:in|to)\s+([A-Z]+\d+)', instruction, re.I)
        if m:
            formula, cell = m.group(1), m.group(2)
            ws[cell] = formula
            wb.save(path)
            return f"Set formula {formula} in {cell}"

    return "ERROR: could not parse XLSX instruction."


# ---------- PPTX ----------
def edit_pptx(path: str, instruction: str) -> str:
    """Edit a PowerPoint presentation. Instruction is natural language.
    Supported: add slide, add text to slide, change title."""
    from pptx import Presentation
    if not os.path.exists(path):
        return f"ERROR: file not found: {path}"
    _backup(path)
    prs = Presentation(path)

    inst = instruction.lower()
    if "add slide" in inst:
        m = re.search(r"(?:add slide|new slide)[:\s]+(.+)", instruction, re.I)
        title_text = m.group(1) if m else "New Slide"
        slide = prs.slides.add_slide(prs.slide_layouts[1])  # Title and Content
        slide.shapes.title.text = title_text
        prs.save(path)
        return f"Added slide '{title_text}' to {path}"

    if "title" in inst and "change" in inst:
        m = re.search(r'change title to\s+["\'](.+?)["\']', instruction, re.I)
        if m and prs.slides:
            prs.slides[0].shapes.title.text = m.group(1)
            prs.save(path)
            return f"Changed title to '{m.group(1)}'"

    return "ERROR: could not parse PPTX instruction."


# ---------- PDF ----------
def edit_pdf(path: str, instruction: str) -> str:
    """Edit or create a PDF. Instruction is natural language.
    Supported: extract text, merge, split, add watermark, create from text."""
    from pypdf import PdfReader, PdfWriter

    inst = instruction.lower()

    if "extract" in inst and "text" in inst:
        if not os.path.exists(path):
            return f"ERROR: file not found: {path}"
        reader = PdfReader(path)
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        return text[:5000] + ("\n...[truncated]" if len(text) > 5000 else "")

    if "merge" in inst:
        m = re.search(r"merge[:\s]+(.+)", instruction, re.I)
        if m:
            others = [f.strip() for f in m.group(1).split(",")]
            writer = PdfWriter()
            for f in [path] + others:
                if not os.path.exists(f):
                    return f"ERROR: file not found: {f}"
                for page in PdfReader(f).pages:
                    writer.add_page(page)
            out = path.replace(".pdf", "_merged.pdf")
            with open(out, "wb") as fh:
                writer.write(fh)
            return f"Merged into {out}"

    if "create" in inst:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
        m = re.search(r"create[:\s]+(.+)", instruction, re.I)
        text = m.group(1) if m else instruction
        out = path if path.endswith(".pdf") else path + ".pdf"
        c = canvas.Canvas(out, pagesize=letter)
        y = 750
        for line in text.split("\n"):
            c.drawString(72, y, line)
            y -= 14
            if y < 72:
                c.showPage()
                y = 750
        c.save()
        return f"Created PDF at {out}"

    return "ERROR: could not parse PDF instruction."
