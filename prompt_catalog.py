"""Tool metadata for prompt_router: rule groups, keywords, descriptions."""
from __future__ import annotations

from functools import lru_cache

import prompt_router

EXCLUDED = {"chat", "done"}

# `watch_folder` and `stop_watching` left for `SKILLS_TOOLS`, which carries both of
# the groups they used to reach separately.
FILE_TOOLS = frozenset({
    "files", "execute_python", "documents",
})

# The four clipboard and watcher names left for `SKILLS_TOOLS`; `delegate_task` stays
# because it is standalone by the same §F ruling that keeps `load_skill` standalone.
OS_TOOLS = frozenset({
    "system", "desktop", "screen", "input_control",
    "screen_copilot", "delegate_task", "qoder_settings", "presence",
})

# The three tools the Stremio skill actually needs before it can see, click and
# replay its recording. Two of the four entries used to be members of the input
# cluster, so the group is filed on the cluster name instead.
STREMIO_TOOLS = frozenset({
    "input_control", "system", "screen",
})

# The cluster that answers a weather, AQI, headlines, hardware or model-fit
# question. It is filed on the cluster name the way `media` is, and it keeps the
# two rule groups its members carried: `weather` and `air_quality` each had their
# own, so a branch that returned only one would stop an AQI turn loading the rules
# the retired `air_quality` name loaded.
INFO_TOOLS = frozenset({"info"})
MUSIC_TOOLS = frozenset({"media"})

# The cluster that folds ten loose utilities into one row. It needs its own list
# instead of joining FILE_TOOLS or OS_TOOLS: `build_tools` is a first-match chain,
# two members reached the `python` rules through the file list and four reached the
# `os` rules through the OS list, so filing the cluster in either one would stop an
# entire half of its acts loading the rules their names used to load.
SKILLS_TOOLS = frozenset({"skills"})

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
    "media": (
        "Play media with one action: search = find on YouTube and open the "
        "first result, links = result links without opening one, play = a song "
        "on YouTube Music in Opera, queue = add a song to that tab, close = shut "
        "the music tab, stream = play a URL or query in mpv/VLC, musicapp = "
        "drive MusicAppDesktop with an object. Pause, skip and stop the system "
        "player are system[media]. Input: {\"action\": one of those, "
        "\"input\": the argument}."),
    "info": (
        "Answer a fact about the world or the machine with one action: weather = a "
        "place, air_quality = a place's AQI, news = 'topic|count', hardware = GPU, "
        "VRAM, RAM and CPU cores, models = the Ollama models that fit them. The last "
        "two take no input. Input: {\"action\": one of those, \"input\": the place "
        "or topic}."),
    "tasks": (
        "Track work with one action: add a task title, complete/focus/activate "
        "by exact title, list tasks with Qoder delegation state, todo "
        "'add: x'/'done: 0'/'clear', remind '30m|text', remind_at '18:00|text', "
        "schedule a RECURRING 'when|what' (also 'list'/'remove|0'), reminders."),
    "delegate_task": (
        "Delegate the active persistent task to Qoder with one approval and "
        "bounded monitoring; does not complete the task."),
    "qoder_settings": (
        "Read or set the Qoder model tier a delegation bills; one key only, and "
        "approval, permissions and API keys stay with the human."),
    "capability_health": "Read-only capability health and safe next actions.",
    "files": (
        "Work on files with one action: find or read a path, write "
        "'name|content', patch 'path|||old|||new', "
        "move 'src|substr1,substr2|dest' (asks before moving), mkdir, "
        "open_folder, symbols, repo_map, artifact."),
    "documents": (
        "Work on a document with one action: edit 'filepath|instruction' for a "
        ".docx, .xlsx, .pptx or .pdf, edit_safe for one locked atomic Word change "
        "from a {filepath, action, data} object whose action is append_paragraph, "
        "replace_text, add_table or add_table_row, read for all Word text, "
        "inspect to map a .docx before editing, "
        "language to set Word's default locale."),
    "execute_python": (
        "Run Python in a fresh, network-blocked sandbox; file writes are "
        "limited to approved roots."
    ),
    "system": (
        "Drive the PC with one action: status, battery health, time, "
        "open_app to launch a program, lock, sleep, shutdown or restart "
        "(power asks you to confirm), plus volume '0-100', media "
        "'play|pause|next|prev|stop', notify, beep. undo reverses the last "
        "captured file write/patch/mkdir/move or volume change in this session, "
        "undo_list names what it would reverse, undo_volume targets volume only. "
        "Input: "
        '{"action": status|battery|time|open_app|lock|sleep|shutdown|restart|'
        'volume|undo|undo_list|undo_volume|media|notify|beep, "input": the argument}.'),
    "input_control": (
        "Drive the mouse and keyboard with one action: click at 'x,y' (append "
        "'| Window title'), type into the focused window, read_pixel for the hex "
        "colour at 'x,y', uia_click to click 'window|element', uia_type to write "
        "'window|element|text', save_macro to record 'name|steps_json', play_macro "
        "to replay a saved macro. Input: {\"action\": one of those, \"input\": "
        "the argument}."),
    "desktop": (
        "Work on desktop windows with one action: list returns the open window "
        "titles, focus activates the first window whose title contains the text, "
        "close shuts that window, move sends it to another display. Input: "
        "{\"action\": one of those, \"input\": a window title, or \"Opera | 2\" "
        "for move (the display index comes from screen[displays])."),
    "screen": (
        "Look at the desktop with one action: read or describe the screen, "
        "capture it for a vision answer, save a PNG, hide the GUI and shoot an "
        "app, list every display with its index, position and scale, or list a "
        "window's UI Automation elements. Prefix captures with @2 or @all. Input: "
        '{"action": read|describe|analyze|screenshot|save|dump_tree|displays, '
        '"input": optional window title, question or @display}.'),
    "screen_copilot": (
        "Operate one open desktop window from a natural-language goal; asks for "
        "one inline approval before a bounded adaptive plan."),
    "telegram": (
        "Work Telegram with one action: notify 'text' through the bot, send "
        "'Contact|message', edit 'Contact|old|new', image 'Contact|path', "
        "delete 'Contact|text' (previews; '|execute' asks for approval), "
        "search or grep the exported group chat."),
    "gmail": (
        "Read, draft or send Gmail with one action: unread lists unread mail "
        "(input may be a count 1-20), read opens one message by its id, search "
        "runs a Gmail query, and draft/send/reply take a {to, subject, body} "
        "object (reply takes {uid, body}). A send or a reply first shows the "
        "text and needs the user's approval before anything leaves the mailbox; "
        "a draft saves it unsent."),
    # Phase 6b. Same shape as `gmail`: the row is where a model that has not loaded
    # the manual learns that a write previews first.
    "calendar": (
        "Read or book Google Calendar with one action: list shows what is coming "
        "(input may be a count like 8, or 8|30 for a count and a day window), "
        "search finds upcoming events by keyword, and create/update take an object "
        "(create: {summary, start, end, location, description}; update: {uid, plus "
        "only the fields to change}). A time with no offset means your own zone, "
        "not UTC, and a bare date is all-day. A create or update shows the exact "
        "change and needs your approval before the calendar moves."),
    "memory": (
        "Work on personal memory with one action: remember 'the fact' or "
        '{"fact": str, "source": "user"|"web"|"agent"}, forget \'the exact '
        "fact text\', search '2-5 keywords' across the user's indexed "
        "documents, name 'the new display name', brains lists the stores."),
    "images": (
        "Work with pictures with one action: generate makes an AI image from a "
        "prompt ('prompt|filename.png'), describe answers a question about an image "
        "file with vision ('image.png|question'), reply_gif answers the current chat "
        "with a GIF for an emotion, send_gif sends a GIF to 'contact|search_term'."),
    "security_lab": (
        "Inspect the machine with one action: scan hashes a file and reports its "
        "entropy, suspicious strings and a verdict for a full path, process gives a "
        "running program's path, command line, user and connections for a name or "
        "PID, quarantine moves a file to Downloads\\Quarantine\\ (show the scan "
        "result and get the user's ok first), quarantine_list takes no input. "
        "Input: {\"action\": one of those, \"input\": the argument}."),
    "load_skill": "Read a skill's full manual or a tool input format.",
    # The cluster took over four rows of its own: `watch_system_condition`,
    # `send_maps_url`, `send_maps_list` and `skill_manage`. The registry answers the
    # routed line for a declared tool, so this row is the fallback a name gets when the
    # registry is not in play; it stays short for that reason.
    "skills": (
        "One loose utility with one action: manage a skill, read or write the "
        "clipboard, watch or unwatch a folder, alert on a battery, CPU or RAM "
        "level, publish or queue a Typefully post, send one or several Google "
        'Maps links, or edit the autocorrect list. Input: {"action": one of '
        "those, \"input\": the argument}."),
    "sprite_control": (
        "Move the desktop pet: fly to a point, fly around, pop in or out, "
        "resize it, or park it in a corner."),
    "kali_task": (
        "Run an approved security task in the Kali lab: one objective and "
        "one or more argv steps."),
    "kali_scope": "Show the Kali lab's allowed targets, expiry, and public setting.",
    "presence": (
        "Ask whether a human is at this machine, and tell the assistant how to use "
        "that. state returns keyboard/mouse idle time as active/idle/away, plus any "
        "meeting in progress or starting within ten minutes, plus what the "
        "interruption gate is doing; interrupt returns what was withheld; quiet / "
        'available is the operator\'s own word about being interrupted. Input: '
        '{"action": one of those, "input": optional minutes for quiet}.'),
    "goals": (
        "Work the standing goals a background heartbeat checks on a schedule: list "
        "= every goal with its status and budget, show = one goal's body and last "
        "notes, add = 'name | body | stop condition', pause/resume/done/drop/consent "
        "= the goal's name. A goal is a commitment the machine revisits, not a "
        "reminder, and it modifies nothing until a person grants consent. "
        'Input: {"action": one of those, "input": the argument}.'),
}

EXTRA_KEYWORDS = {
    "files": ("file", "files", "read", "open", "edit", "write", "save",
              "create", "patch", "change", "find", "search", "move", "rename",
              "folder", "directory", "artifact"),
    "documents": ("file", "word", "docx", "document", "edit",
                  "xlsx", "pptx", "pdf", "read"),
    "execute_python": ("python", "script", "run", "code", "docker",
                       "terminal", "server"),
    # "cpu"/"ram" also sit on `skills`, which owns the condition watcher. Shared
    # on purpose: only the ranker tells "watch my CPU until 90%" from "how is my
    # CPU doing", so both rows have to be exposed for it to have a choice.
    "system": ("system", "status", "battery", "power", "cpu", "ram",
               "time", "date", "now",
               "volume", "mute", "undo", "media", "play", "pause", "skip", "next",
               "previous", "prev", "stop", "music", "track", "song", "notify",
               "beep", "toast", "open", "app", "launch", "application",
               "docker", "terminal", "server", "code", "lock", "sleep",
               "shutdown", "restart", "reboot"),
    "web": ("browse", "browser", "crawl", "deep", "fetch", "google", "look",
            "managed", "map", "open", "read", "recipe", "research", "run",
            "search", "site", "summarize", "up", "url", "web", "website"),
    "screen": ("screen", "screenshot", "capture", "desktop", "look", "vision",
               "window", "ocr", "read", "elements", "automation", "tree"),
    "screen_copilot": ("screen", "copilot", "window", "application", "app",
                       "control", "operate", "click", "type", "navigate",
                       "desktop"),
    # The union of the six rows the members had, plus `pixel` and `color`:
    # `get_pixel_color` used to get those two from its own name for free, so
    # dropping them would stop "what colour is that pixel" surfacing the act.
    "input_control": ("automation", "button", "click", "color", "desktop",
                      "element", "episode", "field", "film", "input",
                      "keyboard", "macro", "movie", "pixel", "play", "record",
                      "save", "screen", "stremio", "terminal", "text", "type",
                      "uia", "window", "write"),
    # The union of the three retired rows, plus the four tokens
    # `hardware_scan` and `recommend_models` each used to earn from their own
    # spelling and six words a hardware or model question actually says. The two
    # machine names never had a keyword row, so their reach was exactly those four
    # tokens; a row that carried only the weather words would lose all four the way
    # `input_control` recorded losing `pixel`. `memory` is deliberately absent: the
    # RAM question belongs here, and the fact store keeps the word.
    "info": ("air", "aqi", "cpu", "device", "forecast", "gpu", "hardware",
             "headlines", "model", "models", "news", "pollution", "quality", "ram",
             "recommend", "scan", "temperature", "today", "vram", "weather"),
    "tasks": ("task", "tasks", "todo", "reminder", "reminders", "schedule",
              "add", "create", "complete", "done", "finish", "focus",
              "activate", "start", "list", "show", "ledger", "remind", "timer",
              "alarm", "time", "recurring", "daily", "weekly", "cron"),
    "delegate_task": (
        "task", "tasks", "delegate", "qoder", "active", "monitor", "coding",
        "build", "workspace",
    ),
    "qoder_settings": (
        "model", "tier", "qoder", "delegation", "credits", "cost", "expensive",
        "cheap", "efficient", "billing",
    ),
    "capability_health": ("health", "status", "capabilities", "capability",
                          "preflight", "diagnostic", "diagnostics",
                          "degraded", "unavailable"),
    # The retired members' words plus two conversational verbs, which is a stated
    # gain rather than parity: "message"/"send"/"text" already sit on `gmail` and
    # `files` too, so a request that names a person instead of a surface -- "Tell JEE
    # the kettle is on" -- boosted nothing, and the embedder's K=8 tail for that
    # wording did not carry `telegram` either. The turn then had no row to message
    # anybody with. Cost is one extra prompt row on a "tell me ..." turn: exposure
    # peaks at 16 of the 20-row ceiling and `prompt_router` never hides a tool to fit
    # a budget, so a boost cannot evict the row another request needs.
    "telegram": ("telegram", "message", "send", "notify", "text", "user",
                 "delete", "remove", "edit", "image", "photo", "picture",
                 "group", "chat", "search", "grep", "export", "tell", "ping"),
    "gmail": ("gmail", "mail", "email", "inbox", "unread", "read", "search",
              "message", "subject", "sender", "send", "reply", "draft"),
    # A new capability, not a collapse, so nothing is inherited: these are the words
    # a person uses when they mean their schedule without naming the surface. The
    # day words matter most -- "what have I got tomorrow" boosted no row at all
    # before this cluster existed, and a request that names no tool has to be caught
    # by the noun the user actually says. "book"/"invite" are shared with nothing
    # here, and a shared word is not a conflict: hits are counted per row.
    "calendar": ("calendar", "event", "schedule", "appointment", "meeting", "book",
                 "reschedule", "agenda", "today", "tomorrow", "invite"),
    "memory": ("search", "documents", "notes", "files", "rag", "remember",
               "save", "memory", "fact", "forget", "delete", "list", "brains",
               "set", "name"),
    # The union of the two retired rows, plus five GIF words. The union is parity.
    # The five are a deliberate gain, stated here rather than slipped in: neither
    # `reply_with_gif` nor `send_gif` ever had a keyword row, so "send me a gif"
    # reached them only through the manual a model has to load first. If the ruling
    # is strict parity instead, drop the five and the two acts return to that route.
    "images": ("image", "picture", "generate", "draw", "create", "describe",
               "look", "gif", "gifs", "emotion", "reaction", "meme"),
    # The union of the six retired rows. `get_video_links` never had one, so
    # folding the members in adds no keyword for it: parity, not improvement.
    "media": ("youtube", "music", "video", "stream", "play", "song", "songs",
              "artist", "album", "track", "search", "queue", "add", "musicapp",
              "app", "desktop", "player", "volume", "seek", "shuffle", "repeat",
              "library", "playlist", "navigate", "close", "tab", "opera"),
    # The five tokens the four retired names each got free from their own spelling
    # (`scan`, `file`, `process`, `quarantine`, `list`) plus seven words a security
    # turn actually says. None of the four ever had a keyword row, so their reach was
    # exactly that split; a rowless `security_lab` would keep only `security` and
    # `lab` and lose all five, which is the loss `input_control` recorded for `pixel`.
    "security_lab": ("file", "quarantine", "list", "scan", "process", "malware",
                     "virus", "suspicious", "hash", "entropy", "pid", "restore"),
    "load_skill": ("skill", "manual", "instructions", "format", "tool"),
    "sprite_control": ("pet", "sprite", "bird", "kestrel", "fly", "flying",
                       "bigger", "smaller", "shrink", "resize", "pop",
                       "corner", "move yourself"),
    # The tokens the ten retired names each got free from their own spelling, plus the
    # eight words `watch_system_condition`'s row carried. Strict union, and one word
    # dropped: `post_to_social` split into `post`, `to` and `social`, and `to` is a
    # stopword no user types as a verb, so it is the only token not carried over.
    #
    # Why the row is parity and not an improvement was worth stating when it was
    # written, because the `images` and `security_lab` rows above are both
    # deliberate gains. It is no longer true that these tokens decide nothing:
    # `prompt_router.keyword_hits` reads them on every routed turn to force rows
    # past the ranker (§5.2 step 2), so a word that outlived its handler here can
    # now pull the wrong row into the array. That is what the `system` entry above
    # had to answer -- "cpu"/"ram" survived on this row through the watcher and
    # were missing from the row that reports CPU% and RAM%.
    "skills": ("clipboard", "read", "write", "folder", "watch", "watching", "stop",
               "system", "condition", "skill", "manage", "post", "social", "send",
               "maps", "url", "list", "whitelist", "autocorrect", "publish",
               "battery", "cpu", "ram", "notify",
               "notified", "alert", "monitor"),
    "run_command": ("run", "command", "terminal", "shell", "docker",
                    "server", "code"),
    "kali_task": ("kali", "security", "scan", "recon", "nmap", "pentest",
                  "vulnerability", "lab"),
    "kali_scope": ("kali", "scope", "targets", "lab", "security"),
    # "meeting" and "calendar" also sit on `calendar`, on purpose: "are you in a
    # meeting right now" wants the presence answer, and "what is my next meeting"
    # wants the agenda. Only the ranker tells those apart, so both rows must be
    # exposed for it to have a choice.
    "presence": ("presence", "idle", "away", "unattended", "busy", "free",
                 "interrupt", "disturb", "notification", "quiet", "keyboard",
                 "mouse", "locked", "desk", "meeting", "calendar", "schedule",
                 "status", "asleep", "deferred", "withheld", "muted", "digest"),
    # `tasks` keeps the reminder words: "remind me at six" is still a one-shot alarm
    # and the ledger answers it. These are the words a commitment asks with instead --
    # "am I still on track", "what is unfinished", "keep working on this" -- and
    # "stop condition", the phrase only this row defines.
    "goals": ("goal", "goals", "standing", "commitment", "commitments",
              "heartbeat", "overdue", "revisit", "progress", "budget", "promise",
              "unfinished", "track", "checkup", "stop", "condition",
              # The consent flag is the one thing about a goal the operator has to be
              # asked for, so "may this goal write" has to route here rather than to `files`.
              "consent", "permission", "grant"),
}


@lru_cache(maxsize=1)
def build_tools(valid_tools: frozenset[str]) -> tuple[prompt_router.Tool, ...]:
    tools = []
    for name in sorted(valid_tools - EXCLUDED):
        groups = []
        if name in STREMIO_TOOLS:
            groups = ["stremio", "os"]
        elif name in INFO_TOOLS:
            groups = ["weather", "air_quality"]
        elif name in MUSIC_TOOLS:
            groups = ["music"]
        elif name in SECURITY_TOOLS:
            groups = ["security"]
        elif name in SKILLS_TOOLS:
            groups = ["os", "python"]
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
