"""Tool metadata for prompt_router: rule groups, keywords, descriptions."""
from __future__ import annotations

from functools import lru_cache

import prompt_router

EXCLUDED = {"chat", "done"}

FILE_TOOLS = frozenset({
    "files", "execute_python", "edit_document", "inspect_docx",
    "edit_docx_safe", "read_word_doc", "set_word_language", "scan_file",
    "quarantine_file", "list_quarantine", "watch_folder", "stop_watching",
})

OS_TOOLS = frozenset({
    "system", "list_windows", "focus_window",
    "close_window", "screen", "click_coordinates", "type_text",
    "get_pixel_color", "uia_click", "uia_type",
    "screen_copilot", "save_macro", "play_macro",
    "clipboard_read", "clipboard_write", "watch_folder",
    "stop_watching", "delegate_to_qoder", "delegate_task",
})

# The five tools the Stremio skill actually needs before it can see and click.
STREMIO_TOOLS = frozenset({
    "play_macro", "system", "screen", "click_coordinates",
})

WEATHER_TOOLS = frozenset({"weather"})
AIR_QUALITY_TOOLS = frozenset({"air_quality"})
MUSIC_TOOLS = frozenset({
    "youtube_search", "play_on_youtube", "musicapp_control",
})

# On-demand tools: only a security turn carries them, so the static prompt
# stays under budget.
SECURITY_TOOLS = frozenset({"kali_task", "kali_scope"})

DESCRIPTIONS = {
    "web": (
        "Work the web with one action: search = a query, summarize = read and "
        "shorten a URL, fetch = a URL as Markdown, map = a site's URLs, crawl = "
        "'url|max_pages', managed_crawl = 'url|mode', research = a topic saved "
        "as a .md report, open = a URL or site name, google_open = search and "
        "open the top result, browse = 'https://site | task', recipe = a saved "
        "browser recipe. Input: {\"action\": one of those, \"input\": the "
        "argument}."),
    "youtube_search": "Search YouTube and open the top result.",
    "get_video_links": "YouTube result links without opening them.",
    "play_on_youtube": "Play a song on YouTube Music.",
    "queue_on_ytm": "Queue a song on YouTube Music via the browser UI.",
    "musicapp_control": (
        "Control MusicAppDesktop playback, volume, queue, search, video "
        "loading, and page navigation."),
    "close_music_tab": "Close the YouTube Music tab in Opera via CDP.",
    "stream_media": "Play YouTube/music/direct video URLs in mpv/VLC.",
    "weather": "Current weather for a place.",
    "air_quality": "Air quality index for a place.",
    "news": "Current headlines by topic.",
    "add_task": "Add a persistent task by title.",
    "complete_task": "Complete a task by exact title; duplicates fail.",
    "focus_task": "Focus task by exact title; duplicates fail.",
    "activate_task": "Activate planned task by exact title; duplicates fail.",
    "list_tasks": (
        "List persistent tasks, statuses, and bounded Qoder delegation state."),
    "delegate_task": (
        "Delegate the active persistent task to Qoder IDE with one approval and "
        "bounded monitoring; does not complete the task."),
    "capability_health": "Read-only capability health and safe next actions.",
    "rag_search": "Search the user's indexed documents by keywords.",
    "files": (
        "Work on files with one action: find or read a path, write "
        "'name|content', patch 'path|||old|||new', "
        "move 'src|substr1,substr2|dest' (asks before moving), mkdir, "
        "open_folder, symbols, repo_map, artifact."),
    "edit_document": "Edit DOCX/XLSX/PPTX/PDF by plain-language instruction.",
    "inspect_docx": "Map a DOCX's paragraphs, tables, cells before editing.",
    "edit_docx_safe": "Locked, atomic Word edit; use for every .docx change.",
    "read_word_doc": "Read all text from a Word file (COM).",
    "execute_python": (
        "Run Python in a fresh, network-blocked sandbox; file writes are "
        "limited to approved roots."
    ),
    "system": (
        "Drive the PC with one action: status, battery health, time, "
        "open_app to launch a program, lock, sleep, shutdown or restart "
        "(power asks you to confirm), plus volume '0-100', media "
        "'play|pause|next|prev|stop', notify, beep. Input: "
        '{"action": status|battery|time|open_app|lock|sleep|shutdown|restart|'
        'volume|media|notify|beep, "input": the argument}.'),
    "list_windows": "List open windows.",
    "focus_window": "Focus a window by partial title.",
    "close_window": "Close a window by partial title.",
    "screen": (
        "Look at the desktop with one action: read or describe the screen, "
        "capture it for a vision answer, save a PNG, hide the GUI and shoot an "
        "app, or list a window's UI Automation elements. Input: "
        '{"action": read|describe|analyze|screenshot|save|dump_tree, '
        '"input": optional window title or question}.'),
    "click_coordinates": "Click x,y in a fresh screenshot.",
    "type_text": "Type into the focused window.",
    "uia_click": "Click a UI Automation element: 'window|element'.",
    "uia_type": "Type into a UI Automation field: 'window|element|text'.",
    "screen_copilot": (
        "Operate one open desktop window from a natural-language goal; asks for "
        "one inline approval before a bounded adaptive plan."),
    "delegate_to_qoder": "Send a website/app/server build to Qoder IDE via clipboard + Ctrl+L chat; then inspect the terminal. Input: prompt and goal.",
    "save_macro": "Save a reusable click/type/hotkey macro.",
    "play_macro": "Run a saved macro by name.",
    "watch_system_condition": "Notify once when battery, CPU or RAM crosses a threshold. Input: condition|target_percent|message.",
    "send_telegram_message": "Notify the user via their own Telegram bot.",
    "telegram_user_send": "Send a Telegram message as the user.",
    "telegram_user_delete": "Preview or delete the user's Telegram messages.",
    "telegram_user_edit": "Edit a recent Telegram message as the user.",
    "send_image_telegram": "Send an image on Telegram as the user.",
    "send_gif": "Send a GIF to a named contact as the user.",
    "send_maps_url": "Build and send one Google Maps link.",
    "send_maps_list": "Build and send several Google Maps links.",
    "gmail_unread": "List unread email.",
    "gmail_read": "Read email by UID.",
    "gmail_search": "Search email by keyword.",
    "set_reminder": "One-shot reminder from a duration.",
    "set_reminder_at": "One-shot reminder at HH:MM.",
    "schedule_task": "Create or manage a recurring job.",
    "list_reminders": "List pending reminders and scheduled jobs.",
    "remember": "Save a lasting personal fact with provenance: a fact string or {\"fact\": string, \"source\": \"user\"|\"web\"|\"agent\"}.",
    "forget": "Remove a lasting personal fact.",
    "generate_image": "Generate an AI image from a prompt.",
    "describe_image": "Describe an image with vision.",
    "scan_file": "Hash and scan a file for malware indicators.",
    "scan_process": "Inspect a running process.",
    "quarantine_file": "Move a suspicious file to quarantine.",
    "load_skill": "Read a skill's full manual or a tool input format.",
    "sprite_control": (
        "Move the desktop pet: fly to a point, fly around, pop in or out, "
        "resize it, or park it in a corner."),
    "skill_manage": "Create, update, list, read, or delete a skill.",
    "kali_task": (
        "Run an approved security task in the Kali lab: one objective and "
        "one or more argv steps."),
    "kali_scope": "Show the Kali lab's allowed targets, expiry, and public setting.",
}

EXTRA_KEYWORDS = {
    "files": ("file", "files", "read", "open", "edit", "write", "save",
              "create", "patch", "change", "find", "search", "move", "rename",
              "folder", "directory", "artifact"),
    "edit_docx_safe": ("file", "word", "docx", "document", "edit"),
    "edit_document": ("file", "document", "edit", "docx", "xlsx", "pptx", "pdf"),
    "inspect_docx": ("docx", "word", "document"),
    "read_word_doc": ("word", "docx", "document", "read"),
    "execute_python": ("python", "script", "run", "code", "docker",
                       "terminal", "server"),
    "system": ("system", "status", "battery", "power", "time", "date", "now",
               "volume", "mute", "media", "play", "pause", "skip", "next",
               "previous", "prev", "stop", "music", "track", "song", "notify",
               "beep", "toast", "open", "app", "launch", "application",
               "docker", "terminal", "server", "code", "lock", "sleep",
               "shutdown", "restart", "reboot"),
    "web": ("browse", "browser", "crawl", "deep", "fetch", "google", "look",
            "managed", "map", "open", "read", "recipe", "research", "run",
            "search", "site", "summarize", "up", "url", "web", "website"),
    "screen": ("screen", "screenshot", "capture", "desktop", "look", "vision",
               "window", "ocr", "read", "elements", "automation", "tree"),
    "click_coordinates": ("click", "desktop", "screen"),
    "type_text": ("type", "write", "keyboard", "desktop", "terminal"),
    "uia_click": ("uia", "automation", "window", "click", "button",
                  "element"),
    "uia_type": ("uia", "automation", "window", "type", "input", "text",
                 "field"),
    "screen_copilot": ("screen", "copilot", "window", "application", "app",
                       "control", "operate", "click", "type", "navigate",
                       "desktop"),
    "delegate_to_qoder": ("qoder", "delegate", "build", "website", "web",
                          "app", "localhost", "server", "complex", "manager"),
    "play_macro": ("macro", "play", "movie", "film", "episode", "stremio"),
    "save_macro": ("macro", "save", "record"),
    "rag_search": ("search", "documents", "notes", "files", "rag"),
    "weather": ("weather", "forecast", "temperature"),
    "air_quality": ("aqi", "air", "quality", "pollution"),
    "news": ("news", "headlines", "today"),
    "add_task": ("task", "tasks", "add", "create", "ledger"),
    "complete_task": ("task", "tasks", "complete", "done", "finish", "ledger"),
    "focus_task": ("task", "tasks", "focus", "ledger"),
    "activate_task": ("task", "tasks", "activate", "start", "ledger"),
    "list_tasks": ("task", "tasks", "list", "show", "ledger"),
    "delegate_task": (
        "task", "tasks", "delegate", "qoder", "active", "monitor", "coding",
        "build", "workspace",
    ),
    "capability_health": ("health", "status", "capabilities", "capability",
                          "preflight", "diagnostic", "diagnostics",
                          "degraded", "unavailable"),
    "send_telegram_message": ("telegram", "message", "send", "notify", "text"),
    "telegram_user_send": ("telegram", "send", "message", "user", "text"),
    "telegram_user_delete": ("telegram", "delete", "remove", "message"),
    "telegram_user_edit": ("telegram", "edit", "message"),
    "set_reminder": ("reminder", "remind", "timer", "alarm"),
    "set_reminder_at": ("reminder", "remind", "alarm", "time"),
    "schedule_task": ("schedule", "recurring", "daily", "weekly", "cron"),
    "remember": ("remember", "save", "memory", "fact"),
    "forget": ("forget", "delete", "memory", "fact"),
    "generate_image": ("image", "picture", "generate", "draw", "create"),
    "describe_image": ("image", "picture", "describe", "look"),
    "stream_media": ("youtube", "music", "video", "stream", "play"),
    "play_on_youtube": ("youtube", "music", "song", "songs", "play",
                        "artist", "album", "track"),
    "youtube_search": ("youtube", "search", "song", "songs", "music",
                       "artist", "album", "track"),
    "queue_on_ytm": ("queue", "add", "music", "youtube", "song"),
    "musicapp_control": ("musicapp", "music", "app", "desktop", "player",
                         "queue", "volume", "seek", "shuffle", "repeat",
                         "library", "playlist", "navigate"),
    "close_music_tab": ("close", "music", "youtube", "tab", "opera"),
    "load_skill": ("skill", "manual", "instructions", "format", "tool"),
    "sprite_control": ("pet", "sprite", "bird", "kestrel", "fly", "flying",
                       "bigger", "smaller", "shrink", "resize", "pop",
                       "corner", "move yourself"),
    "watch_system_condition": ("battery", "cpu", "ram", "notify", "notified", "alert", "monitor", "watch"),
    "run_command": ("run", "command", "terminal", "shell", "docker",
                    "server", "code"),
    "kali_task": ("kali", "security", "scan", "recon", "nmap", "pentest",
                  "vulnerability", "lab"),
    "kali_scope": ("kali", "scope", "targets", "lab", "security"),
}


@lru_cache(maxsize=1)
def build_tools(valid_tools: frozenset[str]) -> tuple[prompt_router.Tool, ...]:
    tools = []
    for name in sorted(valid_tools - EXCLUDED):
        groups = []
        if name in STREMIO_TOOLS:
            groups = ["stremio", "os"]
        elif name in WEATHER_TOOLS:
            groups = ["weather"]
        elif name in AIR_QUALITY_TOOLS:
            groups = ["air_quality"]
        elif name in MUSIC_TOOLS:
            groups = ["music"]
        elif name in SECURITY_TOOLS:
            groups = ["security"]
        elif name in FILE_TOOLS:
            groups = ["python"]
        elif name in OS_TOOLS:
            groups = ["os"]
        tokens = {part for part in name.split("_") if part and part != "safe"}
        tokens.update(EXTRA_KEYWORDS.get(name, ()))
        tools.append(prompt_router.Tool(
            name=name,
            description=DESCRIPTIONS.get(name, name.replace("_", " ")),
            rule_groups=tuple(groups),
            keywords=tuple(sorted(tokens)),
        ))
    return tuple(tools)
