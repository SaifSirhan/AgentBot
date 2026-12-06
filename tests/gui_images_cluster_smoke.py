"""Manual GUI smoke for the `images` cluster (roadmap Phase 1 step 6 gate).

Drives all four acts through the real dispatcher, the real group gates, the real
step-line renderer and the real verification adapter, and reads the outcome off the
effects rather than off the handler's sentence: `generate` is confirmed by the file
that appears on disk with the exact bytes it was handed, `reply_gif` and `send_gif`
by which send function the wrapper reached and with what argument, `describe` by the
body the vision call carried. A handler that lies about its own work fails those legs.

Nothing here reaches the network or a provider. `agent.requests` is replaced with a
recording shim for this module only, so a stub miss surfaces as a recorded call to an
unexpected host instead of a silent live fetch; `ask_llm_direct` and the autonomous
reply record their hits so leg 14 can assert zero, and the native transport raises.
`DEEPSEEK_API_KEY` is swapped for a literal inside this process so no credential is
read or sent, and a config proxy answers an empty string for `POLLINATIONS_API_KEY`
because `generate_image` appends that token to the URL it builds; the canned 1x1 PNG
means the byte-for-byte file check is real without a download.

Two couplings this collapse could have broken quietly are pinned as live effects, not
as unit assertions: the group gate resolves the alias before it consults
`SAFE_GROUP_TOOLS`, and `telegram_bridge._extract_generated_images` reads the step
line the GUI actually logged. The extractor legs below run against real
`w._live_steps` lines in all three shapes: cluster head, retired head, and the
pre-collapse bare head.

Run directly: python tests/gui_images_cluster_smoke.py
Not named test_*.py so unittest discovery does not import it.
"""
import base64
import json
import os
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(r"C:\Users\USER\AgentBot")
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import gif_tool  # noqa: E402
import prompt_router  # noqa: E402
import telegram_bridge  # noqa: E402
import telegram_user  # noqa: E402
import verification_adapter as va  # noqa: E402

app = QApplication([])
w = g.AgentWindow()
w.show()

WORK = Path(tempfile.mkdtemp(prefix="kestrel_images_smoke_"))
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAF"
    "AAH/q842iQAAAABJRU5ErkJggg==")
VISION_LINE = "A one pixel magenta square on a white field."
GIPHY_URL = "https://media.giphy.com/media/SMOKE01/giphy.gif"
SENTINEL = "KESTREL IMAGES SMOKE 9E31"
results = []
planner_calls = []
net = []
net_seen = []
sends = []
bodies = []
provider_hits = []
transport_hits = []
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


def call(action, text=None):
    payload = {"tool": "images", "action": action}
    if text is not None:
        payload["input"] = text
    return payload


def retired(name, text):
    return {"tool": name, "input": text}


class _Resp:
    def __init__(self, status=200, content=b"", payload=None):
        self.status_code = status
        self.content = content
        self._payload = payload or {}
        self.text = "" if payload is None else json.dumps(payload)

    def json(self):
        return self._payload


class _RequestsShim:
    """Stands in for `requests` inside agent.py so no leg leaves the machine."""

    @staticmethod
    def get(url, **kw):
        net.append(("get", url))
        net_seen.append(url)
        return _Resp(200, content=PNG)

    @staticmethod
    def post(url, **kw):
        net.append(("post", url))
        net_seen.append(url)
        bodies.append(kw.get("json"))
        return _Resp(200, payload={"choices": [
            {"message": {"content": VISION_LINE}, "finish_reason": "stop"}]})


class _CfgShim:
    """Delegates every config read except the Pollinations key.

    `generate_image` appends `&token=…` to the URL it builds when a key is
    configured (agent.py:5631-5638), and leg 1 asserts the exact URL. Without this the
    leg would both fail on a configured machine and print the key it smuggled there.
    """

    def __getattr__(self, name):
        return getattr(real_cfg, name)

    def get(self, key, default=None):
        if key == "POLLINATIONS_API_KEY":
            return ""
        return real_cfg.get(key, default)


real_requests = agent.requests
real_downloads = agent.get_downloads_path
real_key = agent.DEEPSEEK_API_KEY
real_cfg = agent._cfg
real_pkey = os.environ.pop("POLLINATIONS_API_KEY", None)
real_pick = agent._pick_library_gif
real_emotion = gif_tool.get_gif_for_emotion
real_search = gif_tool.search_gif
real_send_anim = telegram_bridge.send_animation_to_current_chat
real_send_local = telegram_bridge.send_local_animation
real_user_gif = telegram_user.send_gif_tool
real_user_local = telegram_user.send_local_gif_tool
real_llm = agent.ask_llm_direct
real_native = agent._autonomous_native_reply
real_transport = agent._call_deepseek_native
real_group_mode = agent.GROUP_MODE

agent.requests = _RequestsShim
agent.get_downloads_path = lambda: str(WORK)
agent.DEEPSEEK_API_KEY = "smoke-not-a-key"
agent._cfg = _CfgShim()
agent._pick_library_gif = lambda query: None
gif_tool.get_gif_for_emotion = lambda query: GIPHY_URL
gif_tool.search_gif = lambda query: GIPHY_URL
telegram_bridge.send_animation_to_current_chat = (
    lambda url, caption="": sends.append(("current_chat", url)) or "GIF sent")
telegram_bridge.send_local_animation = (
    lambda path: sends.append(("local_animation", str(path))) or "chat 1")
telegram_user.send_gif_tool = (
    lambda text: sends.append(("user_gif", text)) or "GIF sent to contact")
telegram_user.send_local_gif_tool = (
    lambda text: sends.append(("user_local", text)) or "GIF sent from library")


def _stub_llm(prompt):
    provider_hits.append(("ask_llm_direct", prompt))
    return "stubbed"


def _stub_native(messages):
    provider_hits.append(("autonomous", len(messages)))
    return "DONE"


def _no_transport(*args, **kwargs):
    transport_hits.append(args)
    raise AssertionError("an images smoke leg reached the provider transport")


agent.ask_llm_direct = _stub_llm
agent._autonomous_native_reply = _stub_native
agent._call_deepseek_native = _no_transport


def drive(request, action, timeout=120, finish=None):
    seen = {"n": 0}
    final = finish or {"tool": "done", "input": "smoke finished"}

    def scripted(user_request, context, max_retries=2):
        seen["n"] += 1
        if seen["n"] == 1:
            return action, None
        return final, None

    assert not prompt_router.requires_react_loop(request), (
        f"{request!r} routes to the autonomous loop, not this turn")
    real_planner = agent.get_valid_action
    agent.get_valid_action = scripted
    try:
        w._start_agent_turn(request, persist_history=False)
        deadline = time.time() + timeout
        last = 0.0
        while w._processing and time.time() < deadline:
            pump(5)
            if time.time() - last > 10:
                last = time.time()
                print(f"    ...still processing: planner_calls={seen['n']} "
                      f"steps={len(w._live_steps)}")
    finally:
        agent.get_valid_action = real_planner
    assert not w._processing, f"turn did not finish: {request}"
    assert seen["n"] >= 1, "the loop never asked for an action"
    planner_calls.append(seen["n"])
    steps = list(w._live_steps)
    print(f"\n--- {request} ({action and action.get('action')})")
    for line in steps:
        print("   ", line[:170])
    return steps


def step_line(steps, head):
    lines = [line for line in steps if line.startswith(f"Action: {head}(")]
    return lines[0].split("Result:", 1)[-1].strip() if len(lines) == 1 else None


def heads(steps):
    """The `Action: ` prefixes removed, so a caller compares the head itself."""
    return [line.split(" -> ")[0][len("Action: "):]
            for line in steps if line.startswith("Action: ")]


def _group_prompt():
    """The plan prompt a group turn actually sees."""
    previous = agent.GROUP_MODE
    agent.GROUP_MODE = True
    try:
        return agent._build_plan_prompt("draw a fox", "") or ""
    finally:
        agent.GROUP_MODE = previous


try:
    # 1. `generate` puts a real file on disk and the GUI logs the cluster head.
    steps = drive("draw a one pixel magenta square for the smoke",
                  call("generate", f"{SENTINEL}|smoke_one.png"))
    path = WORK / "smoke_one.png"
    check("generate_wrote_a_real_file", path.is_file(), True)
    check("generate_wrote_the_exact_bytes",
          path.read_bytes() if path.exists() else None, PNG)
    check("generate_head_is_the_cluster",
          any(h.startswith("images[generate](") for h in heads(steps)), True)
    check("generate_result_reports_the_path",
          step_line(steps, "images[generate]") == f"Image saved: {path}"
          or str(path) in (step_line(steps, "images[generate]") or ""), True)
    check("generate_asked_the_canned_host_once",
          [u for k, u in net if k == "get"],
          ["https://image.pollinations.ai/prompt/"
           + urllib.parse.quote(f"{SENTINEL}|smoke_one.png".split("|")[0])
           + "?width=1024&height=1024&nologo=true"])
    # 2. The bridge's extractor still finds that line. It used to match the bare
    #    prefix `Action: generate_image(`, so a collapsed head fails silently.
    check("extractor_finds_the_cluster_head",
          telegram_bridge._extract_generated_images(steps), [str(path)])

    # 3. The retired spelling runs the same handler and stays extractable.
    steps = drive("draw a second one pixel square, old spelling",
                  retired("generate_image", f"{SENTINEL} two|smoke_two.png"))
    path2 = WORK / "smoke_two.png"
    check("retired_generate_wrote_its_file", path2.is_file(), True)
    check("retired_head_carries_the_action",
          any(h.startswith("generate_image[generate](") for h in heads(steps)), True)
    check("extractor_finds_the_retired_head",
          telegram_bridge._extract_generated_images(steps), [str(path2)])

    # 4. A pre-collapse bare head still extracts, so the reader is not cluster-only.
    legacy = [f"Action: generate_image({SENTINEL}) -> Result: Image saved: {path}"]
    check("extractor_finds_a_bare_pre_collapse_head",
          telegram_bridge._extract_generated_images(legacy), [str(path)])
    check("extractor_ignores_a_describe_head",
          telegram_bridge._extract_generated_images(
              [f"Action: describe_image[describe](x) -> Result: {VISION_LINE}"]), [])
    check("extractor_ignores_a_failed_generate",
          telegram_bridge._extract_generated_images(
              ["Action: images[generate](x) -> Result: ERROR: no prompt"]), [])

    # 5. `describe` reads the file this script just made and asks vision once.
    bodies.clear()
    net.clear()
    out = agent.execute_tool(call("describe", f"{path}|What colour is it?"))
    check("describe_returned_the_vision_line", out, VISION_LINE)
    check("describe_posted_to_the_shim_once",
          [u for k, u in net if k == "post"],
          ["https://api.deepseek.com/v1/chat/completions"])
    body = bodies[0] if bodies else {}
    check("describe_body_named_the_smoke_key",
          body.get("model") == agent.DEEPSEEK_MODEL, True)
    check("describe_body_carried_the_image",
          any(part.get("type") == "image_url"
              for part in body.get("messages", [{}])[0].get("content", [])), True)
    check("describe_body_asked_the_question",
          any(part.get("type") == "text" and "What colour" in part.get("text", "")
              for part in body.get("messages", [{}])[0].get("content", [])), True)
    check("describe_a_missing_file_claims_nothing",
          agent.execute_tool(call("describe", f"{WORK}/nope.png")).startswith(
              "ERROR: file not found"), True)

    # 6. `describe` is read-only through both spellings now that it left
    #    LEGACY_READ_ONLY_TOOLS, and a bare name is not guessed into an act.
    check("describe_is_read_only_cluster",
          va.tool_is_read_only("images", call("describe", "x")), True)
    check("describe_is_read_only_retired",
          va.tool_is_read_only("describe_image", {}), True)
    check("generate_is_not_read_only",
          va.tool_is_read_only("images", call("generate", "x")), False)
    check("send_gif_is_not_read_only",
          va.tool_is_read_only("send_gif", {}), False)

    # 7. Verifier evidence rows travel with the acts under both spellings.
    check("evidence_rows_for_the_three_mutating_acts",
          [sorted(va._actions_for("images", call(act, "x")))
           for act in ("generate", "reply_gif", "send_gif")],
          [["create"], ["send"], ["send"]])
    check("evidence_parity_with_retired_spellings",
          [sorted(va._actions_for("images", call(act, "x"))) ==
           sorted(va._actions_for(old, {"input": "x"}))
           for act, old in (("generate", "generate_image"),
                            ("reply_gif", "reply_with_gif"),
                            ("send_gif", "send_gif"))], [True, True, True])
    # `describe` evidences reading and nothing else: it has no row of its own, so it
    # falls through to the generic `read` verb exactly as `files[read]` does. Expecting
    # an empty list here would have demanded the wrong contract — an act with no verb
    # at all could not support even the observation it actually made.
    check("describe_evidences_reading_only",
          sorted(va._actions_for("images", call("describe", f"{path}|q"))), ["read"])

    # 8. `reply_gif` answers the chat that asked, through the Giphy route.
    sends.clear()
    out = agent.execute_tool(call("reply_gif", "celebration"))
    check("reply_gif_used_the_giphy_route",
          sends, [("current_chat", GIPHY_URL)])
    check("reply_gif_reported_the_send", out, "GIF sent")

    # 9. The library route wins when the group already owns a matching GIF.
    local = WORK / "library_gif.gif"
    local.write_bytes(b"GIF89a" + b"\x00" * 32)
    agent._pick_library_gif = lambda query: str(local)
    sends.clear()
    out = agent.execute_tool(call("reply_gif", "facepalm"))
    check("reply_gif_preferred_the_library",
          sends, [("local_animation", str(local))])
    check("reply_gif_library_route_says_so", "group library" in out, True)
    agent._pick_library_gif = lambda query: None

    # 10. `send_gif` names the contact it was given, as the user.
    sends.clear()
    out = agent.execute_tool(call("send_gif", "Me|confused"))
    check("send_gif_passed_contact_and_url",
          sends, [("user_gif", f"Me|{GIPHY_URL}")])
    check("send_gif_format_without_a_contact_is_refused",
          agent.execute_tool(call("send_gif", "onlyonepart")),
          "ERROR: format is 'contact|search_term'")
    sends.clear()
    agent._pick_library_gif = lambda query: str(local)
    agent.execute_tool(retired("send_gif", "Me|facepalm"))
    check("send_gif_library_route_reaches_the_user_sender",
          sends[0][0], "user_local")
    agent._pick_library_gif = lambda query: None

    # 11. The owner gate still runs inside the cluster: a non-owner turn must not
    #     spend a Giphy lookup or touch the account.
    telegram_bridge.set_current_sender(999, False)
    sends.clear()
    net.clear()
    out = agent.execute_tool(call("reply_gif", "celebration"))
    check("owner_gate_refuses_reply_gif", out.startswith("ERROR:") and "owner" in out.lower(), True)
    check("owner_gate_sent_nothing", sends, [])
    check("owner_gate_asked_no_network", net, [])
    out = agent.execute_tool(call("send_gif", "Me|confused"))
    check("owner_gate_refuses_send_gif", out.startswith("ERROR:") and "owner" in out.lower(), True)
    telegram_bridge.set_current_sender(1, True)

    # 12. Group gate, through the real dispatcher: `generate` stays allowed under
    #     both spellings; the other three acts and the bare cluster are refused.
    agent.GROUP_MODE = True
    ok = agent.execute_tool(call("generate", f"group {SENTINEL}|smoke_group.png"))
    check("group_allows_generate_cluster", ok.startswith("Image saved:"), True)
    ok = agent.execute_tool(retired("generate_image", f"group {SENTINEL}|smoke_group2.png"))
    check("group_allows_generate_retired", ok.startswith("Image saved:"), True)
    for act, spelling in (("describe", call("describe", f"{path}|q")),
                          ("reply_gif", call("reply_gif", "celebration")),
                          ("send_gif", call("send_gif", "Me|confused"))):
        out = agent.execute_tool(spelling)
        check(f"group_refuses_{act}",
              out.startswith(f"ERROR: Tool 'images[{act}]' is disabled in group chats."),
              True)
    out = agent.execute_tool({"tool": "images", "input": "a fox"})
    check("group_refuses_the_bare_cluster",
          out.startswith("ERROR: Tool 'images' is disabled in group chats."), True)
    out = agent.execute_tool(retired("describe_image", f"{path}|q"))
    check("group_refuses_a_retired_read_spelling",
          out.startswith("ERROR: Tool 'images[describe]' is disabled in group chats."),
          True)
    agent.GROUP_MODE = False

    # 13. The names the prompt now offers, and the ones it no longer does.
    advertised = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
    check("cluster_is_advertised", "images" in advertised, True)
    check("retired_names_are_not_advertised",
          [n for n in ("generate_image", "describe_image", "reply_with_gif",
                       "send_gif") if n in advertised], [])
    check("blocked_line_uses_the_cluster",
          _group_prompt().count("- images[describe]") >= 1, True)
    check("blocked_line_drops_the_retired_spelling",
          "- describe_image" in _group_prompt(), False)
    check("allowed_line_offers_generate",
          "images[generate]" in _group_prompt(), True)

    # 14. Nothing left the machine and no provider was dialled. The two canned hosts
    #     are the shim's own, so this set is the whole outbound surface; the three
    #     paid boundaries are counted rather than assumed, and the transport floor is
    #     checked still-installed so a leg that swapped it out cannot hide behind it.
    check("no_host_outside_the_two_canned_ones",
          sorted({u.split("/")[2] for u in net_seen}),
          ["api.deepseek.com", "image.pollinations.ai"])
    check("paid_text_boundaries_never_ran", provider_hits, [])
    check("provider_transport_never_ran", transport_hits, [])
    check("transport_floor_held_to_the_end",
          agent._call_deepseek_native is _no_transport, True)

    print("\n%d/%d legs passed" % (sum(1 for _, ok, _ in results if ok),
                                   len(results)))
    print("planner rounds per turn: %s" % planner_calls)
    print("provider-side counters: llm_direct=%d autonomous=%d transport=%d" % (
        len([h for h in provider_hits if h[0] == "ask_llm_direct"]),
        len([h for h in provider_hits if h[0] == "autonomous"]),
        len(transport_hits)))
    for label, ok, got in results:
        if not ok:
            print("  FAILED:", label, "got=", repr(got)[:200])
    code = 0 if all(ok for _, ok, _ in results) else 1
finally:
    agent.requests = real_requests
    agent.get_downloads_path = real_downloads
    agent.DEEPSEEK_API_KEY = real_key
    agent._cfg = real_cfg
    if real_pkey is not None:
        os.environ["POLLINATIONS_API_KEY"] = real_pkey
    agent._pick_library_gif = real_pick
    gif_tool.get_gif_for_emotion = real_emotion
    gif_tool.search_gif = real_search
    telegram_bridge.send_animation_to_current_chat = real_send_anim
    telegram_bridge.send_local_animation = real_send_local
    telegram_user.send_gif_tool = real_user_gif
    telegram_user.send_local_gif_tool = real_user_local
    agent.ask_llm_direct = real_llm
    agent._autonomous_native_reply = real_native
    agent._call_deepseek_native = real_transport
    agent.GROUP_MODE = real_group_mode
    print("temp dir:", WORK, "left:", sorted(p.name for p in WORK.iterdir()))
    import shutil
    shutil.rmtree(WORK, ignore_errors=True)
    print("temp dir gone:", not WORK.exists())

sys.exit(code)
