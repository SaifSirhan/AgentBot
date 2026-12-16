# Kestrel (formerly AgentBot)

A highly capable, autonomous personal AI assistant for Windows. Kestrel turns natural-language requests into actions on your PC — controlling applications, editing documents, managing files, and navigating the web — wrapped in a custom PySide6 holographic-dark terminal interface.

<img width="1716" height="898" alt="image" src="https://github.com/user-attachments/assets/69e783c9-b905-4f45-9d5e-f105080e458c" />
*Old GUI*

## What it does

Kestrel is not just a wrapper around a chatbot; it is a true computer-use agent. It plans multi-step workflows, executes them via OS Control (mouse and keyboard automation), and verifies its own success. It indexes your documents for retrieval-augmented answers, remembers persistent facts, and learns from its own mistakes. Text, vision and web search all run through one LLM client, so there is no provider chain to keep in sync.

## Smart Architecture (The "Agent" Brain)

- **Autonomous ReAct Loop:** Unlike standard bots that give up after one step, Kestrel uses a Reason → Act → Observe → Verify loop. It keeps working until the job is done.
- **Dynamic Prompt Router:** Intent matching selects the *instructions* a turn carries — "watch a movie" loads the Stremio/OS rules, "edit a file" loads the Python/File rules. Every advertised tool still travels on every turn: the router refuses to hide tools to fit a token budget and raises instead, so a turn is never told a capability is missing.
- **Verification Engine (Anti-Hallucination):** A strict, code-level gate intercepts the agent's final reply. If the agent claims it "sent a message" or "saved a file" but has no successful tool execution in its logs, the message is blocked and the agent is forced to try again.
- **Parameterized Macro Engine:** Kestrel learns muscle memory. When it successfully completes a complex UI task via OS Control, it can silently record those clicks and keystrokes into a reusable JSON macro, replacing them with variables (e.g., `{{TITLE}}`) for instant execution next time without burning Vision API tokens.
- **Experiential Learning (ExpeL):** While the GUI is running, a timer distils the day's execution traces at most once per 24 hours, extracts lessons from failures (e.g., "Wait 3 seconds for Stremio to load"), and injects the newest ones as a learned-lessons block capped at 500 characters. The core rules stay fixed text — lessons are stored beside them, never edited into them.

## Features

- **True OS Control:** Uses `pyautogui`, `mss`, and Vision-Language Models to take screenshots, identify UI elements, and physically move the mouse and click coordinates.
- **Native Office Automation:** Safely reads and edits `.docx` and `.xlsx` files using atomic saving and lock-detection to prevent data loss.
- **One client, native capabilities** — `deepseek-flash` serves text, vision (`image_url` content parts) and web search/fetch (`/v1/tools/search`, `/v1/tools/fetch`) over a single OpenAI-compatible API, so there is no second model to keep in sync and no failover chain to debug.
- **Hybrid Memory** — Combines ChromaDB semantic search with SQLite FTS5 keyword search for blazing-fast, accurate RAG.
- **Skills System (Progressive Disclosure):** Keeps the standing prompt near 3.9k tokens (15.7k characters, measured here and pinned by a budget test) by moving massive tool manuals into loadable `SKILL.md` files.
- **Voice** — Wake-word activation (openWakeWord), speech-to-text (faster-whisper), and text-to-speech (Kokoro).
- **Terminal UI** — A blazing-fast, pitch-black PySide6 interface with neon-mint aesthetics, inline ghost-text autocomplete, and zero bloat.

## Requirements

- **OS:** Windows 10/11 (several tools are Windows-specific).
- **Python:** 3.11 (developed on 3.11.9 via `pyenv-win`).
- **System binaries:** [MPV](https://mpv.io/) (for media playback), [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki), and a Chromium/Chrome browser.
- **One API key** — `DEEPSEEK_API_KEY`. There is a single client, so there is no provider order to configure and no fallback key to keep valid.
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

Kestrel reads configuration from %APPDATA%\Kestrel\config.json and from
environment variables. Secrets should be provided as environment variables so
they are never written to disk.

| Variable | Purpose |
| --- | --- |
| `DEEPSEEK_API_KEY` | The one client: text, vision, search and fetch |

## Usage

```bash
# Launch the PySide6 Terminal GUI
python agent_gui_qt.py
```

Type a request in the chat box and press Enter. Type `/help` for the list of
slash commands. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for how a
request flows through the system.

## Tech Stack

- **GUI:** PySide6 (Qt)
- **AI/Agentic Architecture:** OpenAI SDK (DeepSeek), ReAct Loop, ExpeL
- **Automation:** PyAutoGUI, Playwright, PyGetWindow, MSS
- **Memory/RAG:** ChromaDB, SQLite, Sentence-Transformers
- **Audio:** faster-whisper, Kokoro, openWakeWord

## Project layout

| File | Role |
| --- | --- |
| `agent.py` | LLM routing, tool dispatch, and the agent turn loop |
| `agent_gui_qt.py` | PySide6 Terminal UI |
| `verification_engine.py` | Anti-hallucination gate |
| `macro_engine.py` | Self-learning macro generator and runner |
| `prompt_router.py` | Intent router: selects rule text, ships the whole tool catalog |
| `rag_tool.py` | Document indexing and hybrid search |
| `skills/` | Progressive Disclosure tool manuals |
| `memory.py` | Persistent user facts |
| `telegram_user.py` | Telethon user-account bridge |
| `scheduler.py` | Reminders and scheduled tasks |
| `voice_output.py` | Text-to-speech |
| `voice.py` | Speech-to-text |

## License

**Non-commercial use only.** You may install, study, modify and share Kestrel for
personal, educational, research and hobby purposes under the PolyForm
Noncommercial License 1.0.0 — see [LICENSE](LICENSE). The terms cover the code,
the documentation, and the Kestrel character design and pet artwork.

Commercial use needs a separate written license: **saifsirhan01@gmail.com**
