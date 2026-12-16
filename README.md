# Kestrel (formerly AgentBot)

A personal AI assistant that actually finishes the job on your Windows machine — and can show you the receipts.

Kestrel plans multi-step work, drives the real desktop (mouse, keyboard, screen, files, browser, Office), answers you on Telegram, Gmail, WhatsApp and Instagram, listens and speaks — and refuses to tell you it succeeded until the logs prove it.

<img width="1716" height="898" alt="Kestrel GUI screenshot" src="https://github.com/user-attachments/assets/69e783c9-b905-4f45-9d5e-f105080e458c" />
*Screenshot of an earlier shell. The current window is a single `QMainWindow` titled **KESTREL** with a reactor state bar, a desktop pet overlay and three swappable themes; a fresh capture is pending.*

---

## The loop

Every turn runs **Reason → Act → Observe → Verify**, capped at 30 steps so a confused model cannot spin forever. It does not stop at "here is how you would do it" — it does it, then checks that the world changed.

- **One client, native capabilities.** `deepseek-flash` serves text, vision and web search/fetch over a single OpenAI-compatible API. No provider chain to keep in sync and no failover to debug.
- **A router that trims the list, not the capability.** The tool catalog is 140 entries folded into clusters. Each turn retrieves the relevant rows — top 8 by rank, hard-capped at 20 advertised — and a turn that needs something else asks for it rather than being told it cannot. The full `all` mode stays one config flip away for A/B runs.
- **Retirement without breakage.** 112 old tool spellings still resolve to their cluster, so stored macros, notes and muscle memory keep working after a rename.

## Guardrails — the part that makes it deployable

| Gate | What it stops |
| --- | --- |
| **Verification engine** | A claim of "sent" or "saved" with no successful tool call behind it is blocked and the turn retries. Delivery needs a server receipt; a file write needs a signed one. Fails closed. |
| **Approval relay** | Every outbound channel — Gmail, Calendar, Telegram, WhatsApp, Instagram, Typefully, MCP — routes through one human sign-off, with per-turn or per-hour caps. |
| **Sandbox** | Generated code runs inside an AppContainer and Job Object with outbound loopback denied, and every deletion leaves an HMAC-verified receipt. |
| **Loop guard** | Three identical clicks, or three actions on a screen that never changed, stop the turn instead of burning it. |
| **Presence and interruption gate** | It knows whether you are at the desk. A meeting on the calendar holds the thought — queued, never dropped. Away, background work stays read-only unless you granted writes for that goal. |
| **Undo** | File operations record their inverse, so "undo" is a real action rather than an apology. |

## It gets better while you sleep

- **Nightly distillation** turns the day's execution traces into dated lessons and injects the newest ones as a bounded block. Core rules stay fixed text; lessons live beside them.
- **Macros** turn a proven screen workflow into replayable muscle memory that costs no vision tokens.
- **Skills** move the heavy tool manuals out of the standing prompt into loadable `SKILL.md` files, keeping prompt headroom where the model needs it.

## Numbers, and where they come from

Every figure here is countable in the tree, not estimated in prose.

| Claim | Source |
| --- | --- |
| 140 catalog entries | `agent.py:6882` (`VALID_TOOLS`) |
| 112 retired names that still resolve | `tool_registry.py:47` (`ALIASES`) |
| Top 8 retrieved, 20 rows a turn at most | `prompt_router.py:266-267` |
| Retrieval is the default, `all` is a flip | `prompt_router.py:262` |
| 30 steps before a turn must stop | `agent.py:263` |
| 7,800-token prompt wall | `agent.py:1182` |
| 5,309 test methods across 165 modules | `tests/test_*.py` |

## What it does not do

Stated plainly, because the gaps are the roadmap:

- No Wi-Fi, Bluetooth, LAN or device-presence sensing of any kind.
- No continuous screen capture — only on-demand looks, plus an opt-in proactive timer that ships off.
- No system or loopback audio. That is a deliberate earlier decision, not an oversight.
- No credential-field masking in the screen path.
- Parallel sub-agents and self-authored tools are designed but **unbuilt**.

## Requirements

- **OS:** Windows 10/11 — several tools are Windows-specific.
- **Python:** 3.11 (developed on 3.11.9 via `pyenv-win`).
- **System binaries:** [MPV](https://mpv.io/) for media playback, [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki), and a Chromium or Chrome browser. `ffmpeg` is bundled through `imageio-ffmpeg`, so no system install is needed.
- **One API key** — `DEEPSEEK_API_KEY`.
- **Tests:** run them with that same pyenv 3.11.9 interpreter, not `.venv` — see [TESTING.md](TESTING.md).

## Installation

```bash
# 1. Clone
git clone https://github.com/SaifSirhan/AgentBot.git
cd AgentBot

# 2. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows

# 3. Install dependencies
pip install -r requirements.txt
```

## Configuration

Kestrel reads configuration from `%APPDATA%\Kestrel\config.json` and from
environment variables. Secrets are provided as environment variables so they are
never written to disk.

| Variable | Purpose |
| --- | --- |
| `DEEPSEEK_API_KEY` | The one client: text, vision, search and fetch |

## Usage

```bash
python agent_gui_qt.py
```

Type a request and press Enter. Type `/help` for slash commands. The system tray
icon keeps unattended work running while the window is hidden. See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for how a request flows through
the system.

## Project layout

| Module | Role |
| --- | --- |
| `agent.py` | The turn loop, tool dispatch and catalog |
| `agent_gui_qt.py` | PySide6 window, state bar, ghost completion |
| `prompt_router.py` | Intent routing and the per-turn row budget |
| `tool_registry.py` | Schema-validated specs, cluster actions, aliases |
| `verification_engine.py` | Anti-hallucination gate on the final reply |
| `verification_adapter.py` | Replays recorded tool calls against the claim |
| `python_sandbox.py` | AppContainer + Job Object execution |
| `undo_stack.py` | Reversible file operations |
| `loop_guard.py` | Repeat-action verdicts |
| `macro_engine.py` | Records and replays learned UI workflows |
| `skill_manager.py` | Discovers and loads `SKILL.md` manuals |
| `rag_tool.py` | Document indexing and hybrid search |
| `memory.py`, `experiential_memory.py` | Persistent facts and learned lessons |
| `nightly.py` | Unattended distillation cycle |
| `presence.py`, `interrupt_gate.py` | Desk awareness and deferred thoughts |
| `standing_goals.py`, `scheduler.py`, `task_ledger.py` | Goals that survive across turns |
| `event_bus.py` | File, Telegram and battery triggers — read-only turns |
| `gateway.py`, `telegram_user.py`, `gmail_tool.py`, `whatsapp_tool.py` | Outbound channels behind approval |
| `kali_bus.py` | The human approval relay |
| `voice.py`, `voice_output.py`, `wake_word.py`, `audio_bus.py` | Listening and speaking |
| `uia_control.py`, `os_control.py`, `screen.py` | Screen reading and grounded input |
| `document_tools.py`, `office_editor.py`, `office_control.py` | DOCX / XLSX / PPTX / PDF editing |
| `hud_core.py` | Reactor HUD and desktop pet |
| `evals.py` | Offline selection and pass-rate harness |
| `skills/`, `tools/`, `themes/`, `assets/` | Manuals, per-file tools, QSS themes, pet art |

## Testing

```bash
python -m unittest tests.test_tool_aliases      # one module at a time
python -m evals --repeats=3                     # selection_v2 scoring
```

Run suites one module at a time rather than in bulk discovery. The eval harness
scores tool selection against frozen suites — it executes nothing, but it does
make one live model call per case, so it needs a configured key and it is not
free. A run is a JSON file, and repeats matter because the same case flips its
answer between runs often enough that one run is not a number to steer by.

## License

**Non-commercial use only.** You may install, study, modify and share Kestrel for
personal, educational, research and hobby purposes under the PolyForm
Noncommercial License 1.0.0 — see [LICENSE](LICENSE). The terms cover the code,
the documentation, and the Kestrel character design and pet artwork.

Commercial use needs a separate written license: **saifsirhan01@gmail.com**
