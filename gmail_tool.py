"""
Gmail reader and sender - uses Gmail REST API over HTTPS (port 443).

Works on any network, unlike the old IMAP version which needed port 993.

Setup (one time):
1. Place credentials.json (from Google Cloud Console) in the AgentBot folder
2. First run of any Gmail function opens a browser for OAuth login
3. token.json is saved automatically for all future runs
4. A token saved before send was added gets a fresh consent prompt on first use,
   because the recorded grant is narrower than SCOPES

Requires: pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client
"""

import os
import base64
import re
from datetime import datetime

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Where credentials.json lives (same folder as agent.py)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")

# Where the saved login token goes
import config as _cfg
TOKEN_FILE = _cfg.memory_path('gmail_token.json')

# Scopes - gmail.modify already covers reading (and marking read / trashing), so
# gmail.readonly would add nothing but a wider consent prompt. gmail.send is
# separate and additive: without it every send answers 403.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]


def _grants_cover(creds):
    """True if the token's recorded consent covers every scope we ask for.

    The scopes argument must stay off `from_authorized_user_file` for this to
    mean anything: passing it makes creds.scopes echo the request instead of the
    grant, which turns a read-only token into a permanently, invisibly
    send-incapable one. A token that records no scopes at all is trusted, since
    refusing an unknown grant would reopen the consent prompt on every call with
    no way to ever satisfy it -- the API gives the real answer instead.
    """
    granted = getattr(creds, "scopes", None)
    if not granted:
        return True
    return set(SCOPES).issubset(set(granted))


def _get_service():
    """Return an authenticated Gmail API service."""
    creds = None

    # Load saved token if it exists
    if os.path.exists(TOKEN_FILE):
        try:
            creds = Credentials.from_authorized_user_file(TOKEN_FILE)
        except Exception:
            creds = None

    if creds and not _grants_cover(creds):
        # Consent is narrower than the scopes we ask for, so the saved token
        # cannot do the job; the refresh below would keep it valid forever.
        creds = None

    # If no valid token, do the OAuth flow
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
                    f"Download it from Google Cloud Console → Credentials, rename it to "
                    f"credentials.json, and put it in the AgentBot folder."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)

        # Save token
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, 'w', encoding='utf-8') as f:
            f.write(creds.to_json())

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _header(headers, name):
    """Get a header value by name from a message's header list."""
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _decode_body(payload):
    """Recursively extract plain-text body from a Gmail message payload."""
    if "parts" in payload:
        # Prefer text/plain
        for part in payload["parts"]:
            mime = part.get("mimeType", "")
            if mime == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
        # Fallback: recurse
        for part in payload["parts"]:
            result = _decode_body(part)
            if result:
                return result
        return ""
    else:
        data = payload.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
        return ""


def check_unread(count=5):
    """Return the most recent N unread emails (subject, from, date)."""
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        results = service.users().messages().list(
            userId="me", q="is:unread", maxResults=count
        ).execute()

        messages = results.get("messages", [])
        if not messages:
            return "No unread emails."

        lines = []
        for msg_ref in messages:
            msg = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["Subject", "From", "Date"]
            ).execute()

            headers = msg.get("payload", {}).get("headers", [])
            subject = _header(headers, "Subject") or "(no subject)"
            sender = _header(headers, "From")
            date = _header(headers, "Date")

            # Format date nicely
            try:
                dt = datetime.strptime(date.split(" (")[0].strip(),
                                       "%a, %d %b %Y %H:%M:%S %z")
                date_short = dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                date_short = date[:30]

            lines.append(f"[{msg_ref['id']}] {subject}  —  {sender}  ({date_short})")

        return f"{len(lines)} unread email(s):\n" + "\n".join(lines)
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def read_email(uid):
    """Read the full body of an email by ID (the [xxxxx] part from check_unread)."""
    if not uid or not uid.strip():
        return "ERROR: gmail_read needs an email ID."
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        msg = service.users().messages().get(
            userId="me", id=uid.strip(), format="full"
        ).execute()

        payload = msg.get("payload", {})
        headers = payload.get("headers", [])
        subject = _header(headers, "Subject") or "(no subject)"
        sender = _header(headers, "From")
        to = _header(headers, "To")
        date = _header(headers, "Date")

        body = _decode_body(payload)
        if not body:
            body = "(no plain-text body — message may be HTML-only)"

        body = body.strip()[:3000]
        return f"From: {sender}\nTo: {to}\nDate: {date}\nSubject: {subject}\n\n{body}"
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def search_emails(query, count=5):
    """Search emails by keyword. Uses Gmail's own search syntax."""
    if not query or not query.strip():
        return "ERROR: gmail_search needs a keyword."
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        results = service.users().messages().list(
            userId="me", q=query.strip(), maxResults=count
        ).execute()

        messages = results.get("messages", [])
        if not messages:
            return f"No emails matching '{query}'."

        lines = []
        for msg_ref in messages:
            msg = service.users().messages().get(
                userId="me", id=msg_ref["id"], format="metadata",
                metadataHeaders=["Subject", "From", "Date"]
            ).execute()

            headers = msg.get("payload", {}).get("headers", [])
            subject = _header(headers, "Subject") or "(no subject)"
            sender = _header(headers, "From")
            date = _header(headers, "Date")

            try:
                dt = datetime.strptime(date.split(" (")[0].strip(),
                                       "%a, %d %b %Y %H:%M:%S %z")
                date_short = dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                date_short = date[:30]

            lines.append(f"[{msg_ref['id']}] {subject}  —  {sender}  ({date_short})")

        return f"{len(lines)} match(es) for '{query}':\n" + "\n".join(lines)
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def _addresses(value):
    """Normalize a recipient argument (str or list) into a list of addresses."""
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def _email_of(value):
    """The bare address from a header like 'Alice <alice@example.com>'."""
    match = re.search(r"<([^<>\s]+)>", value or "")
    return match.group(1) if match else (value or "").strip()


def _compose(to, subject, body, cc=None, bcc=None,
             in_reply_to=None, references=None):
    """The RFC 2822 text of an outbound message.

    Gmail delivers "to the recipients in the To, Cc, and Bcc headers", so this
    text is the recipient list: a header dropped here is a silent no-send.
    """
    lines = [f"To: {', '.join(to)}"]
    if cc:
        lines.append(f"Cc: {', '.join(cc)}")
    if bcc:
        lines.append(f"Bcc: {', '.join(bcc)}")
    lines.append(f"Subject: {subject}")
    if in_reply_to:
        lines.append(f"In-Reply-To: {in_reply_to}")
    if references:
        lines.append(f"References: {references}")
    lines += ["MIME-Version: 1.0", 'Content-Type: text/plain; charset="UTF-8"']
    return "\r\n".join(lines) + "\r\n\r\n" + body


def _message(text, thread_id=None):
    """Encode composed text as the Message body the API takes."""
    message = {"raw": base64.urlsafe_b64encode(
        text.encode("utf-8")).decode("ascii")}
    if thread_id:
        message["threadId"] = thread_id
    return message


def _preview(text):
    # Capped because a preview travels into the model's context, where the body
    # it is quoting can be arbitrarily long.
    shown = text if len(text) <= 1500 else text[:1500] + "\n... (truncated)"
    return ("Not sent — this is exactly what would go out:\n\n" + shown)


def send_email(to, subject, body, cc=None, bcc=None, preview=False):
    """Send an email right now. Irreversible: it leaves this machine."""
    to, cc, bcc = _addresses(to), _addresses(cc), _addresses(bcc)
    if not to:
        return "ERROR: gmail_send needs at least one recipient."
    text = _compose(to, subject, body, cc=cc, bcc=bcc)
    if preview:
        # No service here on purpose: previewing must not need a token, let alone
        # open a consent prompt.
        return _preview(text)
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        sent = service.users().messages().send(
            userId="me", body=_message(text)).execute()
        everyone = ", ".join(to + cc + bcc)
        return (f"Sent to {everyone} "
                f"(message id {sent.get('id')}, thread {sent.get('threadId')}).")
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def create_draft(to, subject, body, cc=None, bcc=None):
    """Save a draft in Gmail. Nothing leaves the mailbox until it is sent."""
    to, cc, bcc = _addresses(to), _addresses(cc), _addresses(bcc)
    if not to:
        return "ERROR: gmail_draft needs at least one recipient."
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        draft = service.users().drafts().create(
            userId="me",
            body={"message": _message(_compose(to, subject, body, cc=cc, bcc=bcc))}
        ).execute()
        return (f"Draft {draft.get('id')} for {', '.join(to + cc + bcc)} is in Gmail. "
                f"It was not sent and nothing reached the recipients.")
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


def reply_to_email(uid, body, preview=False):
    """Reply to an email by ID (the [xxxxx] part from check_unread). Sends it."""
    if not uid or not str(uid).strip():
        return "ERROR: gmail_reply needs an email ID."
    if not body or not str(body).strip():
        return "ERROR: gmail_reply needs a reply body."
    try:
        service = _get_service()
    except Exception as e:
        return f"ERROR: {e}"

    try:
        msg = service.users().messages().get(
            userId="me", id=str(uid).strip(), format="full"
        ).execute()
        payload = msg.get("payload", {})
        headers = payload.get("headers", [])

        target = [_email_of(addr) for addr in
                  _addresses(_header(headers, "Reply-To") or _header(headers, "From"))]
        if not target:
            return "ERROR: gmail_reply: the original has no sender address to answer."

        subject = _header(headers, "Subject")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        original_id = _header(headers, "Message-ID")
        references = " ".join(
            part for part in (_header(headers, "References"), original_id) if part)

        quoted = _decode_body(payload).strip()
        full_body = str(body).rstrip()
        if quoted:
            full_body += "\n\n--- original ---\n" + "\n".join(
                f"> {line}" for line in quoted.splitlines())

        text = _compose(target, subject, full_body, in_reply_to=original_id,
                        references=references)
        if preview:
            # Reading the thread is harmless; the send is not, so the preview stops
            # here and shows the reply exactly as it would go out.
            return _preview(text)
        sent = service.users().messages().send(
            userId="me",
            body=_message(text, thread_id=msg.get("threadId"))
        ).execute()
        return (f"Replied to {', '.join(target)} "
                f"(message id {sent.get('id')}, thread {sent.get('threadId')}).")
    except HttpError as e:
        return f"ERROR: Gmail API: {e}"
    except Exception as e:
        return f"ERROR: {e}"


if __name__ == "__main__":
    print("Testing Gmail API...")
    print()
    print(check_unread(3))