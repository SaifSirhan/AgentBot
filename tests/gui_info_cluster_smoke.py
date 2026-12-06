"""Manual smoke for the `info` cluster (roadmap Phase 1 step 8 gate).

Run directly: python tests/gui_info_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.

Drives all five acts through the real dispatcher, the real group gates, the real
step-line renderer, the real verification adapter and the real handlers. The two
machine acts are checked against values this file computes independently
(`psutil.virtual_memory().total`, `os.cpu_count()`, `_MODEL_CATALOG`), because a
handler that returned a canned paragraph would still look like an answer. The
three text acts are *structural* by default: the library boundary underneath each
handler is replaced by a recorder, which proves dispatcher -> alias -> handler ->
library argument without depending on a network. Each of the three is then also
attempted for real, and a real attempt that fails on the network is reported as
LIVE-SKIPPED with its error, never as a pass.

Nothing here reaches a provider. The three paid boundaries are stubbed with
recorders — including `_autonomous_native_reply`, which a refused claim still
reaches when the turn loop decides to answer on its own — and the native transport
raises on contact, so a leg that accidentally dials the model fails loudly instead
of spending money.

The two couplings this collapse could have broken quietly are pinned as live
effects: the `GROUP_SAFE_ACTIONS` row, because three of the five acts were group-safe
by name before the collapse and two were not, so a cluster that joined the allowlist
without the row would *widen* group permissions; the alias-before-table ordering
inside that gate, which is what keeps a retired `hardware_scan` refused under the
cluster's act-quoted text instead of allowed under its own name; and the
default-substitution behaviour that `INFO_ACTIONS` documents ("all three text acts
already answer a blank meaningfully"), which is the argument for shipping no input
floors and is therefore tested rather than commented.

No `DOMAIN_ACTION_EVIDENCE` row is added here, and that is the difference from
`security_lab`: every act here is read-only, so the verifier's generic read fallback
covers all five and the collapse adds no evidence surface to carry by identity.
"""
import os
import re
import sys
import time
import unittest  # noqa: F401  (kept for parity with the other smokes' imports)
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import prompt_router  # noqa: E402
import psutil  # noqa: E402
import verification_adapter as va  # noqa: E402
from tool_registry import batch_execution_mode  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()

CLUSTER = "info"
RETIRED = ("weather", "air_quality", "news", "hardware_scan", "recommend_models")
ACTS = ("weather", "air_quality", "news", "hardware", "models")

results = []
skips = []
notes = []
provider_hits = []
transport_hits = []
library_calls = []
code = 1


def pump(times=10, pause=0.01):
    for _ in range(times):
        app.processEvents()
        time.sleep(pause)


pump(30)
assert w.isVisible(), "window never showed"


def check(label, got, want):
    ok = got == want
    results.append((label, ok, got))
    print("%-52s %s  got=%r" % (label, "PASS" if ok else "FAIL", got))


def live(label, predicate, detail):
    """A network leg: PASS/FAIL only when the call actually went out."""
    if detail is None:
        skips.append(label)
        print("%-52s LIVE-SKIPPED  (network unavailable)" % label)
        return
    ok = predicate(detail)
    results.append((label, ok, detail[:120]))
    print("%-52s %s  got=%r" % (label, "PASS" if ok else "FAIL", detail[:120]))


def call(action, text=None):
    payload = {"tool": CLUSTER, "action": action}
    if text is not None:
        payload["input"] = text
    return payload


def retired(name, text=None):
    payload = {"tool": name, "input": text if text is not None else ""}
    return payload


# --- recorders at the library boundary, so structure is testable without a network --
def _rec_weather(place):
    library_calls.append(("get_weather", place))
    return f"STUB WEATHER for {place!r}: 31C, partly cloudy"


def _rec_air(location):
    library_calls.append(("get_air_quality", location))
    return f"STUB AQI for {location!r}: 62 (moderate)"


def _rec_news(topic, count=5):
    library_calls.append(("get_news", topic, count))
    return f"STUB NEWS {topic!r} x{count}"


real_weather_fn = agent.weather_news.get_weather
real_air_fn = agent.air_quality_tool.get_air_quality
real_news_fn = agent.weather_news.get_news
real_llm = agent.ask_llm_direct
real_native = agent._autonomous_native_reply
real_transport = agent._call_deepseek_native
real_group_mode = agent.GROUP_MODE


def _stub_llm(prompt):
    provider_hits.append(("ask_llm_direct", prompt))
    return "stubbed"


def _stub_native(messages):
    provider_hits.append(("autonomous", len(messages)))
    return "DONE"


def _no_transport(*a, **k):
    transport_hits.append(a)
    raise AssertionError("an info smoke leg reached the provider transport")


agent.weather_news.get_weather = _rec_weather
agent.air_quality_tool.get_air_quality = _rec_air
agent.weather_news.get_news = _rec_news
agent.ask_llm_direct = _stub_llm
agent._autonomous_native_reply = _stub_native
agent._call_deepseek_native = _no_transport


def drive(request, action, timeout=120):
    """One real turn whose planner is scripted to the given action."""
    seen = {"n": 0}
    final = {"tool": "done", "input": "smoke finished"}

    def scripted(user_request, context, max_retries=2):
        seen["n"] += 1
        return (action, None) if seen["n"] == 1 else (final, None)

    assert not prompt_router.requires_react_loop(request), (
        f"{request!r} routes to the autonomous loop, not this turn")
    real_planner = agent.get_valid_action
    agent.get_valid_action = scripted
    try:
        w._start_agent_turn(request, persist_history=False)
        deadline = time.time() + timeout
        while w._processing and time.time() < deadline:
            pump(5)
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    steps = list(w._live_steps)
    print(f"\n--- {request}")
    for line in steps:
        print("   ", line[:170])
    return steps


def heads(steps):
    return [line.split(" -> ")[0][len("Action: "):]
            for line in steps if line.startswith("Action: ")]


def volatile(text):
    """Blank out the live RAM utilisation so two reports can be compared."""
    return re.sub(r" \(\d+(?:\.\d+)?% used\)", "", text)


try:
    # 1. The two machine acts need no network, so they are checked against numbers
    #    this file computes itself. A handler wired to the wrong function would
    #    still return a hardware-shaped paragraph.
    want_ram = round(psutil.virtual_memory().total / 1e9, 1)
    want_cores = os.cpu_count()
    scan = agent.execute_tool(call("hardware"))
    check("hardware_reports_the_real_ram", f"RAM: {want_ram} GB" in scan, True)
    check("hardware_reports_the_real_core_count",
          f"CPU cores: {want_cores}" in scan, True)
    check("hardware_starts_with_its_own_header", scan.startswith("Hardware scan:"), True)

    # 2. The retired spelling reaches the same handler and returns the same report.
    #    Compared with the utilisation figure stripped: the first version of this leg
    #    assumed the two machine acts were deterministic because neither touches the
    #    network, and the run disproved it -- `hardware_scan` prints psutil's live
    #    "81.9% used", which moves between two calls seconds apart.
    scan_old = agent.execute_tool(retired("hardware_scan"))
    check("retired_hardware_scan_is_the_same_report", volatile(scan_old), volatile(scan))
    # An argument-free act still receives the alias-normalized envelope, and the
    # table's `takes_text=False` column is what keeps the handler from raising.
    noisy = agent.execute_tool({"tool": CLUSTER, "action": "hardware",
                                "input": "ignore me"})
    check("hardware_ignores_stray_input", volatile(noisy), volatile(scan))

    rec = agent.execute_tool(call("models"))
    rec_old = agent.execute_tool(retired("recommend_models"))
    check("models_reports_the_same_ram_figure", f"{want_ram} GB RAM" in rec, True)
    check("retired_recommend_models_is_the_same_bytes", rec_old, rec)
    named = [line.strip()[2:].split("  [")[0] for line in rec.splitlines()
             if line.startswith("  - ")]
    catalog = {row[0] for row in agent._MODEL_CATALOG}
    check("models_lists_at_least_one_recommendation", bool(named), True)
    check("every_recommended_name_is_in_the_catalog",
          sorted(set(named) - catalog), [])
    check("recommendations_are_unique", len(named), len(set(named)))

    # 3. Blank input is a real behaviour, not a refusal. INFO_ACTIONS ships no
    #    minimum-length floors because these three handlers already answer a blank
    #    meaningfully; the recorders show what they substitute.
    library_calls.clear()
    agent.execute_tool(call("air_quality", "   "))
    check("blank_air_quality_defaults_to_a_city",
          library_calls[-1], ("get_air_quality", "Shah Alam"))
    library_calls.clear()
    agent.execute_tool(call("news", ""))
    check("blank_news_defaults_to_world_five",
          library_calls[-1], ("get_news", "world", 5))
    library_calls.clear()
    out = agent.execute_tool(call("news", "tech|3"))
    check("news_parses_topic_and_count", library_calls[-1], ("get_news", "tech", 3))
    check("news_output_carries_the_stub", out.startswith("STUB NEWS"), True)
    library_calls.clear()
    agent.execute_tool(call("weather", "Tokyo"))
    check("weather_passes_the_place_through",
          library_calls[-1], ("get_weather", "Tokyo"))

    # 4. Every retired spelling arrives at its own handler through ALIASES, and the
    #    argument-free ones are called with nothing.
    per_name = {}
    forwarded = {}
    for name, want in (("weather", "STUB WEATHER"), ("air_quality", "STUB AQI"),
                       ("news", "STUB NEWS"), ("hardware_scan", "Hardware scan:"),
                       ("recommend_models", "Hardware:")):
        library_calls.clear()
        text = agent.execute_tool(retired(name, "Putrajaya"))
        per_name[name] = text.startswith(want)
        forwarded[name] = list(library_calls)
    check("each_retired_name_reaches_its_handler",
          sorted(per_name), sorted([n for n, ok in per_name.items() if ok]))
    # Read off the recorder list for this name, not the shared log: the last
    # iteration is `recommend_models`, which reaches no library at all.
    check("retired_weather_forwards_its_argument", forwarded["weather"],
          [("get_weather", "Putrajaya")])
    check("retired_air_quality_forwards_its_argument", forwarded["air_quality"],
          [("get_air_quality", "Putrajaya")])

    # 5. An unknown act is refused before any handler runs. Through the dispatcher the
    #    refusal comes from the ToolSpec's own enum (`tool_registry.py:336` raises, and
    #    `execute_tool` answers `ERROR: Invalid input for <tool>. Expected <schema>`),
    #    not from `info_tool`'s sentence -- the schema sees the act first. The handler's
    #    message is proven separately by calling it directly, which is the path an alias
    #    resolution or a hand-built envelope can still reach.
    library_calls.clear()
    bad = agent.execute_tool(call("horoscope", "today"))
    check("unknown_act_is_refused_by_the_schema",
          bad.startswith("ERROR: Invalid input for info."), True)
    check("schema_refusal_lists_every_act",
          sorted(a for a in ACTS if a in bad), sorted(ACTS))
    check("refusal_ran_no_handler", library_calls, [])
    direct = agent.info_tool({"action": "horoscope", "input": "today"})
    check("the_handler_refuses_an_unknown_act_too",
          direct.startswith("ERROR: unknown info action"), True)
    check("handler_refusal_lists_every_act",
          sorted(a for a in ACTS if a in direct), sorted(ACTS))
    bare = agent.execute_tool({"tool": CLUSTER, "input": "weather"})
    check("bare_cluster_without_action_is_refused",
          bare.startswith("ERROR: Invalid input for info."), True)

    # 6. Group gate. Three acts were group-safe by name before the collapse and two
    #    were not, so the cluster is safe only for the three reads.
    agent.GROUP_MODE = True
    group_out = {}
    for act in ACTS:
        library_calls.clear()
        text = agent.execute_tool(call(act, "Tokyo"))
        group_out[act] = (text.startswith("ERROR: Tool 'info["), list(library_calls))
    check("group_allows_the_three_reads",
          [a for a in ACTS if not group_out[a][0]], ["weather", "air_quality", "news"])
    check("group_refuses_the_two_machine_acts",
          [a for a in ACTS if group_out[a][0]], ["hardware", "models"])
    check("group_refusal_names_the_act",
          group_out["hardware"][0] and "info[hardware]" in
          agent.execute_tool(call("hardware", "")), True)
    check("group_refusal_ran_no_handler", group_out["hardware"][1], [])
    retired_group = agent.execute_tool(retired("hardware_scan"))
    check("group_refuses_a_retired_spelling_too",
          retired_group.startswith("ERROR: Tool 'info[hardware]'"), True)
    check("cluster_is_group_allowlisted", CLUSTER in agent.SAFE_GROUP_TOOLS, True)
    check("safe_row_lists_only_the_reads",
          sorted(agent.GROUP_SAFE_ACTIONS[CLUSTER]), ["air_quality", "news", "weather"])
    agent.GROUP_MODE = False

    # 7. The verifier: five read acts, one spec, no drift between spellings. The
    #    honest statement of what this changed is in §14 item 57's class: before the
    #    collapse `hardware_scan` and `recommend_models` had no spec and no read row,
    #    so `_actions_for` returned an empty set and a hardware claim could not be
    #    evidenced at all. Declaring the act makes it verifiable, which is a loosening.
    check("effect_class_per_act",
          {a: agent.TOOL_REGISTRY.get(CLUSTER).action_effects[a] for a in ACTS},
          {a: "read_only" for a in ACTS})
    check("worst_act_classes_the_cluster",
          agent.TOOL_REGISTRY.get(CLUSTER).effect_class, "read_only")
    check("every_act_is_read_only_to_the_verifier",
          [va.tool_is_read_only(CLUSTER, call(a, "Tokyo")) for a in ACTS],
          [True] * 5)
    drift = []
    for act, old in (("weather", "weather"), ("air_quality", "air_quality"),
                     ("news", "news"), ("hardware", "hardware_scan"),
                     ("models", "recommend_models")):
        if sorted(va._actions_for(CLUSTER, call(act, "Tokyo"))) != sorted(
                va._actions_for(old, {"input": "Tokyo"})):
            drift.append(act)
    check("no_verifier_drift_between_spellings", drift, [])
    check("machine_acts_now_evidence_a_read",
          sorted(va._actions_for(CLUSTER, call("hardware"))),
          sorted(va._actions_for(CLUSTER, call("weather", "Tokyo"))))
    check("cluster_declares_no_write_act",
          [a for a, e in agent.INFO_ACTION_EFFECTS.items() if e != "read_only"], [])
    check("no_domain_action_evidence_row_exists_to_carry",
          [(CLUSTER, a) for a in ACTS if (CLUSTER, a) in va.DOMAIN_ACTION_EVIDENCE], [])

    # 8. Batch mode: every act is a read, so no pair may be forced sequential --
    #    and a retired spelling must be classified by its resolved act, not treated
    #    as an unknown tool.
    modes = {}
    for label, items in (
            ("two_weather", [call("weather", "Tokyo"), call("weather", "Melaka")]),
            ("weather_and_hardware", [call("weather", "Tokyo"), call("hardware")]),
            ("retired_pair", [retired("weather", "Tokyo"),
                              retired("hardware_scan")])):
        mode, rejection = batch_execution_mode(items, agent.TOOL_REGISTRY)
        modes[label] = (mode, rejection)
    check("read_only_pairs_run_parallel",
          [v[0] for v in modes.values()], ["parallel", "parallel", "parallel"])
    check("no_read_pair_is_rejected", [v[1] for v in modes.values()],
          [None, None, None])

    # 9. The catalog: cluster advertised, five members not, and the tokens the
    #    retired spellings carried for free still reach the cluster.
    advertised = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
    check("cluster_is_advertised", CLUSTER in advertised, True)
    check("retired_names_are_not_advertised",
          [n for n in RETIRED if n in advertised], [])
    import prompt_catalog as pc
    built = {t.name: t for t in pc.build_tools(frozenset(agent.VALID_TOOLS))}
    check("cluster_is_in_the_built_catalog", CLUSTER in built, True)
    tokens = set(built[CLUSTER].keywords)
    check("the_free_name_tokens_are_replaced",
          sorted(t for t in ("info", "weather", "air", "quality", "hardware",
                             "models", "forecast", "headlines", "aqi", "gpu",
                             "vram", "ram", "cpu") if t not in tokens), [])
    check("no_member_survives_as_a_description_row",
          [n for n in RETIRED if n in getattr(pc, "DESCRIPTIONS", {})], [])
    check("explicit_mention_still_routes",
          CLUSTER in prompt_router.explicitly_requested_tool_names(
              "use info to check the weather", agent.VALID_TOOLS), True)
    # The retired names stay in `VALID_TOOLS` so their aliases keep dispatching, which
    # means an explicit mention of one names the *retired* tool, not the cluster: the
    # router matches names, and the alias table is what turns the call into `info`. That
    # asymmetry is a reach finding, recorded rather than wished away (see §9.21).
    retired_mention = prompt_router.explicitly_requested_tool_names(
        "use weather to get tokyo", agent.VALID_TOOLS)
    check("a_retired_mention_names_the_retired_tool", "weather" in retired_mention, True)
    check("a_retired_mention_does_not_name_the_cluster",
          CLUSTER in retired_mention, False)

    # 10. Live network legs. The recorders are removed first, because a leg that
    #     never leaves the process cannot show the internet works. An unreachable
    #     network is reported as a skip with its own count, so the pair cannot read
    #     as a pass.
    agent.weather_news.get_weather = real_weather_fn
    agent.air_quality_tool.get_air_quality = real_air_fn
    agent.weather_news.get_news = real_news_fn
    for label, payload, predicate in (
            ("live_weather_names_a_place", call("weather", "Tokyo"),
             lambda t: not t.startswith("ERROR:") and len(t) > 12),
            ("live_air_quality_returns_an_index", call("air_quality", "Shah Alam"),
             lambda t: not t.startswith("ERROR:") and any(c.isdigit() for c in t)),
            ("live_news_returns_headlines", call("news", "world|3"),
             lambda t: not t.startswith("ERROR:") and len(t) > 20)):
        try:
            text = agent.execute_tool(payload)
        except Exception as exc:  # a raised network error is still "unavailable"
            text = f"ERROR: {type(exc).__name__}: {exc}"
        if text.startswith("ERROR:") or "unavailable" in text.lower():
            skips.append(label)
            print(f"{label:52s} LIVE-SKIPPED  {text[:70]!r}")
        else:
            live(label, lambda t, p=predicate: p(t), text)

    # 10b. The one thing a "not an ERROR and long enough" predicate cannot see: the
    #      upstream geocoder answers a different place than the one asked for. This leg
    #      sits *inside* the live window above, because the recorders are re-installed
    #      the moment it closes and a probe run against a recorder returns the stub
    #      word for the city asked for, which passes "does the answer name the city"
    #      without leaving the process. Reported as a finding, not a gate: the behaviour
    #      is in `weather_news.get_weather`, predates the collapse, and a rename commit
    #      must not be blocked by it. Measured on this tree: `Tokyo` answers
    #      "Shikinejima, Japan" and `Osaka` answers "Mei Tian, Japan", while `Berlin` and
    #      `Shah Alam` are correct. §14 records it as inherited.
    echo = agent.execute_tool(call("weather", "Tokyo"))
    if echo.startswith("ERROR:"):
        skips.append("weather_names_the_requested_place")
        print(f"{'weather_names_the_requested_place':52s} LIVE-SKIPPED  {echo[:60]!r}")
    else:
        first = echo.splitlines()[0][:60]
        ok = "Tokyo" in echo
        notes.append(("weather_names_the_requested_place", ok, first))
        print("%-52s %s  got=%r" % ("weather_names_the_requested_place",
                                    "PASS" if ok else "INHERITED", first))
    agent.weather_news.get_weather = _rec_weather
    agent.air_quality_tool.get_air_quality = _rec_air
    agent.weather_news.get_news = _rec_news
    for request, action, want in (
            ("what is the weather in Tokyo",
             {"tool": CLUSTER, "action": "weather", "input": "Tokyo"},
             f"{CLUSTER}[weather]("),
            ("what is the weather in Osaka",
             {"tool": "weather", "input": "Osaka"}, "weather[weather](")):
        library_calls.clear()
        try:
            steps = drive(request, action)
        except AssertionError as exc:
            # A routing premise that fails is a finding about this request, not a
            # reason to lose the remaining legs and the summary line.
            results.append((f"turn_runs_{want.strip('(')}", False, str(exc)[:120]))
            print(f"turn_runs_{want.strip('('):14s} FAIL  {exc}")
            continue
        # Matched against the whole head, not a prefix ending in "(": the renderer
        # writes `info[weather](Tokyo) -> Result: ...`, so the argument follows the
        # paren and an endswith filter selects nothing.
        rendered = " ".join(heads(steps))
        check(f"turn_head_renders_{want.strip('(')}", want in rendered, True)
        check(f"turn_hit_the_library_{want.strip('(')}",
              library_calls and library_calls[-1][0] == "get_weather", True)

    # 12. No provider was dialled and the transport floor is still installed, so a
    #     leg that swapped it out cannot hide.
    check("paid_boundaries_never_ran", provider_hits, [])
    check("provider_transport_never_ran", transport_hits, [])
    check("transport_floor_held_to_the_end",
          agent._call_deepseek_native is _no_transport, True)

    failed = [label for label, ok, _ in results if not ok]
    noted = [label for label, ok, _ in notes if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed"
          + (f", {len(skips)} live-skipped" if skips else ", no live skips")
          + (f", {len(noted)} inherited" if noted else ""))
    for label in failed:
        got = next(g for l, o, g in results if l == label)
        print("  FAILED:", label, "got=", repr(got)[:200])
    for label in noted:
        got = next(g for l, o, g in notes if l == label)
        print("  INHERITED (not gated, §14):", label, "got=", repr(got)[:200])
    for label in skips:
        print("  LIVE-SKIPPED:", label)
    code = 0 if not failed else 1
finally:
    agent.weather_news.get_weather = real_weather_fn
    agent.air_quality_tool.get_air_quality = real_air_fn
    agent.weather_news.get_news = real_news_fn
    agent.ask_llm_direct = real_llm
    agent._autonomous_native_reply = real_native
    agent._call_deepseek_native = real_transport
    agent.GROUP_MODE = real_group_mode
    print("\nrecorders restored:",
          agent.weather_news.get_weather is real_weather_fn
          and agent.air_quality_tool.get_air_quality is real_air_fn
          and agent.weather_news.get_news is real_news_fn
          and agent.ask_llm_direct is real_llm
          and agent._autonomous_native_reply is real_native
          and agent._call_deepseek_native is real_transport
          and agent.GROUP_MODE is real_group_mode)
    print("provider-side counters: llm_direct=%d autonomous=%d transport=%d"
          % (len([h for h in provider_hits if h[0] == "ask_llm_direct"]),
             len([h for h in provider_hits if h[0] == "autonomous"]),
             len(transport_hits)))

sys.exit(code)
