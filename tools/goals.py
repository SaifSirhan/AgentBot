"""The `goals` row: the standing commitments a heartbeat works on.

The store, the budgets and the prompt block live in `standing_goals.py`. This file is
only the registry row and the dispatcher: it turns a validated `{"action", "input"}`
envelope into the text the model reads back.

There is deliberately no `run` or `check` action. A goal check is a bounded autonomous
loop -- up to 30 steps and two minutes -- and a tool call that blocked that long inside
the turn that made it would hold the turn lock against itself. The cron row owns when a
goal is worked on; this row owns what the operator can say about it.

Group turns never reach here: `goals` is not in `agent.SAFE_GROUP_TOOLS`, so the gate
refuses the name before the dispatcher sees it. Whether a commitment is overdue is
personal context, and a stranger's message does not get to create one.

`consent` is declared `write`, not `system_control`, and that is a deliberate understatement.
The dialog it opens is unconditional inside the handler -- the same shape as the Typefully
publish ask -- so the louder label buys no safety, while `effect_class` is the worst act in
the cluster: promoting the row would make `goals|list` unspeakable inside a forced read-only
pass, which is exactly the pass that has to be able to report what it is blocked on.
"""

# agent.py's namespace, injected by plugin_loader.discover(host=globals()).
HOST = {}

EFFECTS = {
    "list": "read_only",
    "show": "read_only",
    "add": "write",
    "pause": "write",
    "resume": "write",
    "consent": "write",
    "done": "write",
    "drop": "write",
}

# The row is addressed by its most effectful member, the same way `tasks` carries its
# ledger writes' timeout rather than its listings'.
TIMEOUT_SECONDS = 10

# Eight goals with a body each is more than an operator wants to read in a tool result,
# and the prompt block that shows the same list has its own much tighter cap.
MAX_TOOL_CHARS = 2_400

TOOL = {
    "name": "goals",
    "description": (
        "Work the standing goals a background heartbeat checks on a schedule: list = "
        "every goal with its status and budget, show = one goal's body, stop condition "
        "and last notes, add = 'name | body | stop condition' (the last two parts are "
        "optional), pause = the goal's name, resume = the goal's name, done = the goal's "
        "name to close it by hand, drop = the goal's name to delete it, consent = the "
        "goal's name to ask the person at the machine whether it may modify files (it may "
        "not until they say yes). Names match "
        "exactly first, then by one unambiguous substring. A goal is not a reminder and "
        "not a task: it is a commitment the machine revisits, so give the stop condition "
        "as something a check can answer."),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": sorted(EFFECTS)},
            # Every act takes one string, so the cluster keeps the shared shape and the
            # handlers do the parsing: a dict here would reach a text tool as text.
            "input": {"type": "string"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "effect_class": "write",
    "timeout": TIMEOUT_SECONDS,
    "action_effects": dict(EFFECTS),
}


def handle(inp):
    """Answer one goals action, or say what this row does not do."""
    data = inp if isinstance(inp, dict) else {"input": inp}
    action = str(data.get("action", "")).strip().lower()
    if action not in EFFECTS:
        return (f"ERROR: unknown goals action {action!r}. Use one of: "
                f"{', '.join(sorted(EFFECTS))}.")
    argument = str(data.get("input") or "").strip()
    import standing_goals
    try:
        return _act(action, argument, standing_goals.default_store())
    except standing_goals.StandingGoalsError as exc:
        return f"ERROR: {exc}"
    except ValueError as exc:
        return f"ERROR: {exc}"


def _act(action, argument, store):
    if action == "list":
        return _listing(store)
    if action == "show":
        return _detail(store.get_goal(_find(store, argument)["id"]))
    if action == "add":
        return _add(store, argument)
    goal = _find(store, argument)
    if action == "consent":
        return _consent(store, goal)
    if action == "pause":
        store.pause_goal(goal["id"])
        return f"paused '{goal['name']}'. The heartbeat will skip it until you resume it."
    if action == "resume":
        store.resume_goal(goal["id"])
        return (f"resumed '{goal['name']}'. It is due on the next heartbeat and its "
                "stall count starts over.")
    if action == "done":
        store.complete_goal(goal["id"], note="closed by hand")
        return f"closed '{goal['name']}'. Nothing more will be checked for it."
    store.delete_goal(goal["id"])
    return f"deleted '{goal['name']}' and its notes. This one is not recoverable."


def _consent(store, goal):
    """Ask the person at the machine to lift one goal's ban on modifying anything.

    The listener is checked before the dialog opens, not after: `request_action_approval`
    blocks to its timeout and answers false on a timeout, so an ask that nobody is there to
    see is indistinguishable from an operator who read it and refused. Silently reporting that
    as "not approved" would be a lie about what a permission means, so this row declines the
    question outright.
    """
    import kali_bus
    if not kali_bus.is_attached():
        return ("no approval listener: nothing can be granted while no window is open to be "
                f"asked. Open Kestrel and use the consent checkbox for '{goal['name']}', or "
                "run the goal from a turn you are watching.")
    if not kali_bus.request_action_approval(
            f'Let goal "{goal["name"]}" modify files',
            [["goals", "consent", goal["id"]]], kind="goals"):
        return (f"not approved: '{goal['name']}' still touches nothing outside its own "
                "records.")
    store.set_write_consent(goal["id"], True, via="human")
    return (f"approved: '{goal['name']}' may modify files. Revoke it from Settings > Goals, "
            "and note that a pass only writes while a window is listening to be told no.")


def _add(store, argument):
    import standing_goals
    parts = [part.strip() for part in argument.split("|")]
    name = parts[0] if parts else ""
    if not name:
        return ("ERROR: add needs 'name | body | stop condition'. The name alone is "
                "enough; a stop condition is what lets a check close the goal itself.")
    body = parts[1] if len(parts) > 1 else ""
    stop = parts[2] if len(parts) > 2 else ""
    goal = store.add_goal(name, body, stop_condition=stop)
    job = standing_goals.ensure_heartbeat_job()
    return _bounded("\n".join([
        f"added goal '{goal['name']}' [armed].",
        f"budget: {goal['budget']['max_steps']} steps, "
        f"{goal['budget']['max_checks']} checks, every "
        f"{goal['budget']['interval_minutes']} min.",
        f"heartbeat: {job}.",
        f"stop condition: {goal['stop_condition'] or '(none: it stops on budget)'}",
    ]))


def _listing(store):
    goals = store.list_goals()
    if not goals:
        return ("no standing goals. add one with "
                "\"name | what it means to be done | how to tell\".")
    rows = [_row(goal) for goal in goals]
    return _bounded("\n".join([f"{len(goals)} standing goal(s):"] + rows))


def _progress(goal):
    spent, budget = goal["spent"], goal["budget"]
    return (f"{spent['steps']}/{budget['max_steps']} steps, "
            f"{spent['checks']}/{budget['max_checks']} checks, "
            f"~{spent['est_tokens']}/{budget['max_tokens']} est tokens")


def _row(goal):
    return (f"- {goal['name']} [{goal['status']}] {_progress(goal)}, "
            f"next: {_when(goal)}")


def _detail(goal):
    lines = [
        f"'{goal['name']}' [{goal['status']}]",
        f"id: {goal['id']}",
        f"body: {goal['body'] or '(none)'}",
        f"stop condition: {goal['stop_condition'] or '(none: stops on budget)'}",
        # Readable before it is grantable: a per-goal permission the operator cannot see
        # is a permission they cannot audit, and `list` is how they check what they said yes to.
        f"write consent: {'yes' if goal['allow_writes'] else 'no'}",
        f"budget: {_progress(goal)}",
        f"task reference: {goal['task_id'] or '(none)'}",
        f"stalled checks: {goal['stall']}",
        f"created: {goal['created_at']}",
    ]
    notes = goal["notes"] or ["(no notes yet)"]
    lines.append("notes (newest first):")
    lines.extend(f"  - {note}" for note in notes)
    return _bounded("\n".join(lines))


def _when(goal):
    if goal["status"] != "armed":
        return "not scheduled"
    raw = goal.get("next_check_at")
    if not raw:
        return "due now"
    try:
        import datetime
        moment = datetime.datetime.fromisoformat(raw).astimezone()
    except (TypeError, ValueError):
        return "unknown"
    return moment.strftime("%H:%M %d %b")


def _find(store, text):
    goals = store.list_goals()
    if not text:
        raise ValueError("name the goal. goals[list] shows what is there.")
    wanted = text.lower()
    exact = [goal for goal in goals if goal["name"].lower() == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = [goal for goal in goals if wanted in goal["name"].lower()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise ValueError(f"no standing goal matches {text!r}; goals[list] shows them all")
    names = ", ".join(goal["name"] for goal in partial[:4])
    raise ValueError(f"{text!r} matches {len(partial)} goals; name one ({names})")


def _bounded(text):
    if len(text) <= MAX_TOOL_CHARS:
        return text
    return text[:MAX_TOOL_CHARS].rstrip() + "\n… (truncated)"
