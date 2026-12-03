"""Gmail gateway — which letters a poll asks for, and does it survive a dead connection?"""

import base64
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError

from backend.infrastructure.gateways.email_gateway import EmailGateway

_GW = "backend.infrastructure.gateways.email_gateway"


@pytest.fixture
def gateway():
    """make(*services) → a gateway whose Gmail client is built anew from `services`, one per build."""
    with patch(f"{_GW}.build") as build, patch(f"{_GW}.get_gmail_creds"):
        def make(*services):
            build.side_effect = list(services)
            return EmailGateway()
        yield make


def _list(service):
    return service.users.return_value.messages.return_value.list


def _send(service):
    return service.users.return_value.messages.return_value.send.return_value.execute


def test_unread_ids_are_asked_by_days_and_come_oldest_first(gateway):
    service = MagicMock()
    _list(service).return_value.execute.side_effect = [
        {"messages": [{"id": "newest"}, {"id": "mid"}], "nextPageToken": "p2"},
        {"messages": [{"id": "oldest"}]},
    ]

    assert gateway(service).list_unread_ids() == ["oldest", "mid", "newest"]
    first, second = _list(service).call_args_list
    assert first.kwargs["q"] == "is:unread newer_than:3d"
    assert (first.kwargs["pageToken"], second.kwargs["pageToken"]) == (None, "p2")


def test_empty_inbox_gives_no_ids(gateway):
    service = MagicMock()
    _list(service).return_value.execute.return_value = {"resultSizeEstimate": 0}

    assert gateway(service).list_unread_ids() == []


def test_fetch_parses_the_raw_letter(gateway):
    raw = b"From: Reader <r@x.io>\r\nTo: support@x.io\r\nSubject: Help\r\nMessage-ID: <m1>\r\n\r\nHello"
    service = MagicMock()
    service.users.return_value.messages.return_value.get.return_value.execute.return_value = {
        "raw": base64.urlsafe_b64encode(raw).decode()}

    email = gateway(service).fetch("g1")

    assert (email.uid, email.from_addr, email.subject, email.body) == ("g1", "r@x.io", "Help", "Hello")


def test_dead_connection_gets_a_new_client_and_one_retry(gateway):
    stale, fresh = MagicMock(), MagicMock()
    _list(stale).return_value.execute.side_effect = BrokenPipeError(32, "Broken pipe")
    _list(fresh).return_value.execute.return_value = {"messages": [{"id": "a"}]}

    assert gateway(stale, fresh).list_unread_ids() == ["a"]


def test_client_is_dropped_when_the_retry_fails_too(gateway):
    stale, also_dead, fresh = MagicMock(), MagicMock(), MagicMock()
    _list(stale).return_value.execute.side_effect = BrokenPipeError(32, "Broken pipe")
    _list(also_dead).return_value.execute.side_effect = ConnectionResetError()
    _list(fresh).return_value.execute.return_value = {}
    gw = gateway(stale, also_dead, fresh)

    with pytest.raises(ConnectionResetError):
        gw.list_unread_ids()
    assert gw.list_unread_ids() == []


def test_gmail_refusal_is_not_retried(gateway):
    service = MagicMock()
    _list(service).return_value.execute.side_effect = HttpError(MagicMock(status=403), b"forbidden")

    with pytest.raises(HttpError):
        gateway(service).list_unread_ids()
    assert _list(service).return_value.execute.call_count == 1


def test_send_goes_over_a_new_connection_not_the_cached_one(gateway):
    cached, fresh = MagicMock(), MagicMock()
    _list(cached).return_value.execute.return_value = {}
    gw = gateway(cached, fresh)
    gw.list_unread_ids()

    gw.send_reply("r@x.io", "Help", "answer")

    _send(cached).assert_not_called()
    _send(fresh).assert_called_once()


@pytest.mark.parametrize("error", [BrokenPipeError(32, "Broken pipe"), TimeoutError()])
def test_send_is_never_repeated_the_letter_may_have_gone(gateway, error):
    first, second = MagicMock(), MagicMock()
    _send(first).side_effect = error

    with pytest.raises(type(error)):
        gateway(first, second).send_reply("r@x.io", "Help", "answer")
    _send(second).assert_not_called()
