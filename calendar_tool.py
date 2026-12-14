"""
Google Calendar reader and writer - Calendar REST API v3 over HTTPS (port 443).

Setup is the same shape as `gmail_tool.py`: one OAuth client, one saved token, and
the first call that needs a consent the token does not already carry opens a browser.

    1. `credentials.json` from Google Cloud Console sits in the AgentBot folder
    2. the first call opens the OAuth login in a browser
    3. `calendar_token.json` is saved under the memory dir for every later run

The token file is deliberately separate from Gmail's. The two services ask for
different scopes, and sharing one file means a calendar consent silently rewrites
the mail grant, or a mail token refuses to work for the calendar forever.

Scopes are the narrow pair, not `calendar`: `calendar.readonly` sees the events on
the calendars this account belongs to, and `calendar.events` edits those events.
Neither grants sharing changes, calendar-list deletion, or the account settings
that full `calendar` does, so a leaked token cannot rebuild the account.

Timezones: every timed value sent here is an RFC 3339 stamp whose offset was
computed from a named zone at that instant, paired with that zone's IANA key. A
wall time with no offset means the *user's* zone (config `CALENDAR_TIMEZONE`, else
the machine's, else UTC) -- reading "tomorrow 9" as 09:00 UTC is how an assistant
books a meeting six hours out and reports it as done.
"""

import os
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

import config as _cfg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")
TOKEN_FILE = _cfg.memory_path('calendar_token.json')

READ_SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]
WRITE_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
SCOPES = READ_SCOPES + WRITE_SCOPES

CALENDAR_ID = "primary"
DEFAULT_DURATION_MINUTES = 60
MAX_EVENTS = 25


# -- the user's zone ---------------------------------------------------------

def _local_zone_name():
    try:
        import tzlocal
        return str(tzlocal.get_localzone_name())
    except Exception:
        return ""


def _valid_zone(name):
    """`name` when `zoneinfo` can actually load it, else ''.

    A registry value can be a bare offset like "+08" or a stale spelling. Neither
    carries a future daylight-saving rule, and ZoneInfo raises on the first use of
    one, which would be a crash inside a tool call.
    """
    name = str(name or "").strip()
    if not name:
        return ""
    try:
        ZoneInfo(name)
    except Exception:
        return ""
    return name


def timezone_name():
    """The zone the user's day runs on: config first, then the machine, then UTC."""
    for candidate in (_cfg.get("CALENDAR_TIMEZONE", ""), _local_zone_name()):
        zone = _valid_zone(candidate)
        if zone:
            return zone
    return "UTC"


def _zone_key(dt):
    """The IANA name a datetime carries, or '' for a bare offset.

    `dt.tzname()` answers "SGT" and "BST". Those are abbreviations, not zone
    identifiers, and Google's `timeZone` field wants the IANA key, so the attribute
    ZoneInfo sets is the only correct source. An offset the caller typed themselves
    has no key to offer and the stamp alone carries it.
    """
    return str(getattr(dt.tzinfo, "key", "") or "")


# -- parsing -----------------------------------------------------------------

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHAPES = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S",
           "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H", "%Y-%m-%dT%H")


def parse_when(value, default_zone=None):
    """(aware datetime | date, is_all_day) from the text the caller was given.

    A bare date is an all-day marker, not midnight. A naive stamp is placed in
    `default_zone` (the user's zone unless told otherwise); a stamp that carries its
    own offset is honoured exactly, because "09:00-05:00" is a fact about someone
    else's morning and rewriting it moves their meeting.
    """
    raw = str(value or "").strip().replace("–", "-").replace("—", "-")
    if not raw:
        return None, False
    if _DATE_ONLY.match(raw):
        try:
            return date.fromisoformat(raw), True
        except ValueError:
            return None, False
    parsed = None
    for shape in _SHAPES:
        try:
            parsed = datetime.strptime(raw, shape)
            break
        except ValueError:
            continue
    if parsed is None:
        for text in (raw, raw.replace("Z", "+00:00")):
            try:
                parsed = datetime.fromisoformat(text)
                break
            except ValueError:
                continue
    if parsed is None:
        return None, False
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=ZoneInfo(default_zone or timezone_name())), False
    return parsed.replace(microsecond=0), False


# -- auth --------------------------------------------------------------------

def _grants_cover(creds, scopes):
    """True if the stored consent already includes every scope in `scopes`.

    Same reason as `gmail_tool._grants_cover`: passing `scopes` into
    `from_authorized_user_file` makes `creds.scopes` echo the request rather than
    the recorded grant, which turns a narrow token into an invisible permanent
    failure -- the read-only token would look write-capable and every write would
    answer 403 with nothing on disk to explain it.
    """
    granted = getattr(creds, "scopes", None)
    if not granted:
        return True
    return set(scopes).issubset(set(granted))


def _get_service(scopes=SCOPES):
    """An authenticated Calendar service, consenting only if the token is short."""
    creds = None
    if os.path.exists(TOKEN_FILE):
        try:
            creds = Credentials.from_authorized_user_file(TOKEN_FILE)
        except Exception:
            creds = None

    if creds and not _grants_cover(creds, scopes):
        creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds:
            if not os.path.exists(CREDENTIALS_FILE):
                raise RuntimeError(
                    f"credentials.json not found at {CREDENTIALS_FILE}. "
                    f"Download it from Google Cloud Console → Credentials, rename it "
                    f"to credentials.json, and put it in the AgentBot folder."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, scopes)
            creds = flow.run_local_server(port=0)
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, 'w', encoding='utf-8') as f:
            f.write(creds.to_json())

    return build("calendar", "v3", credentials=creds, cache_discovery=False)


# -- rendering ---------------------------------------------------------------

def aware(text):
    """An RFC 3339 stamp as an aware datetime, or None when it is not one.

    Public because `presence` compares event stamps: a reader that silently treated
    an unreadable start as "no meeting" would say the user is free during a call.
    """
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except Exception:
        return None


def describe_when(source):
    """One line for an event's time: the user's clock, plus the booked zone.

    A meeting held in another zone is shown twice rather than silently restated in
    local time, because "22:00" for a 09:00 New York sync reads like a mistake.
    """
    start_raw = source.get("start") or {}
    end_raw = source.get("end") or {}
    zone = timezone_name()
    if start_raw.get("date"):
        last = start_raw["date"]
        covered = end_raw.get("date", "")
        if covered:
            # Google reads `endDate` as the day after the event, so the day a caller
            # sees is one back from the field. A stray stamp must not turn the
            # rendered date into "2026-12-23T00:00:00".
            try:
                last = (date.fromisoformat(covered) - timedelta(days=1)).isoformat()
            except ValueError:
                last = covered
        single = last == start_raw["date"]
        return f"all day {start_raw['date']}" + ("" if single else f" to {last}")

    start = aware(start_raw.get("dateTime", ""))
    if not start:
        return start_raw.get("dateTime", "?") or "?"
    end = aware(end_raw.get("dateTime", ""))
    closing = f"-{end.strftime('%H:%M')}" if end else ""
    home = start.astimezone(ZoneInfo(zone))
    text = f"{home.strftime('%Y-%m-%d %H:%M')}{closing} {zone}"
    booked = start_raw.get("timeZone") or ""
    if booked and booked != zone:
        text += f" (= {start.strftime('%Y-%m-%d %H:%M')}{closing} {booked})"
    return text


def _line(event):
    summary = (event.get("summary") or "(no title)").replace("\n", " ").strip()
    where = (event.get("hangoutLink") or event.get("location") or "").strip()
    return (f"[{event.get('id', '?')}] {describe_when(event)}  {summary}"
            + (f"  —  {where}" if where else ""))


# -- reads -------------------------------------------------------------------

def _clamp(value, low, high, fallback):
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return fallback


def now_local():
    """The aware current instant in the user's zone.

    The only `now` a calendar value may be compared against: `datetime.now()` is
    naive-local, and subtracting it from a stamped event offset raises on the first
    comparison rather than answering quietly wrong.
    """
    return datetime.now(ZoneInfo(timezone_name()))


def fetch_events(count=10, days=14, query=""):
    """Raw upcoming event dicts, soonest first. Raises; the caller picks the shape.

    `list_events` and `search_events` render these into lines. `presence` reads the
    same dicts, because the stamps a formatted line drops are the whole answer there.
    """
    service = _get_service(READ_SCOPES)
    now = now_local()
    params = {"calendarId": CALENDAR_ID,
              "timeMin": now.isoformat(),
              "timeMax": (now + timedelta(days=days)).isoformat(),
              "maxResults": _clamp(count, 1, MAX_EVENTS, 10),
              "singleEvents": True, "orderBy": "startTime"}
    if query:
        params["q"] = str(query).strip()
    results = service.events().list(**params).execute()
    return results.get("items", []) or []


def list_events(count=10, days=14):
    """The next `count` events within `days` from now, soonest first."""
    count = _clamp(count, 1, MAX_EVENTS, 10)
    days = _clamp(days, 1, 365, 14)
    try:
        events = fetch_events(count=count, days=days)
    except HttpError as e:
        return f"ERROR: Calendar API: {e}"
    except Exception as e:
        return f"ERROR: {e}"
    if not events:
        return f"Nothing scheduled in the next {days} day(s)."
    return (f"{len(events)} event(s) in the next {days} day(s), times in "
            f"{timezone_name()}:\n" + "\n".join(_line(e) for e in events[:count]))


def search_events(query, days=60, count=10):
    """Upcoming events matching `query` against title, description and attendees."""
    if not str(query or "").strip():
        return "ERROR: calendar search needs a query."
    count = _clamp(count, 1, MAX_EVENTS, 10)
    days = _clamp(days, 1, 365, 60)
    try:
        events = fetch_events(count=count, days=days, query=query)
    except HttpError as e:
        return f"ERROR: Calendar API: {e}"
    except Exception as e:
        return f"ERROR: {e}"
    if not events:
        return f"No upcoming events matching '{query}'."
    return (f"{len(events)} match(es) for '{query}', times in "
            f"{timezone_name()}:\n" + "\n".join(_line(e) for e in events[:count]))


# -- writes ------------------------------------------------------------------

def _times_fields(start, end, all_day, zone):
    """The `start`/`end` pair the API takes, both RFC 3339 or both plain dates."""
    if all_day:
        # Dates in, dates out, both ends named: a caller who says "the 20th to the
        # 22nd" means three days, and `endDate` is exclusive, so the wire value is
        # one past the last day covered. Rendering subtracts it again, which is what
        # makes a booking read back the way it was asked for.
        first = start if isinstance(start, date) and not isinstance(start, datetime) \
            else start.date()
        if end is None:
            covered = first
        elif isinstance(end, datetime):
            covered = end.date()
        else:
            covered = end
        if covered < first:
            raise ValueError("the end is not after the start")
        return({"date": first.isoformat()},
               {"date": (covered + timedelta(days=1)).isoformat()})

    if start.tzinfo is None:
        start = start.replace(tzinfo=ZoneInfo(zone))
    if end is None:
        end = start + timedelta(minutes=DEFAULT_DURATION_MINUTES)
    elif end.tzinfo is None:
        end = end.replace(tzinfo=start.tzinfo)
    if end <= start:
        raise ValueError("the end is not after the start")
    start_zone, end_zone = _zone_key(start), _zone_key(end)
    start_field = {"dateTime": start.isoformat()}
    end_field = {"dateTime": end.isoformat()}
    if start_zone:
        start_field["timeZone"] = start_zone
    if end_zone:
        end_field["timeZone"] = end_zone
    return start_field, end_field


def _write_text(summary, start, end, location, notify):
    """The exact booking, shown before anything is asked or sent."""
    lines = [f'title: "{summary}"', f"when: {describe_when({'start': start, 'end': end})}",
             f"calendar: {CALENDAR_ID}",
             "invitations: " + ("yes, attendees are emailed" if notify
                                else "no, nobody is emailed")]
    if location:
        lines.insert(3, f"where: {location}")
    return "\n".join(lines)


def create_event(summary, start_text, end_text="", location="", description="",
                 notify=False, preview=False):
    """Book one event. Only the branch past `preview` writes to the calendar."""
    summary = str(summary or "").strip()
    zone = timezone_name()
    start, is_date = parse_when(start_text, zone)
    if not summary:
        return "ERROR: calendar create needs a summary (what the event is called)."
    if start is None:
        return ("ERROR: calendar create needs a start. Use '2026-12-20 09:00', "
                "'2026-12-20T09:00:00+08:00', or '2026-12-20' for an all-day event.")
    end, end_is_date = parse_when(end_text, zone)
    all_day = is_date or end_is_date
    try:
        start_field, end_field = _times_fields(start, end, all_day, zone)
    except ValueError as e:
        return f"ERROR: calendar create: {e}."

    if preview:
        # No service on purpose: a preview runs before the approval dialog, so it
        # must not need a token, let alone raise a browser for a write that will not
        # happen.
        return ("Not created -- this is exactly what would be booked:\n\n"
                + _write_text(summary, start_field, end_field, location, notify))
    try:
        service = _get_service(SCOPES)
    except Exception as e:
        return f"ERROR: {e}"

    body = {"summary": summary, "start": start_field, "end": end_field,
            "sendUpdates": "all" if notify else "none"}
    if str(location or "").strip():
        body["location"] = str(location).strip()
    if str(description or "").strip():
        body["description"] = str(description).strip()
    try:
        made = service.events().insert(calendarId=CALENDAR_ID, body=body,
                                       sendUpdates=body["sendUpdates"]).execute()
        return (f'Created "{made.get("summary", summary)}" on '
                f'{describe_when(made)} (event id {made.get("id")}, '
                f'calendar {CALENDAR_ID}).')
    except HttpError as e:
        return f"ERROR: Calendar API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def update_event(uid, summary=None, start_text=None, end_text=None, location=None,
                 description=None, notify=False, preview=False):
    """Change one event by id. Only the fields that are named are sent."""
    uid = str(uid or "").strip()
    if not uid:
        return "ERROR: calendar update needs an event id from a list or search line."
    zone = timezone_name()
    patch = {}
    for name, value in (("summary", summary), ("location", location),
                        ("description", description)):
        if value is not None and str(value).strip():
            patch[name] = str(value).strip()

    moving = start_text is not None or end_text is not None
    if moving and start_text is None:
        # Patching `end` alone against the stored start can invert the event, which
        # Google answers with a validation error the model would then re-guess at.
        return ("ERROR: calendar update needs the new start as well as the end. "
                "Pass both, in the user's zone if neither carries an offset.")
    if moving:
        start, is_date = parse_when(start_text, zone)
        if start is None:
            return ("ERROR: calendar update could not read that start. Use "
                    "'2026-12-20 09:00', '2026-12-20T09:00:00+08:00', or "
                    "'2026-12-20' for an all-day event.")
        end, end_is_date = parse_when(end_text, zone)
        try:
            start_field, end_field = _times_fields(start, end, is_date or end_is_date,
                                                   zone)
        except ValueError as e:
            return f"ERROR: calendar update: {e}."
        patch["start"], patch["end"] = start_field, end_field

    if not patch:
        return ("ERROR: calendar update names nothing to change. Give a summary, a "
                "start, a location or a description.")
    if preview:
        return ("Not changed -- this is exactly what would be sent:\n\n"
                + _update_text(uid, patch, notify))
    try:
        service = _get_service(SCOPES)
    except Exception as e:
        return f"ERROR: {e}"

    try:
        made = service.events().patch(calendarId=CALENDAR_ID, eventId=uid, body=patch,
                                      sendUpdates="all" if notify else "none").execute()
        return (f'Updated "{made.get("summary", uid)}" on '
                f'{describe_when(made)} (event id {made.get("id", uid)}, '
                f'calendar {CALENDAR_ID}).')
    except HttpError as e:
        return f"ERROR: Calendar API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def _update_text(uid, patch, notify):
    lines = [f"event: {uid}"]
    for name in ("summary", "location", "description"):
        if name in patch:
            lines.append(f"{name}: {patch[name]}")
    if "start" in patch:
        lines.append(f"when: {describe_when(patch)}")
    lines.append("invitations: " + ("yes, attendees are emailed" if notify
                                    else "no, nobody is emailed"))
    return "\n".join(lines)


if __name__ == "__main__":
    print(timezone_name())
    print(list_events(5, 30))
