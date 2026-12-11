"""Gmail library tests: what a saved token may claim, and what the outbound
calls actually put on the wire.

Nothing here touches the network. OAuth is patched at the module boundary and
the API resource is a recorder, so a real mailbox and a real consent prompt are
never needed to prove the wiring.
"""

import base64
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gmail_tool

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def token_blob(granted):
    """A token file Google would have written for the `granted` scopes."""
    info = {
        "token": "ya29.saved",
        "refresh_token": "1//saved",
        "client_id": "client.apps.googleusercontent.com",
        "client_secret": "secret",
        "token_uri": "https://oauth2.googleapis.com/token",
        # A future expiry keeps the token "valid", so the refresh path, which
        # would reach the network, never runs.
        "expiry": (datetime.now(UTC) + timedelta(hours=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
    }
    if granted is not None:
        info["scopes"] = list(granted)
    return json.dumps(info)


class AuthenticatedServiceTests(unittest.TestCase):
    """A saved token may only be trusted for the consent it actually recorded."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.token_path = os.path.join(holder.name, "gmail_token.json")
        self.patch = mock.patch.object(gmail_tool, "TOKEN_FILE", self.token_path)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def grant(self, granted):
        with open(self.token_path, "w", encoding="utf-8") as handle:
            handle.write(token_blob(granted))

    def fake_flow(self, granted):
        """An InstalledAppFlow whose consent hands back `granted` scopes."""
        creds = SimpleNamespace(valid=True, expired=False, scopes=list(granted),
                                refresh_token="1//consented",
                                to_json=lambda: token_blob(granted))
        flow = mock.Mock()
        flow.run_local_server.return_value = creds
        return flow, creds

    def serve(self, granted):
        """Patch OAuth and `build`; return the flow, the consented creds, the log."""
        flow, creds = self.fake_flow(granted)
        built = []

        def build(service, version, credentials=None, **kwargs):
            built.append(credentials)
            return SimpleNamespace(service=service, credentials=credentials)

        credentials_path = os.path.join(os.path.dirname(self.token_path),
                                        "credentials.json")
        with open(credentials_path, "w", encoding="utf-8") as handle:
            handle.write("{}")
        for patch in (
            mock.patch.object(gmail_tool, "CREDENTIALS_FILE", credentials_path),
            mock.patch.object(gmail_tool.InstalledAppFlow,
                              "from_client_secrets_file", return_value=flow),
            mock.patch.object(gmail_tool, "build", side_effect=build),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        return flow, creds, built

    def test_the_library_asks_for_the_scopes_outbound_mail_needs(self):
        # gmail.modify already covers reading, so asking for gmail.readonly as
        # well would widen the consent prompt for nothing.
        self.assertIn(SEND, gmail_tool.SCOPES)
        self.assertIn(MODIFY, gmail_tool.SCOPES)
        self.assertNotIn(READONLY, gmail_tool.SCOPES)

    def test_a_token_missing_a_requested_scope_is_reauthorized(self):
        # The trap this pins: Credentials.from_authorized_user_file(path, SCOPES)
        # makes creds.scopes echo the argument instead of the recorded consent, so
        # a read-only token looks send-capable forever and every send answers 403
        # with nothing on disk to explain it.
        self.grant([READONLY])
        flow, creds, built = self.serve(gmail_tool.SCOPES)
        service = gmail_tool._get_service()
        flow.run_local_server.assert_called_once_with(port=0)
        self.assertEqual(built, [creds])
        self.assertEqual(service.credentials, creds)

    def test_reauthorization_replaces_the_stale_token_on_disk(self):
        self.grant([READONLY])
        self.serve(gmail_tool.SCOPES)
        gmail_tool._get_service()
        recorded = json.loads(Path(self.token_path).read_text(encoding="utf-8"))
        self.assertIn(SEND, recorded["scopes"])

    def test_a_token_that_already_covers_the_scopes_is_not_reauthorized(self):
        self.grant(gmail_tool.SCOPES)
        flow, _creds, built = self.serve(gmail_tool.SCOPES)
        gmail_tool._get_service()
        flow.run_local_server.assert_not_called()
        self.assertEqual(len(built), 1)

    def test_a_token_that_records_no_scopes_is_not_reauthorized(self):
        # Older and hand-written tokens carry no scope list. Refusing them would
        # reopen the consent prompt on every call with no way to ever satisfy it,
        # so an unknown grant is trusted and the API gives the real answer.
        self.grant(None)
        flow, _, _ = self.serve(gmail_tool.SCOPES)
        gmail_tool._get_service()
        flow.run_local_server.assert_not_called()


class _Call:
    """A queued request: the client hands one back and the caller executes it."""

    def __init__(self, response):
        self.response = response

    def execute(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class _Api:
    """Records the calls the Gmail collections receive, in API call shape."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def users(self):
        return self

    def messages(self):
        return self

    def drafts(self):
        return self

    def send(self, **kwargs):
        self.calls.append(("messages.send", kwargs))
        return _Call(self.responses["send"])

    def create(self, **kwargs):
        self.calls.append(("drafts.create", kwargs))
        return _Call(self.responses["draft"])

    def get(self, **kwargs):
        self.calls.append(("messages.get", kwargs))
        return _Call(self.responses["get"])


def raw(api, op="messages.send"):
    """The RFC 2822 text carried by the first recorded call to `op`.

    Located by operation rather than by index because a reply reads the original
    message before it sends, so the send is not the first call.
    """
    for name, kwargs in api.calls:
        if name == op:
            return base64.urlsafe_b64decode(kwargs["body"]["raw"]).decode("utf-8")
    raise AssertionError(f"no recorded {op} call in {[n for n, _ in api.calls]}")


class SendTests(unittest.TestCase):
    def setUp(self):
        self.api = _Api({
            "send": {"id": "190sendid", "threadId": "190thread"},
            "draft": {"id": "190draftid",
                      "message": {"id": "190msgid"}},
            "get": {"id": "190orig", "threadId": "190thread",
                    "snippet": "",
                    "payload": {"headers": [
                        {"name": "From", "value": "Alice <alice@example.com>"},
                        {"name": "To", "value": "me@example.com"},
                        {"name": "Subject", "value": "Quarterly numbers"},
                        {"name": "Message-ID", "value": "<orig@example.com>"},
                    ], "body": {"data": "cmVhbCBib2R5"}},
                    "labelIds": ["INBOX"]},
        })
        patch = mock.patch.object(gmail_tool, "_get_service",
                                  return_value=self.api)
        patch.start()
        self.addCleanup(patch.stop)

    def test_send_encodes_an_rfc2822_message_and_reports_the_server_id(self):
        out = gmail_tool.send_email("bob@example.com", "Hi there", "The body.")
        self.assertEqual(self.api.calls[0][0], "messages.send")
        self.assertEqual(self.api.calls[0][1]["userId"], "me")
        headers = raw(self.api)
        self.assertIn("To: bob@example.com", headers)
        self.assertIn("Subject: Hi there", headers)
        self.assertIn("The body.", headers)
        self.assertIn("190sendid", out)
        self.assertIn("bob@example.com", out)

    def test_send_keeps_every_recipient_it_was_given(self):
        gmail_tool.send_email(
            ["bob@example.com", "carol@example.com"], "Two", "Body.",
            cc=["dave@example.com"], bcc="erin@example.com")
        headers = raw(self.api)
        for address in ("bob@example.com", "carol@example.com",
                        "dave@example.com"):
            self.assertIn(address, headers)
        # The Bcc has to survive into the header block: users.messages.send takes
        # only userId plus a Message body, and Google delivers "to the recipients
        # in the To, Cc, and Bcc headers", so a dropped line is a silent no-send.
        self.assertIn("Bcc: erin@example.com", headers)

    def test_send_without_a_recipient_never_reaches_the_api(self):
        out = gmail_tool.send_email("", "Subject", "Body.")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertEqual(self.api.calls, [])

    def test_a_send_preview_shows_the_wire_text_and_calls_nothing(self):
        # The approval dialog has to show what would actually leave the machine,
        # so the preview is the composed RFC 2822 text rather than a summary the
        # real send could disagree with.
        out = gmail_tool.send_email("bob@example.com", "Hi there", "The body.",
                                    cc="dave@example.com", preview=True)
        self.assertEqual(self.api.calls, [])
        self.assertIn("To: bob@example.com", out)
        self.assertIn("Cc: dave@example.com", out)
        self.assertIn("Subject: Hi there", out)
        self.assertIn("The body.", out)
        self.assertIn("not sent", out.lower())

    def test_a_refused_send_is_an_error_string_not_a_crash(self):
        # 403 is exactly what a consented-but-insufficient token answers with.
        refused = _Api({"send": HttpError(
            SimpleNamespace(status=403, reason="Forbidden"),
            b'{"error": {"message": "Insufficient Permission"}}')})
        with mock.patch.object(gmail_tool, "_get_service", return_value=refused):
            out = gmail_tool.send_email("bob@example.com", "Hi", "Body.")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("Insufficient Permission", out)


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.api = _Api({
            "send": {"id": "190sendid"},
            "draft": {"id": "190draftid", "message": {"id": "190msgid"}},
            "get": {"id": "190orig", "payload": {"headers": [], "body": {}}},
        })
        patch = mock.patch.object(gmail_tool, "_get_service",
                                  return_value=self.api)
        patch.start()
        self.addCleanup(patch.stop)

    def test_draft_creates_without_sending(self):
        out = gmail_tool.create_draft("bob@example.com", "Hello", "Body.")
        called = [name for name, _ in self.api.calls]
        self.assertIn("drafts.create", called)
        self.assertNotIn("messages.send", called)
        self.assertIn("190draftid", out)

    def test_a_draft_receipt_says_it_was_not_sent(self):
        # The agent must be able to claim "I drafted it" truthfully and never
        # read its own receipt as a send.
        out = gmail_tool.create_draft("bob@example.com", "Hello", "Body.")
        self.assertIn("not sent", out.lower())
        self.assertNotIn("Sent", out)


class ReplyTests(unittest.TestCase):
    def setUp(self):
        self.api = _Api({
            "send": {"id": "190replyid", "threadId": "190thread"},
            "draft": {"id": "190draftid", "message": {"id": "190msgid"}},
            "get": {"id": "190orig", "threadId": "190thread",
                    "payload": {"headers": [
                        {"name": "From", "value": "Alice <alice@example.com>"},
                        {"name": "Subject", "value": "Quarterly numbers"},
                        {"name": "Message-ID", "value": "<orig@example.com>"},
                        {"name": "References", "value": "<earlier@example.com>"},
                    ], "body": {"data": "cmVhbCBib2R5"}},
                    "snippet": "real body"},
        })
        patch = mock.patch.object(gmail_tool, "_get_service",
                                  return_value=self.api)
        patch.start()
        self.addCleanup(patch.stop)

    def test_reply_threads_to_the_original_and_answers_the_sender(self):
        out = gmail_tool.reply_to_email("190orig", "Here are the numbers.")
        headers = raw(self.api)
        self.assertIn("To: alice@example.com", headers)
        self.assertIn("Subject: Re: Quarterly numbers", headers)
        self.assertIn("In-Reply-To: <orig@example.com>", headers)
        self.assertIn("<earlier@example.com>", headers)
        self.assertIn("190replyid", out)

    def test_reply_quotes_the_original_text(self):
        gmail_tool.reply_to_email("190orig", "Here are the numbers.")
        body = raw(self.api).split("\r\n\r\n", 1)[-1]
        self.assertIn("Here are the numbers.", body)
        self.assertIn("real body", body)

    def test_a_reply_preview_reads_the_thread_but_never_sends(self):
        # A reply cannot be previewed from its arguments alone: the recipient, the
        # "Re:" subject and the quoted text all come from the original. Reading it
        # is safe, sending is not, so the preview leg must stop at the get.
        out = gmail_tool.reply_to_email("190orig", "Here are the numbers.",
                                        preview=True)
        self.assertEqual([name for name, _ in self.api.calls], ["messages.get"])
        self.assertIn("To: alice@example.com", out)
        self.assertIn("Re: Quarterly numbers", out)
        self.assertIn("real body", out)
        self.assertIn("not sent", out.lower())

    def test_reply_needs_a_body_before_it_reads_the_thread(self):
        out = gmail_tool.reply_to_email("190orig", "   ")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertEqual(self.api.calls, [])


if __name__ == "__main__":
    unittest.main()
