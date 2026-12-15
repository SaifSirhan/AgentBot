"""Step 6, cluster 6: the `media` namespace collapse (spec §4, §9.15).

Run: python -m unittest tests.test_media_cluster -v

Nothing in this file may touch a browser, a music app, or a media player. Six of
the seven handlers drive Opera over CDP or spawn mpv, so every dispatch leg
patches the handler at the `agent` level. The handlers are never called for real:
a collapse is a routing change, and the only evidence it needs is which handler
the envelope reaches with what argument.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, MAX_BATCH_ACTIONS,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"

ACTIONS = ("search", "links", "play", "queue", "close", "stream", "musicapp")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "youtube_search": "search",
    "get_video_links": "links",
    "play_on_youtube": "play",
    "queue_on_ytm": "queue",
    "close_music_tab": "close",
    "stream_media": "stream",
    "musicapp_control": "musicapp",
}
RETIRED_INV = {action: name for name, action in RETIRED.items()}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "search": "youtube_search",
    "links": "get_video_links",
    "play": "play_on_youtube",
    "queue": "queue_on_ytm",
    "close": "close_music_tab",
    "stream": "stream_media",
    "musicapp": "musicapp_control",
}

# The class each act must keep. Six members reach a browser or a player, so they
# are already `system_control`; `musicapp_control` declared `write` in its own
# spec and a collapse may not raise a member's class without saying so.
EFFECTS = {
    "search": "system_control",
    "links": "system_control",
    "play": "system_control",
    "queue": "system_control",
    "close": "system_control",
    "stream": "system_control",
    "musicapp": "write",
}

# One representative input per action, in the format its handler parses.
SAMPLE = {
    "search": "lofi hip hop",
    "links": "lofi hip hop",
    "play": "the strokes",
    "queue": "the strokes",
    "close": "",
    "stream": "lofi hip hop",
    "musicapp": {"action": "pause"},
}

# Counts this cluster must move, and the counts it must not. `media` is the
# second step-6 cluster that trades a registration for a cluster row rather than
# adding one, so its own delta is zero; the live census below rose to 24 as the
# `documents` and `desktop` clusters each added one, fell back to 21 when
# `input_control` traded four member specs for one cluster row, rose to 22 when
# `images` added a cluster row of its own, rose again to 23 for `security_lab`,
# fell back to 22 when `info` merged the two specs `weather` and `news` carried and
# rose to 23 again when `skills` added a cluster row of its own, then to 24 when
# the Phase 6b `calendar` cluster added one.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site. `goals`
# made it 26 the same day.
DECLARATIONS = 26
ALIASES_BEFORE = 67
# The table keeps growing after this cluster lands: the `documents` collapse added
# five rows, the `desktop` collapse three more, the `input_control` collapse seven,
# the `images` collapse four, the `security_lab` collapse four, the `info`
# collapse five and the `skills` collapse ten, and the leg
# below reads the live table, so the figure is the current total rather than the
# number `media` itself stopped at.
ALIASES_AFTER = 112
ADVERTISED_BEFORE = 60
# 54 where `media` left it (seven advertised members out, one cluster back), 50
# after `documents`, 48 after `desktop` took three names out and added one, 42
# after `input_control` took seven out and added one, 39 after `images` took four
# out and added one, 36 after `security_lab` did the same with its four, 32
# after `info` did it with its five, 23 after `skills` did it with its ten and 24
# after `calendar` added a row without taking any spelling out. `presence` and
# `goals` each add an advertised row and retire nothing: 25, then 26.
ADVERTISED_AFTER = 26

# The keyword rows exactly as HEAD carried them, transcribed from
# `git show HEAD:prompt_catalog.py`. The collapse must reproduce this union and
# nothing else, so the parity claim is checked against the evidence rather than
# against a hand-written list of words a user might say. `get_video_links` had
# no row, and neither `mpv` nor `vlc` was ever a keyword.
RETIRED_KEYWORDS = {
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
}


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "media", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("media")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _toolspec_sites():
    """Count tool declarations by AST, in agent.py and in tools/."""
    return len(_census.sites())


class MediaRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())

    def test_the_declaration_census_matches_the_recorded_total(self):
        # Measured live, so it is the current census rather than media's own
        # delta: `musicapp_control` was the one registered member, so the cluster
        # row replaced a declaration instead of adding one, and the count has only
        # moved since because `documents` added one. Counted by AST walk, because
        # the payload dumps carry no declaration field.
        self.assertEqual(_toolspec_sites(), DECLARATIONS)

    def test_the_registry_name_count_matches_the_census(self):
        self.assertEqual(len(agent.TOOL_REGISTRY.names), DECLARATIONS)
        self.assertIn("media", agent.TOOL_REGISTRY.names)
        self.assertNotIn("musicapp_control", agent.TOOL_REGISTRY.names)

    def test_no_media_member_is_registered(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old))

    def test_the_cluster_declares_the_worst_member_class(self):
        self.assertEqual(_spec().effect_class, "system_control")

    def test_each_action_keeps_its_own_class(self):
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action,
                                                     "input": SAMPLE[action]}),
                    effect)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "explode"}),
            "system_control")

    def test_the_musicapp_act_is_not_raised_to_the_cluster_class(self):
        # Deliberate deviation from the roadmap's blanket `system_control` label:
        # the retired spec declared a write, and per-action effects are how a
        # collapse keeps a member's own verdict.
        self.assertEqual(EFFECTS["musicapp"], "write")
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "musicapp",
                                             "input": SAMPLE["musicapp"]}),
            "write")

    def test_the_cluster_reports_no_polling_action(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(
                    _spec(), {"action": action, "input": SAMPLE[action]}))

    def test_the_timeout_carries_the_45_seconds_the_clusters_use(self):
        # `spec.timeout` is printed in the advertised line, not enforced: the
        # only reads of it are tool_registry.py:410 and its validation. Six
        # members advertised no limit at all and `musicapp_control` advertised
        # 15 s, so the value is a label the model sees, sized to match the
        # `memory`, `system`, `telegram` and `gmail` clusters.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(schema["type"], "object")
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(sorted(schema["properties"]), ["action", "input"])

    def test_the_input_field_accepts_text_and_one_object_shape(self):
        arms = _spec().input_schema["properties"]["input"]["anyOf"]
        self.assertEqual(len(arms), 2)
        self.assertEqual(arms[0], {"type": "string"})
        obj = arms[1]
        self.assertEqual(obj["type"], "object")
        self.assertEqual(obj["required"], ["action"])
        self.assertFalse(obj["additionalProperties"])
        self.assertTrue(obj["properties"]["params"]["additionalProperties"])

    def test_the_cluster_is_an_object_input_tool(self):
        self.assertIn("media", agent.OBJECT_INPUT_TOOLS)

    def test_the_retired_object_member_keeps_its_passthrough(self):
        # A pre-collapse trace must still replay: the retired name is what older
        # conversations and the native path carry.
        self.assertIn("musicapp_control", agent.OBJECT_INPUT_TOOLS)

    def test_the_handler_names_all_resolve(self):
        for action, handler in HANDLERS.items():
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler)), handler)

    def test_the_action_table_has_seven_members(self):
        self.assertEqual(len(agent.MEDIA_ACTIONS), 7)
        self.assertEqual(sorted(agent.MEDIA_ACTIONS), sorted(ACTIONS))

    def test_the_action_table_and_the_registry_enum_agree(self):
        self.assertEqual(set(_spec().input_schema["properties"]["action"]["enum"]),
                         set(agent.MEDIA_ACTIONS))

    def test_the_effect_table_covers_the_action_table(self):
        self.assertEqual(set(agent.MEDIA_ACTION_EFFECTS), set(agent.MEDIA_ACTIONS))
        for action, effect in agent.MEDIA_ACTION_EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(effect, EFFECTS[action])


class MediaAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(tool_registry.ALIASES.get(old), ("media", action))

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)

    def test_no_name_to_name_row_exists(self):
        for value in tool_registry.ALIASES.values():
            self.assertIsInstance(value, tuple)

    def test_call_action_resolves_each_retired_spelling_first(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, SAMPLE[action]),
                                 ("media", action))

    def test_call_action_prefers_the_alias_over_a_sibling_action_key(self):
        # `youtube_search` is a search and `play_on_youtube` is a play. A stray
        # sibling key must not move a retired name into another act.
        self.assertEqual(call_action("youtube_search", {"action": "play"}),
                         ("media", "search"))
        self.assertEqual(call_action("get_video_links", {"action": "stream"}),
                         ("media", "links"))

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                handler = HANDLERS[action]
                taken = []
                with mock.patch.object(agent, handler,
                       side_effect=lambda *a, **k: taken.append((a, k))):
                    agent.execute_tool({"tool": old, "input": SAMPLE[action]})
                self.assertEqual(len(taken), 1)

    def test_the_input_text_reaches_the_handler_unchanged(self):
        taken = []
        with mock.patch.object(agent, "queue_on_ytm",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool(_call("queue", "bohemian rhapsody"))
        self.assertEqual(taken, [("bohemian rhapsody",)])


class MediaDispatchTests(unittest.TestCase):
    def test_each_action_dispatches_to_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(agent, HANDLERS[action],
                       side_effect=lambda *a, **k: seen.append(a) or "OK"):
                    reply = agent.execute_tool(_call(action))
                self.assertEqual(reply, "OK")
                self.assertEqual(len(seen), 1)

    def test_close_is_called_with_no_argument(self):
        # The retired branch was `close_music_tab()`. Forwarding the envelope
        # text would raise TypeError inside the turn.
        seen = []
        with mock.patch.object(agent, "close_music_tab",
                               side_effect=lambda *a, **k: seen.append((a, k))):
            agent.execute_tool(_call("close"))
        self.assertEqual(seen, [((), {})])

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        called = []
        guards = [mock.patch.object(agent, name,
                                    side_effect=lambda *a, **k: called.append(name))
                  for name in HANDLERS.values()]
        for guard in guards:
            guard.start()
        self.addCleanup(lambda: [guard.stop() for guard in guards])
        reply = agent.execute_tool(_call("explode", "the strokes"))
        self.assertTrue(reply.startswith("ERROR:"), reply)
        self.assertEqual(called, [])

    def test_the_unknown_action_refusal_lists_the_seven_actions(self):
        reply = agent.execute_tool(_call("explode", "the strokes"))
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, reply)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        # Reached through the registry path, not the legacy chain.
        reply = agent.media_tool({"action": "explode", "input": "x"})
        self.assertTrue(reply.startswith("ERROR: unknown media action"), reply)

    def test_the_dispatcher_resolves_its_handler_live(self):
        seen = []
        with mock.patch.object(agent, "play_on_youtube",
                               side_effect=lambda q: seen.append(q) or "LIVE"):
            reply = agent.media_tool({"action": "play", "input": "x"})
        self.assertEqual(reply, "LIVE")
        self.assertEqual(seen, ["x"])

    def test_a_retired_spelling_still_reaches_its_own_error(self):
        with mock.patch.object(agent, "stream_media",
                               return_value="ERROR: stream_media needs a URL"):
            reply = agent.execute_tool({"tool": "stream_media", "input": "x"})
        self.assertEqual(reply, "ERROR: stream_media needs a URL")


class MediaFloorTests(unittest.TestCase):
    """A collapse may move a check, it may not invent one."""

    def test_play_queue_and_stream_refuse_an_empty_argument(self):
        for action in ("play", "queue", "stream"):
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=lambda *a, **k: seen.append(a)):
                    reply = agent.execute_tool(_call(action, "   "))
                self.assertTrue(reply.startswith("ERROR:"), reply)
                self.assertEqual(seen, [])

    def test_a_floor_error_names_the_cluster_not_the_old_function(self):
        reply = agent.execute_tool(_call("play", ""))
        self.assertIn("media", reply)
        self.assertNotIn("play_on_youtube", reply)

    def test_search_and_links_still_accept_an_empty_argument(self):
        # Neither handler checked its query before the collapse: `youtube_search("")`
        # opened YouTube and submitted an empty box. Raising a floor here would
        # turn a tolerance into a refusal, which a collapse does not get to do.
        for action in ("search", "links"):
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=lambda *a, **k: seen.append(a) or "OK"):
                    reply = agent.execute_tool(_call(action, ""))
                self.assertEqual(reply, "OK")
                self.assertEqual(seen, [("",)])

    def test_the_close_row_takes_no_text(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                takes_text = agent.MEDIA_ACTIONS[action][1]
                self.assertEqual(takes_text, action != "close")

    def test_the_musicapp_row_takes_the_object(self):
        self.assertTrue(agent.MEDIA_ACTIONS["musicapp"][1])


class MediaMusicappObjectTests(unittest.TestCase):
    """The one member whose handler takes a structured envelope."""

    def test_the_object_reaches_the_handler_untouched(self):
        # Stringifying provenance is the memory-cluster failure mode: a repr
        # would arrive where a dict is required and the action check would miss.
        seen = []
        with mock.patch.object(agent, "musicapp_control",
                               side_effect=lambda *a, **k: seen.append(a) or "OK"):
            reply = agent.execute_tool(_call("musicapp",
                                             {"action": "skip", "params": {"x": 1}}))
        self.assertEqual(reply, "OK")
        self.assertEqual(seen, [({"action": "skip", "params": {"x": 1}},)])

    def test_the_retired_call_is_renested_under_input(self):
        seen = []
        with mock.patch.object(agent, "musicapp_control",
                               side_effect=lambda *a, **k: seen.append(a) or "OK"):
            agent.execute_tool({"tool": "musicapp_control",
                                "input": {"action": "pause"}})
        self.assertEqual(seen, [({"action": "pause"},)])

    def test_object_input_members_gained_exactly_one_pair(self):
        # `media` contributed one pair; the `documents` cluster contributed the
        # locked Word edit, gmail's three Phase 6 write acts contributed three
        # more that have no retired spelling but the same structured argument, and
        # `calendar` contributed the two Phase 6b write acts. The whole set is
        # pinned, so a member dropped by a later slice reads here.
        self.assertEqual(set(agent.OBJECT_INPUT_MEMBERS),
                         {("memory", "remember"), ("media", "musicapp"),
                          ("documents", "edit_safe"),
                          ("gmail", "draft"), ("gmail", "send"),
                          ("gmail", "reply"),
                          ("calendar", "create"), ("calendar", "update")})

    def test_a_string_input_for_the_musicapp_act_is_not_a_dict(self):
        # The handler answers with its own unknown-action error, so the cluster
        # must not fabricate a dict where the model wrote text.
        seen = []
        with mock.patch.object(agent, "musicapp_control",
                               side_effect=lambda *a, **k: seen.append(a) or "ERR"):
            agent.execute_tool(_call("musicapp", "pause"))
        self.assertEqual(seen, [("pause",)])

    def test_the_musicapp_act_does_not_reach_the_bridge(self):
        import musicapp_bridge
        with mock.patch.object(musicapp_bridge, "call",
                               side_effect=AssertionError("bridge touched")):
            reply = agent.execute_tool(_call("musicapp", "   "))
        self.assertTrue(reply.startswith("ERROR:"), reply)


class MediaBatchTests(unittest.TestCase):
    def test_two_media_acts_do_not_batch_in_parallel(self):
        # The inverse of gmail: no media act is a read, so the per-action table
        # cannot buy a parallel pair here. It still matters, because `musicapp`
        # is a write inside a `system_control` cluster and a batch rule that read
        # only the declared worst would flatten that distinction.
        mode, _ = batch_execution_mode(
            [_call("play"), _call("queue")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_retired_spelling_batches_like_the_cluster(self):
        mode, _ = batch_execution_mode(
            [{"tool": "stream_media", "input": "lofi hip hop"}, _call("play")],
            agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_the_links_act_does_not_buy_a_parallel_batch(self):
        # `links` searches like a read and returns like one, but it drives a
        # browser to do it. If a later edit marks it read_only, this leg is the
        # place that has to say so out loud.
        mode, _ = batch_execution_mode(
            [_call("links"), _call("search")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_media_batch_still_respects_the_cap(self):
        calls = [_call("play") for _ in range(MAX_BATCH_ACTIONS + 1)]
        mode, rejection = batch_execution_mode(calls, agent.TOOL_REGISTRY)
        self.assertIsNone(mode)
        self.assertIsNotNone(rejection)


class MediaGroupTests(unittest.TestCase):
    def test_media_is_not_a_group_safe_tool(self):
        self.assertNotIn("media", agent.SAFE_GROUP_TOOLS)
        self.assertNotIn("media", agent.GROUP_SAFE_ACTIONS)

    def test_no_retired_media_spelling_is_group_safe(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)

    def test_every_action_is_refused_in_a_group_turn(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            for action in ACTIONS:
                with self.subTest(action=action):
                    seen = []
                    with mock.patch.object(agent, HANDLERS[action],
                                           side_effect=lambda *a, **k: seen.append(a)):
                        reply = agent.execute_tool(_call(action))
                    self.assertIn("disabled in group chats", reply, reply)
                    self.assertEqual(seen, [])
        finally:
            agent.GROUP_MODE = previous

    def test_the_shared_rule_resolves_a_retired_spelling_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertFalse(agent._group_call_allowed(
                    old, {"action": action, "input": SAMPLE[action]}))

    def test_a_group_execution_refusal_names_the_cluster(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            reply = agent.execute_tool(_call("play"))
        finally:
            agent.GROUP_MODE = previous
        self.assertIn("media", reply)

    def test_a_group_refusal_does_not_bracket_an_action(self):
        # `_group_refusal` brackets only for tools in GROUP_SAFE_ACTIONS, which
        # is how telegram's refusal reads too.
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            reply = agent._group_refusal("media", {"action": "play"})
        finally:
            agent.GROUP_MODE = previous
        self.assertNotIn("media[", reply)

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            seen = []
            with mock.patch.object(agent, "stream_media",
                                   side_effect=lambda *a, **k: seen.append(a)):
                reply = agent.execute_tool({"tool": "media", "input": "lofi"})
            self.assertIn("disabled in group chats", reply, reply)
            self.assertIn("'media'", reply)
            self.assertEqual(seen, [])
        finally:
            agent.GROUP_MODE = previous

    def test_a_retired_name_grants_nothing_in_a_group(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            for old in RETIRED:
                with self.subTest(name=old):
                    self.assertFalse(agent._group_call_allowed(old, {}))
        finally:
            agent.GROUP_MODE = previous


class MediaGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard()

    def test_no_media_action_gets_a_polling_allowance(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn(action, agent.SYSTEM_POLLING_ACTIONS)

    def test_every_action_has_its_own_guard_identity(self):
        seen = set()
        for action in ACTIONS:
            seen.add(_identity("media", SAMPLE[action], action))
        self.assertEqual(len(seen), len(ACTIONS))

    def test_two_acts_over_one_object_do_not_share_a_guard_identity(self):
        # `musicapp` is the cluster's structured member, so it is the act that
        # reaches the guard with a dict payload. A model can put that same
        # object beside another act, and the streak must not be shared: the
        # object's own keys are not the cluster's act.
        shared = {"action": "state"}
        self.assertNotEqual(_identity("media", shared, "musicapp"),
                            _identity("media", shared, "play"))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, SAMPLE[action]),
                                 _identity("media", SAMPLE[action], action))

    def test_one_queue_under_two_spellings_counts_once(self):
        guard = self._guard()
        cycle = ({"tool": "queue_on_ytm", "input": "the strokes"}, _call("queue"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "QUEUED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_a_play_streak_does_not_shelter_a_queue_loop(self):
        # The acts stay distinct inside one cluster key, so three plays neither
        # hide nor amplify a queue call. The fourth identical queue still blocks
        # on its own count, which the leg above proves.
        guard = self._guard()
        for _ in range(3):
            guard.record("media", _call("play"), "PLAYING")
        self.assertEqual(guard.check("media", _call("queue")).value, "PASS")


class MediaVerificationTests(unittest.TestCase):
    """A collapse may not lose an evidence verb it started with."""

    def evidence(self, action, text=None):
        return verification_adapter._actions_for(
            "media", {"action": action,
                      "input": SAMPLE[action] if text is None else text})

    def test_the_two_members_with_evidence_keep_it_through_the_cluster(self):
        # `play_on_youtube` and `stream_media` were the only media names with a
        # row. If the rows stayed name-keyed, an honest "it is playing now"
        # would stop evidencing a start after the collapse.
        self.assertEqual(
            verification_adapter.DOMAIN_ACTION_EVIDENCE[("media", "play")],
            verification_adapter.TOOL_EVIDENCE["play_on_youtube"])
        self.assertEqual(
            verification_adapter.DOMAIN_ACTION_EVIDENCE[("media", "stream")],
            verification_adapter.TOOL_EVIDENCE["stream_media"])
        self.assertEqual(self.evidence("play"), frozenset({"start"}))
        self.assertEqual(self.evidence("stream"), frozenset({"start"}))

    def test_the_retired_rows_are_still_in_the_tool_table(self):
        for old in ("play_on_youtube", "stream_media"):
            with self.subTest(name=old):
                self.assertIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_no_media_action_evidences_a_read(self):
        # `get_video_links` reads like a search but drives a browser to do it,
        # so declaring it a read would let an unproven "I listed the links" pass.
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn("read", self.evidence(action))

    def test_the_links_act_is_not_read_only(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "media", {"action": action, "input": SAMPLE[action]}))

    def test_the_bare_cluster_call_is_not_read_only(self):
        self.assertFalse(verification_adapter.tool_is_read_only("media", "lofi"))

    def test_a_retired_spelling_answers_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    verification_adapter._actions_for(old, SAMPLE[action]),
                    self.evidence(action))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        for action in ("play", "stream"):
            with self.subTest(action=action):
                self.assertTrue(gv._requirement_met(
                    gv.call_action(RETIRED_INV[action]),
                    {("media", action)}))
                self.assertTrue(gv._requirement_met(
                    gv.call_action("media", {"action": action}),
                    {gv.call_action(RETIRED_INV[action],
                                    {"input": SAMPLE[action]})}))

    def test_a_sibling_action_does_not_meet_a_narrower_requirement(self):
        import goal_verification as gv
        self.assertFalse(gv._requirement_met(
            gv.call_action("media", {"action": "play"}), {("media", "queue")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("media", {"action": "search"}), {("media", "links")}))

    def test_no_media_action_is_a_path_call(self):
        import goal_verification as gv
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(gv._is_path_call(
                    "media", {"action": action, "input": SAMPLE[action]}))


class MediaPromptTests(unittest.TestCase):
    def test_the_catalog_describes_one_tool_not_seven(self):
        self.assertIn("media", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)

    def test_the_keyword_table_has_one_media_row(self):
        self.assertIn("media", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)

    def test_the_keyword_row_is_exactly_the_union_of_the_retired_rows(self):
        # Parity, measured: folding six rows into one may drop a duplicate
        # token but not a distinct word a user says, and it may not quietly add
        # a routing improvement to a namespace collapse.
        expected = set()
        for tokens in RETIRED_KEYWORDS.values():
            expected.update(tokens)
        self.assertEqual(set(pc.EXTRA_KEYWORDS["media"]), expected)

    def test_the_player_names_are_not_routing_keywords(self):
        # Recorded so the gap stays visible: "play it in mpv" never matched a
        # keyword, before or after the collapse. Closing it is a separate
        # change with its own prompt-cost measurement.
        for token in ("mpv", "vlc"):
            with self.subTest(token=token):
                self.assertNotIn(token, pc.EXTRA_KEYWORDS["media"])

    def test_the_description_names_the_cluster_for_all_seven_acts(self):
        text = pc.DESCRIPTIONS["media"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_music_group_includes_the_cluster(self):
        self.assertIn("media", pc.MUSIC_TOOLS)

    def test_the_routed_catalog_carries_the_cluster_not_the_members(self):
        names = {t.name for t in
                 pc.build_tools(frozenset(agent._available_tool_names()))}
        self.assertIn("media", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_static_prompt_advertises_fifty_names(self):
        # 60 measured at bb40d84, minus seven members plus one cluster took it to
        # 54; the `documents` collapse took it to 50 the same way.
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), ADVERTISED_AFTER)
        self.assertIn("media", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # Row shape is arm-independent, so the arm is named rather than inherited:
        # an unmatched "hello" prunes `media` for real now that retrieval ships
        # (§5.2 step 6).
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        lines = [l for l in prompt.splitlines() if l.startswith("- ")]
        named = {l[2:].split(":", 1)[0] for l in lines}
        self.assertIn("media", named)
        row = [l for l in lines if l.startswith("- media:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[system_control, 7 actions, 45s]", row[0])
        for old in RETIRED:
            self.assertNotIn(old, named, old)

    def test_the_music_rule_group_points_at_the_cluster(self):
        # The router's media prose is live prompt text and named three retired
        # tools; a reader must learn the cluster spelling there too.
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""):
            prompt = agent._build_plan_prompt("play the strokes", "")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, prompt)

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head("media", {"action": "queue",
                                                "input": "the strokes"})
        self.assertIn("media[queue]", head)

    def test_a_retired_step_line_gains_the_resolved_action(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    native_tools.step_head(old, {"input": "x"}),
                    f"{old}[{action}]")

    def test_a_retired_object_name_keeps_its_own_head(self):
        # `musicapp_control` resolved, so the head carries the action; the input
        # was an object, so the argument text stays out of the line.
        head = native_tools.step_head("musicapp_control",
                                      {"input": {"action": "pause"}})
        self.assertEqual(head, "musicapp_control[musicapp]")


class MediaManualTests(unittest.TestCase):
    def setUp(self):
        self.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_names_the_cluster_for_every_act(self):
        lines = self.text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("  media("))
        row = lines[at]
        for line in lines[at + 1:]:
            if not line.startswith("    "):
                break
            row += "\n" + line
        self.assertIn("media(action=", row)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', row)

    def test_the_manual_keeps_the_system_media_distinction(self):
        # The reason this cluster is named carefully: pause/skip/stop belong to
        # `system[media]`, and the manual is where that boundary is taught.
        section = self.text.split("media(action=")[1][:600].lower()
        self.assertIn("system[media]", section)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)


class MediaStaticSurfaceTests(unittest.TestCase):
    """The repo's prose surfaces, measured rather than assumed."""

    def prose_surfaces(self):
        files = [ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md",
                 ROOT / "requirements.txt"]
        files += sorted((ROOT / "skills").glob("*/SKILL.md"))
        return files

    def test_no_prose_surface_names_a_retired_spelling(self):
        for doc in self.prose_surfaces():
            if not doc.exists():
                continue
            text = doc.read_text(encoding="utf-8", errors="replace")
            for old in RETIRED:
                with self.subTest(doc=str(doc.relative_to(ROOT)), name=old):
                    self.assertNotIn(old, text)

    def test_the_streaming_skill_names_the_cluster(self):
        text = (ROOT / "skills" / "play_media" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertIn('media(action="stream"', text)


if __name__ == "__main__":
    unittest.main()
