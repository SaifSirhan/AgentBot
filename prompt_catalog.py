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
    "stop_watching", "delegate_task",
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
    "tasks": (
        "Track work with one action: add a task title, complete/focus/activate "
        "by exact title, list tasks with Qoder delegation state, todo "
        "'add: x'/'done: 0'/'clear', remind '30m|text', remind_at '18:00|text', "
        "schedule a RECURRING 'when|what' (also 'list'/'remove|0'), reminders."),
    "delegate_task": (
        "Delegate the active persistent task to Qoder with one approval and "
        "bounded monitoring; does not complete the task."),
    "capability_health": "Read-only capability health and safe next actions.",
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
    "save_macro": "Save a reusable click/type/hotkey macro.",
    "play_macro": "Run a saved macro by name.",
    "watch_system_condition": "Notify once when battery, CPU or RAM crosses a threshold. Input: condition|target_percent|message.",
    "telegram": (
        "Work Telegram with one action: notify 'text' through the bot, send "
        "'Contact|message', edit 'Contact|old|new', image 'Contact|path', "
        "delete 'Contact|text' (previews; '|execute' asks for approval), "
        "search or grep the exported group chat."),
    "send_gif": "Send a GIF to a named contact as the user.",
    "send_maps_url": "Build and send one Google Maps link.",
    "send_maps_list": "Build and send several Google Maps links.",
    "gmail": (
        "Read Gmail with one action: unread lists unread mail (input may be a "
        "count 1-20), read opens one message by its id, search runs a Gmail "
        "query. Read-only — nothing here sends or drafts."),
    "memory": (
        "Work on personal memory with one action: remember 'the fact' or "
        '{"fact": str, "source": "user"|"web"|"agent"}, forget \'the exact '
        "fact text\', search '2-5 keywords' across the user's indexed "
        "documents, name 'the new display name', brains lists the stores."),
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
    "play_macro": ("macro", "play", "movie", "film", "episode", "stremio"),
    "save_macro": ("macro", "save", "record"),
    "weather": ("weather", "forecast", "temperature"),
    "air_quality": ("aqi", "air", "quality", "pollution"),
    "news": ("news", "headlines", "today"),
    "tasks": ("task", "tasks", "todo", "reminder", "reminders", "schedule",
              "add", "create", "complete", "done", "finish", "focus",
              "activate", "start", "list", "show", "ledger", "remind", "timer",
              "alarm", "time", "recurring", "daily", "weekly", "cron"),
    "delegate_task": (
        "task", "tasks", "delegate", "qoder", "active", "monitor", "coding",
        "build", "workspace",
    ),
    "capability_health": ("health", "status", "capabilities", "capability",
                          "preflight", "diagnostic", "diagnostics",
                          "degraded", "unavailable"),
    "telegram": ("telegram", "message", "send", "notify", "text", "user",
                 "delete", "remove", "edit", "image", "photo", "picture",
                 "group", "chat", "search", "grep", "export"),
    "gmail": ("gmail", "mail", "email", "inbox", "unread", "read", "search",
              "message", "subject", "sender"),
    "memory": ("search", "documents", "notes", "files", "rag", "remember",
               "save", "memory", "fact", "forget", "delete", "list", "brains",
               "set", "name"),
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
