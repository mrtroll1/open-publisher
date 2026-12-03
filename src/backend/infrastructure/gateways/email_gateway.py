"""Email gateway — Gmail API for support inbox."""

from __future__ import annotations

import base64
import email
import logging
import threading
import time
from email.mime.text import MIMEText

import httplib2
from google.auth.exceptions import TransportError
from googleapiclient.discovery import build

from backend.config import EMAIL_ADDRESS, get_gmail_creds
from backend.config import EMAIL_LOOKBACK as _LOOKBACK
from backend.config import EMAIL_POLL_INTERVAL as _POLL_INTERVAL
from backend.infrastructure.gateways.email_utils import parse_email_message
from backend.models import IncomingEmail

logger = logging.getLogger(__name__)

# The connection, not Gmail's answer: the cached client keeps a socket the far end may have closed
# (Broken pipe, SSL EOF). HttpError — Gmail said no — is not one of these.
NETWORK_ERRORS = (OSError, httplib2.HttpLib2Error, TransportError)


class EmailGateway:
    """Wraps Gmail API for the support inbox."""

    def __init__(self):
        self._service = None
        self._lock = threading.Lock()

    def _gmail(self):
        if self._service is None:
            creds = get_gmail_creds()
            self._service = build("gmail", "v1", credentials=creds)
        return self._service

    def _call(self, request):
        """Run request(gmail). On a network error drop the cached client and try once more with a new one.

        Only for requests that are safe to repeat. One call at a time: httplib2 is not thread-safe.
        """
        with self._lock:
            try:
                return request(self._gmail()).execute()
            except NETWORK_ERRORS as e:
                self._service = None
                logger.warning("Gmail network error, retrying with a new client: %r", e)
            return self._once(request)

    def _once(self, request):
        """Run request(gmail) on a new connection, never repeating it."""
        self._service = None
        try:
            return request(self._gmail()).execute()
        except NETWORK_ERRORS:
            self._service = None
            raise

    def list_unread_ids(self) -> list[str]:
        """Ids of the unread messages within the lookback window, oldest first."""
        ids: list[str] = []
        page_token = None
        while True:
            resp = self._call(lambda gmail, token=page_token: gmail.users().messages().list(
                userId="me", q=f"is:unread newer_than:{_LOOKBACK}", pageToken=token,
            ))
            ids += [m["id"] for m in resp.get("messages", [])]
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        ids.reverse()  # Gmail lists newest first
        return ids

    def fetch(self, uid: str) -> IncomingEmail:
        raw_resp = self._call(lambda gmail: gmail.users().messages().get(
            userId="me", id=uid, format="raw",
        ))
        raw_bytes = base64.urlsafe_b64decode(raw_resp["raw"])
        return parse_email_message(uid, email.message_from_bytes(raw_bytes))

    def mark_read(self, uid: str) -> None:
        """Remove UNREAD label from a message."""
        self._call(lambda gmail: gmail.users().messages().modify(
            userId="me", id=uid, body={"removeLabelIds": ["UNREAD"]},
        ))

    def send_reply(
        self, to: str, subject: str, body: str, in_reply_to: str = "", from_addr: str = ""
    ) -> None:
        """Send an email reply via Gmail API."""
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"] = from_addr or EMAIL_ADDRESS
        msg["To"] = to
        if subject.startswith(("Re:", "Fwd:", "Fw:")):
            msg["Subject"] = subject
        else:
            msg["Subject"] = f"Re: {subject}"
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        # Never repeated: a network error can come after Gmail has already taken the letter.
        # A new connection instead, so that a stale socket is not what fails it.
        with self._lock:
            self._once(lambda gmail: gmail.users().messages().send(
                userId="me", body={"raw": raw},
            ))
        logger.info("Sent reply to %s: %s", to, subject)

    def idle_wait(self, timeout: int = 300) -> bool:
        """Poll for new unread mail. Just sleeps — actual check happens in fetch_unread."""
        time.sleep(min(timeout, _POLL_INTERVAL))
        return True

    _parse = staticmethod(parse_email_message)
