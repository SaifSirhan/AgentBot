"""Calendar library tests: the timezone contract and the write wire shape.

Nothing here touches the network. OAuth is patched at the module boundary and the
API resource is a recorder, so no Google account is needed to prove which offset a
booking gets. The timezone legs are the point of the file: an assistant that reads
"tomorrow 9" as 09:00 UTC books the user a meeting six hours out and reports it as
done, and a fixed offset that ignores daylight saving does the same twice a year.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from googleapiclient.errors import HttpError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calendar_tool

READONLY = "https://www.googleapis.com/auth/calendar.readonly"
EVENTS = "https://www.googleapis.com/auth/calendar.events"
FULL = "https://www.googleapis.com/auth/calendar"


class _Api:
    """Records the calls the Calendar `events` collection receives."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def events(self):
        return self

    def list(self, **kwargs):
        self.calls.append(("events.list", kwargs))
        return _Call(self.responses["list"])

    def insert(self, **kwargs):
        self.calls.append(("events.insert", kwargs))
        return _Call(self.responses["insert"])

    def patch(self, **kwargs):
        self.calls.append(("events.patch", kwargs))
        return _Call(self.responses["patch"])


class _Call:
    def __init__(self, response):
        self.response = response

    def execute(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def sent_body(api, op="events.insert", index=0):
    """The JSON body of the `index`th recorded call to `op`."""
    matches = [kwargs for name, kwargs in api.calls if name == op]
    if len(matches) <= index:
        raise AssertionError(f"no recorded {op} call in {[n for n, _ in api.calls]}")
    return matches[index]["body"]


class ZoneTests(unittest.TestCase):
    """Which zone an unqualified wall time belongs to."""

    def zone(self, name):
        """Pin the user's zone the way config would, with the machine out of it."""
        get_patch = mock.patch.object(calendar_tool._cfg, "get",
                                      side_effect=lambda key, default="":
                                      name if key == "CALENDAR_TIMEZONE" else default)
        get_patch.start()
        self.addCleanup(get_patch.stop)
        local_patch = mock.patch.object(calendar_tool, "_local_zone_name",
                                        return_value="")
        local_patch.start()
        self.addCleanup(local_patch.stop)
        return calendar_tool.timezone_name()

    def test_the_configured_zone_wins_over_the_machine(self):
        self.zone("Europe/Berlin")
        with mock.patch.object(calendar_tool, "_local_zone_name",
                               return_value="Asia/Tokyo"):
            self.assertEqual(calendar_tool.timezone_name(), "Europe/Berlin")

    def test_the_machine_zone_is_used_when_config_names_nothing(self):
        with mock.patch.object(calendar_tool._cfg, "get", return_value=""), \
             mock.patch.object(calendar_tool, "_local_zone_name",
                              return_value="America/Sao_Paulo"):
            self.assertEqual(calendar_tool.timezone_name(), "America/Sao_Paulo")

    def test_a_zone_the_system_cannot_load_is_discarded(self):
        # A registry value like "Pacific/Auckland_" or a bare "+13" cannot carry a
        # future daylight-saving rule, and ZoneInfo would raise on the first use,
        # which is a crash inside a tool call rather than a booking.
        with mock.patch.object(calendar_tool._cfg, "get", return_value=""), \
             mock.patch.object(calendar_tool, "_local_zone_name",
                              return_value="Mars/Olympus_Mons"):
            self.assertEqual(calendar_tool.timezone_name(), "UTC")

    def test_a_zone_reshapes_a_wall_time_into_a_real_offset(self):
        self.zone("Asia/Singapore")
        start, all_day = calendar_tool.parse_when("2026-12-20 09:00")
        self.assertFalse(all_day)
        self.assertEqual(start.utcoffset(), timedelta(hours=8))
        self.assertEqual(start.isoformat(), "2026-12-20T09:00:00+08:00")

    def test_a_bare_date_is_an_all_day_marker_not_midnight(self):
        day, all_day = calendar_tool.parse_when("2026-12-20")
        self.assertTrue(all_day)
        self.assertEqual(day.isoformat(), "2026-12-20")

    def test_an_offset_the_caller_gave_is_honoured(self):
        # "09:00-05:00" is a fact about someone else's morning.
        self.zone("Asia/Singapore")
        start, _all_day = calendar_tool.parse_when("2026-12-20T09:00:00-05:00")
        self.assertEqual(start.utcoffset(), timedelta(hours=-5))

    def test_unreadable_text_is_no_time_rather_than_a_guess(self):
        start, all_day = calendar_tool.parse_when("sometime next week")
        self.assertIsNone(start)
        self.assertFalse(all_day)


class CreateWireTests(unittest.TestCase):
    """The body `events.insert` receives, from a scripted service."""

    def setUp(self):
        self.api = _Api({
            "insert": {"id": "evt99", "summary": "Standup",
                       "start": {"dateTime": "2026-12-20T09:00:00+08:00",
                                 "timeZone": "Asia/Singapore"},
                       "end": {"dateTime": "2026-12-20T09:30:00+08:00"}},
            "patch": {"id": "evt99", "summary": "Standup",
                      "start": {"dateTime": "2026-12-21T10:00:00+08:00",
                                "timeZone": "Asia/Singapore"},
                      "end": {"dateTime": "2026-12-21T10:15:00+08:00"}},
            "list": {"items": []},
        })
        patch = mock.patch.object(calendar_tool, "_get_service",
                                  return_value=self.api)
        patch.start()
        self.addCleanup(patch.stop)
        self.singapore = mock.patch.object(calendar_tool, "timezone_name",
                                           return_value="Asia/Singapore")
        self.singapore.start()
        self.addCleanup(self.singapore.stop)

    def create(self, **kwargs):
        fields = {"summary": "Standup", "start_text": "2026-12-20 09:00"}
        fields.update(kwargs)
        return calendar_tool.create_event(**fields)

    def booked(self, index=0):
        """The body of the `index`th recorded insert."""
        return sent_body(self.api, "events.insert", index)

    def test_a_naive_start_is_booked_in_the_users_zone_not_utc(self):
        # The classic shift: 09:00 sent as 09:00Z is a 17:00 meeting in Singapore,
        # and the receipt still reads "Created".
        self.create()
        body = self.booked()
        self.assertEqual(body["start"]["dateTime"], "2026-12-20T09:00:00+08:00")
        self.assertEqual(body["start"]["timeZone"], "Asia/Singapore")

    def test_the_zone_field_names_the_zone_and_not_its_abbreviation(self):
        # `tzname()` answers "GMT"/"BST" and "SGT"; Google reads `timeZone` as an
        # IANA key, so an abbreviation is either rejected or silently ignored.
        self.create()
        body = self.booked()
        self.assertEqual(body["start"]["timeZone"], "Asia/Singapore")
        self.assertNotIn("SGT", json.dumps(body))

    def test_the_offset_follows_daylight_saving_for_the_same_wall_time(self):
        self.singapore.stop()
        london = mock.patch.object(calendar_tool, "timezone_name",
                                   return_value="Europe/London")
        london.start()
        self.addCleanup(london.stop)
        self.create(start_text="2026-03-28 09:00")
        self.create(start_text="2026-03-30 09:00")
        winter = self.booked()
        summer = self.booked(1)
        self.assertEqual(winter["start"]["dateTime"], "2026-03-28T09:00:00+00:00")
        self.assertEqual(summer["start"]["dateTime"], "2026-03-30T09:00:00+01:00")
        self.assertEqual(winter["start"]["timeZone"], "Europe/London")

    def test_an_end_is_an_hour_after_the_start_when_nothing_is_given(self):
        self.create()
        body = self.booked()
        self.assertEqual(body["end"]["dateTime"], "2026-12-20T10:00:00+08:00")

    def test_an_end_before_the_start_is_refused_before_the_call(self):
        out = self.create(end_text="2026-12-20 08:00")
        self.assertIn("ERROR", out)
        self.assertEqual(self.api.calls, [])

    def test_an_all_day_event_sends_dates_and_an_exclusive_end(self):
        # Google reads `endDate` as the day *after* the last day covered, so one day
        # is the date plus one. `dateTime` must be absent: with it the event becomes
        # timed and lands on midnight.
        self.create(start_text="2026-12-20")
        body = self.booked()
        self.assertEqual(body["start"], {"date": "2026-12-20"})
        self.assertEqual(body["end"], {"date": "2026-12-21"})
        self.assertNotIn("dateTime", json.dumps(body))

    def test_an_all_day_span_covers_every_day_the_caller_named(self):
        # Inclusive on both ends when asked, exclusive on the wire: "the 20th to the
        # 22nd" is three days, which Google spells as an end date of the 23rd.
        self.create(start_text="2026-12-20", end_text="2026-12-22")
        body = self.booked()
        self.assertEqual(body["end"], {"date": "2026-12-23"})
        self.assertIn("2026-12-20 to 2026-12-22",
                      calendar_tool.describe_when({"start": body["start"],
                                                   "end": body["end"]}))

    def test_a_preview_needs_no_service_and_opens_no_consent(self):
        # A preview runs before the approval dialog, so it cannot be allowed to
        # require a token, let alone raise a browser the user never asked for.
        with mock.patch.object(calendar_tool, "_get_service",
                               side_effect=AssertionError("opened a client")):
            out = self.create(preview=True)
        self.assertIn("Not created", out)
        self.assertIn("Standup", out)

    def test_a_receipt_carries_the_server_event_id(self):
        out = self.create()
        self.assertIn("evt99", out)
        self.assertIn("Created", out)

    def test_a_missing_summary_or_start_is_refused_with_the_field_named(self):
        self.assertIn("summary", self.create(summary=""))
        self.assertIn("start", self.create(start_text=""))
        self.assertEqual(self.api.calls, [])

    def test_the_default_is_to_invite_nobody(self):
        # `sendUpdates: all` emails every attendee. A model that forgets the flag
        # must not turn a booking into a broadcast.
        self.create()
        body = self.booked()
        self.assertEqual(body["sendUpdates"], "none")

    def test_invitations_are_only_sent_when_asked_for(self):
        self.create(notify=True)
        body = self.booked()
        self.assertEqual(body["sendUpdates"], "all")

    def test_an_update_sends_only_the_fields_it_names(self):
        calendar_tool.update_event("evt99", location="Room 3")
        name, kwargs = self.api.calls[0]
        self.assertEqual(name, "events.patch")
        self.assertEqual(kwargs["eventId"], "evt99")
        self.assertEqual(sorted(kwargs["body"]), ["location"])

    def test_an_update_without_an_id_or_a_change_is_refused(self):
        self.assertIn("ERROR", calendar_tool.update_event(""))
        self.assertIn("ERROR", calendar_tool.update_event("evt99"))
        self.assertEqual(self.api.calls, [])

    def test_an_update_moving_the_event_resolves_the_new_time_in_the_users_zone(self):
        calendar_tool.update_event("evt99", start_text="2026-12-21 10:00")
        body = sent_body(self.api, "events.patch")
        self.assertEqual(body["start"]["dateTime"], "2026-12-21T10:00:00+08:00")
        self.assertEqual(body["start"]["timeZone"], "Asia/Singapore")

    def test_an_api_failure_is_an_error_string_not_a_crash(self):
        error = HttpError(mock.Mock(status=404), b'{"error": {"message": "notFound"}}')
        self.api.responses["insert"] = error
        self.assertIn("ERROR", self.create())


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.api = _Api({
            "list": {"items": [
                {"id": "evt1", "summary": "Standup",
                 "start": {"dateTime": "2026-12-20T09:00:00+08:00",
                           "timeZone": "Asia/Singapore"},
                 "end": {"dateTime": "2026-12-20T09:30:00+08:00",
                         "timeZone": "Asia/Singapore"}},
                {"id": "evt2", "summary": "Overseas sync",
                 "start": {"dateTime": "2026-12-20T09:00:00-05:00",
                           "timeZone": "America/New_York"},
                 "end": {"dateTime": "2026-12-20T10:00:00-05:00",
                         "timeZone": "America/New_York"}},
                {"id": "evt3", "summary": "Leave",
                 "start": {"date": "2026-12-23"}, "end": {"date": "2026-12-24"}},
            ]},
            "insert": {"id": "unused"}, "patch": {"id": "unused"},
        })
        patch = mock.patch.object(calendar_tool, "_get_service",
                                  return_value=self.api)
        patch.start()
        self.addCleanup(patch.stop)
        singapore = mock.patch.object(calendar_tool, "timezone_name",
                                      return_value="Asia/Singapore")
        singapore.start()
        self.addCleanup(singapore.stop)

    def test_the_read_asks_for_the_window_from_now_forward(self):
        calendar_tool.list_events(count=5, days=3)
        kwargs = self.api.calls[0][1]
        self.assertTrue(kwargs["singleEvents"])
        self.assertEqual(kwargs["maxResults"], 5)
        self.assertEqual(kwargs["orderBy"], "startTime")
        first = datetime.fromisoformat(kwargs["timeMin"])
        last = datetime.fromisoformat(kwargs["timeMax"])
        self.assertEqual(last - first, timedelta(days=3))
        self.assertLess(abs(first.utcoffset()), timedelta(hours=14))

    def test_a_read_asks_only_for_the_read_scope(self):
        # A read that needs `calendar.events` reopens consent for write access the
        # call does not use, which is the whole reason the scopes are separable.
        with mock.patch.object(calendar_tool, "_get_service",
                               return_value=self.api) as serve:
            calendar_tool.list_events(3, 7)
        serve.assert_called_once_with(calendar_tool.READ_SCOPES)

    def test_an_event_booked_in_another_zone_is_shown_in_both(self):
        line = calendar_tool._line(self.api.responses["list"]["items"][1])
        self.assertIn("2026-12-20 22:00", line)      # 09:00 New York, in Singapore
        self.assertIn("America/New_York", line)      # ... and it says so
        self.assertIn("09:00", line)

    def test_the_users_own_zone_is_stated_once_and_not_doubled(self):
        line = calendar_tool._line(self.api.responses["list"]["items"][0])
        self.assertIn("2026-12-20 09:00-09:30 Asia/Singapore", line)
        self.assertNotIn("(=", line)

    def test_an_all_day_event_is_rendered_as_days(self):
        line = calendar_tool._line(self.api.responses["list"]["items"][2])
        self.assertIn("2026-12-23", line)
        self.assertIn("all day", line)
        self.assertNotIn("00:00", line)

    def test_the_search_forwards_its_query(self):
        calendar_tool.search_events("dentist")
        self.assertEqual(self.api.calls[0][1]["q"], "dentist")

    def test_an_empty_search_never_reaches_the_api(self):
        self.assertIn("ERROR", calendar_tool.search_events("  "))
        self.assertEqual(self.api.calls, [])

    def test_a_refused_service_is_an_error_string(self):
        with mock.patch.object(calendar_tool, "_get_service",
                               side_effect=RuntimeError("no credentials.json")):
            self.assertIn("ERROR", calendar_tool.list_events())


class ScopeTests(unittest.TestCase):
    """What a saved calendar token is allowed to claim."""

    def token_blob(self, granted):
        info = {
            "token": "ya29.saved", "refresh_token": "1//saved",
            "client_id": "client.apps.googleusercontent.com",
            "client_secret": "secret",
            "token_uri": "https://oauth2.googleapis.com/token",
            "expiry": (datetime.now(UTC) + timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"),
        }
        if granted is not None:
            info["scopes"] = list(granted)
        return json.dumps(info)

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.token_path = os.path.join(holder.name, "calendar_token.json")
        patch = mock.patch.object(calendar_tool, "TOKEN_FILE", self.token_path)
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, scopes):
        creds = SimpleNamespace(valid=True, expired=False, scopes=list(scopes),
                                refresh_token="1//consented",
                                to_json=lambda: self.token_blob(scopes))
        flow = mock.Mock()
        flow.run_local_server.return_value = creds
        built = []

        def build(service, version, credentials=None, **kwargs):
            built.append(credentials)
            return SimpleNamespace(service=service, credentials=credentials)

        client_path = os.path.join(os.path.dirname(self.token_path),
                                   "credentials.json")
        Path(client_path).write_text("{}", encoding="utf-8")
        for patch in (
            mock.patch.object(calendar_tool, "CREDENTIALS_FILE", client_path),
            mock.patch.object(calendar_tool.InstalledAppFlow,
                              "from_client_secrets_file", return_value=flow),
            mock.patch.object(calendar_tool, "build", side_effect=build),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        return flow, creds, built

    def test_the_library_asks_for_the_narrow_pair_not_full_calendar(self):
        # `calendar` also grants calendar-list editing, sharing and settings. A
        # token that can move my meetings does not need to be able to unshare them.
        self.assertIn(READONLY, calendar_tool.SCOPES)
        self.assertIn(EVENTS, calendar_tool.SCOPES)
        self.assertNotIn(FULL, calendar_tool.SCOPES)

    def test_a_read_only_token_is_reauthorized_once_a_write_is_asked(self):
        Path(self.token_path).write_text(self.token_blob([READONLY]), encoding="utf-8")
        flow, creds, built = self.serve(calendar_tool.SCOPES)
        calendar_tool._get_service(calendar_tool.SCOPES)
        flow.run_local_server.assert_called_once_with(port=0)
        self.assertEqual(built, [creds])

    def test_a_token_that_covers_the_request_is_left_alone(self):
        Path(self.token_path).write_text(self.token_blob(calendar_tool.SCOPES),
                                         encoding="utf-8")
        flow, _creds, _built = self.serve(calendar_tool.SCOPES)
        calendar_tool._get_service(calendar_tool.SCOPES)
        flow.run_local_server.assert_not_called()

    def test_a_write_token_is_reused_for_a_read_without_a_new_prompt(self):
        # The reverse direction matters too: `list` must not demand consent again
        # because it asked for the narrower scope than the token holds.
        Path(self.token_path).write_text(self.token_blob(calendar_tool.SCOPES),
                                         encoding="utf-8")
        flow, _creds, _built = self.serve(calendar_tool.READ_SCOPES)
        calendar_tool._get_service(calendar_tool.READ_SCOPES)
        flow.run_local_server.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
