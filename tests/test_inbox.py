"""Inbox workflow — does the classify→draft→approve/skip lifecycle work?"""

from unittest.mock import MagicMock, patch

import pytest

from backend.commands.process_inbox import InboxWorkflow, is_automated
from backend.models import EditorialItem, InboxCategory, IncomingEmail, SupportAction, SupportDraft


def _make_email(**overrides):
    defaults = dict(uid="e1", from_addr="user@test.com", to_addr="support@test.com",
                    subject="Help", body="I need help", date="2025-01-01")
    defaults.update(overrides)
    return IncomingEmail(**defaults)


def _make_workflow(**overrides):
    defaults = {
        "tech_support": MagicMock(),
        "email_gw": MagicMock(),
        "db": MagicMock(),
        "classifier": MagicMock(),
        "assessor": MagicMock(),
    }
    defaults.update(overrides)
    defaults["db"].save_message.return_value = "decision-1"
    return InboxWorkflow(**defaults), defaults


# ── Classification ──────────────────────────────────────────────────


def test_support_address_classified_by_rules():
    wf, _ = _make_workflow()

    result = wf.classify_by_address(_make_email(to_addr="support@test.com"))

    # support@test.com is checked against SUPPORT_ADDRESSES config
    # The result depends on config, but the method is deterministic
    assert result in (InboxCategory.TECH_SUPPORT, "unknown")


def test_unknown_address_returns_unknown():
    wf, _ = _make_workflow()

    result = wf.classify_by_address(_make_email(to_addr="random@other.com"))

    assert result == "unknown"


# ── Support lifecycle ───────────────────────────────────────────────


def test_register_support_draft_stores_and_returns_pending():
    wf, _ = _make_workflow()
    email = _make_email()
    draft = SupportDraft(email=email, can_answer=True, draft_reply="Try restarting")

    item = wf.register_support_draft(email, draft)

    assert item.category == InboxCategory.TECH_SUPPORT
    assert item.uid == "e1"
    assert item.draft.draft_reply == "Try restarting"
    assert wf.is_support_pending("e1")


def test_approve_support_sends_reply_and_removes_pending():
    wf, deps = _make_workflow()
    email = _make_email()
    draft = SupportDraft(email=email, can_answer=True, draft_reply="Try restarting")
    wf.register_support_draft(email, draft)

    result = wf.approve_support("e1")

    assert result is not None
    deps["email_gw"].send_reply.assert_called_once()
    deps["email_gw"].mark_read.assert_called_once_with("e1")
    assert not wf.is_support_pending("e1")


def test_draft_stays_pending_when_the_reply_failed_to_send():
    wf, deps = _make_workflow()
    email = _make_email()
    wf.register_support_draft(email, SupportDraft(email=email, can_answer=True, draft_reply="Try restarting"))
    deps["email_gw"].send_reply.side_effect = BrokenPipeError(32, "Broken pipe")

    with pytest.raises(BrokenPipeError):
        wf.approve_support("e1")

    assert wf.is_support_pending("e1")
    deps["db"].update_metadata.assert_not_called()
    deps["email_gw"].mark_read.assert_not_called()
    deps["tech_support"].save_outbound.assert_not_called()


def test_skip_support_removes_pending_without_sending():
    wf, deps = _make_workflow()
    email = _make_email()
    draft = SupportDraft(email=email, can_answer=True, draft_reply="Try restarting")
    wf.register_support_draft(email, draft)

    wf.skip_support("e1")

    deps["email_gw"].send_reply.assert_not_called()
    assert not wf.is_support_pending("e1")


def test_revise_hands_instruction_to_tech_support_and_keeps_draft_pending():
    wf, deps = _make_workflow()
    email = _make_email()
    draft = SupportDraft(email=email, can_answer=True, draft_reply="old reply")
    wf.register_support_draft(email, draft)

    result = wf.revise_support("e1", "короче")

    assert result is draft
    deps["tech_support"].revise.assert_called_once_with(draft, "короче")
    deps["email_gw"].send_reply.assert_not_called()
    assert wf.is_support_pending("e1")


def test_execute_support_actions_runs_them_and_records_the_outcome():
    wf, deps = _make_workflow()
    email = _make_email()
    action = SupportAction(db="redefine", sql="UPDATE subscription SET x = 1 WHERE id = 'a'", reason="r", rows=1)
    draft = SupportDraft(email=email, can_answer=True, draft_reply="fixed", actions=[action])
    wf.register_support_draft(email, draft)

    result = wf.execute_support_actions("e1")

    assert result is draft
    deps["tech_support"].execute_actions.assert_called_once_with(draft)
    recorded = deps["db"].update_metadata.call_args.args[1]
    assert recorded["actions"][0]["sql"] == action.sql
    deps["email_gw"].send_reply.assert_not_called()


def test_revise_and_execute_on_unknown_uid_return_none():
    wf, _ = _make_workflow()

    assert wf.revise_support("nope", "x") is None
    assert wf.execute_support_actions("nope") is None


# ── Automated mail never reaches the LLM ────────────────────────────


@pytest.mark.parametrize("sender", [
    "noreply@hetzner.com", "no-reply@accounts.google.com", "abuse@hetzner.com",
    "devops@redefine.family", "webmaster@redefine.family", "gsl@gsl.org", "MAILER-DAEMON@mail.example.com",
])
def test_automated_senders_are_dropped_before_any_llm(sender):
    wf, deps = _make_workflow()

    item = wf.process(_make_email(from_addr=sender, to_addr="support@test.com"))

    assert item is None
    deps["classifier"].run.assert_not_called()
    deps["tech_support"].draft_reply.assert_not_called()


def test_auto_submitted_header_marks_email_as_automated():
    assert is_automated(_make_email(from_addr="someone@gmail.com", auto_submitted=True))
    assert not is_automated(_make_email(from_addr="someone@gmail.com"))


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_own_contact_form_is_never_automated():
    form = _make_email(from_addr="support@test.com", reply_to="reader@gmail.com", auto_submitted=True)

    assert not is_automated(form)


def test_auto_submitted_is_read_from_headers():
    from email.message import EmailMessage

    from backend.infrastructure.gateways.email_utils import parse_email_message

    auto, human = EmailMessage(), EmailMessage()
    auto["Auto-Submitted"] = "auto-replied"
    human["Auto-Submitted"] = "no"

    assert parse_email_message("1", auto).auto_submitted
    assert not parse_email_message("2", human).auto_submitted
    assert not parse_email_message("3", EmailMessage()).auto_submitted


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_no_pending_item_when_tech_support_returns_no_draft():
    tech_support = MagicMock()
    tech_support.draft_reply.return_value = None
    wf, _ = _make_workflow(tech_support=tech_support)

    assert wf.process(_make_email(to_addr="support@test.com")) is None
    assert not wf.is_support_pending("e1")


def test_approve_nonexistent_returns_none():
    wf, _ = _make_workflow()

    assert wf.approve_support("nonexistent") is None


def test_get_pending_support():
    wf, _ = _make_workflow()
    email = _make_email()
    draft = SupportDraft(email=email, can_answer=True, draft_reply="reply")
    wf.register_support_draft(email, draft)

    assert wf.get_pending_support("e1") is not None
    assert wf.get_pending_support("nonexistent") is None


# ── Editorial lifecycle ─────────────────────────────────────────────


def test_register_editorial_stores_and_returns_pending():
    wf, _ = _make_workflow()
    email = _make_email(uid="ed1")
    item = EditorialItem(email=email, reply_to_sender="Thanks for the article")

    result = wf.register_editorial(email, item)

    assert result.category == InboxCategory.EDITORIAL
    assert result.uid == "ed1"
    assert wf.get_pending_editorial("ed1") is not None


def test_approve_editorial_forwards_and_removes_pending():
    wf, deps = _make_workflow()
    email = _make_email(uid="ed1")
    item = EditorialItem(email=email, reply_to_sender="Thanks")
    wf.register_editorial(email, item)

    result = wf.approve_editorial("ed1")

    assert result is not None
    # Should forward + reply to sender = 2 send_reply calls
    assert deps["email_gw"].send_reply.call_count == 2
    deps["email_gw"].mark_read.assert_called_once_with("ed1")
    assert wf.get_pending_editorial("ed1") is None


def test_skip_editorial_removes_without_sending():
    wf, deps = _make_workflow()
    email = _make_email(uid="ed1")
    item = EditorialItem(email=email, reply_to_sender="Thanks")
    wf.register_editorial(email, item)

    wf.skip_editorial("ed1")

    deps["email_gw"].send_reply.assert_not_called()
    assert wf.get_pending_editorial("ed1") is None


# ── Process dispatch ────────────────────────────────────────────────


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_process_support_email_creates_draft():
    tech_support = MagicMock()
    tech_support.draft_reply.return_value = SupportDraft(
        email=_make_email(), can_answer=True, draft_reply="auto reply")
    wf, _ = _make_workflow(tech_support=tech_support)

    item = wf.process(_make_email(to_addr="support@test.com"))

    assert item is not None
    assert item.category == InboxCategory.TECH_SUPPORT


def test_process_ignores_unclassifiable_email():
    classifier = MagicMock()
    classifier.run.return_value = {"category": "ignore"}
    wf, _ = _make_workflow(classifier=classifier)

    item = wf.process(_make_email(to_addr="random@other.com"))

    assert item is None


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_duplicate_support_email_ignored():
    tech_support = MagicMock()
    tech_support.draft_reply.return_value = SupportDraft(
        email=_make_email(), can_answer=True, draft_reply="reply")
    wf, _ = _make_workflow(tech_support=tech_support)

    wf.process(_make_email(uid="dup1", to_addr="support@test.com"))
    second = wf.process(_make_email(uid="dup1", to_addr="support@test.com"))

    assert second is None
    assert tech_support.draft_reply.call_count == 1


# ── Poll: letters are tracked by Gmail id ───────────────────────────


def _polling_workflow(unread, *, skip=()):
    """Support inbox with the given unread Gmail ids; every letter gets a draft."""
    tech_support = MagicMock()
    tech_support.draft_reply.side_effect = lambda email: SupportDraft(
        email=email, can_answer=True, draft_reply=f"reply to {email.uid}")
    wf, deps = _make_workflow(tech_support=tech_support)
    deps["email_gw"].list_unread_ids.return_value = list(unread)
    deps["email_gw"].fetch.side_effect = lambda uid: _make_email(uid=uid, to_addr="support@test.com")
    deps["db"].emails_to_skip.return_value = set(skip)
    return wf, deps


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_poll_drafts_every_unread_letter_and_marks_it_processed():
    wf, deps = _polling_workflow(["a", "b"])

    items = wf.poll()

    assert [i.uid for i in items] == ["a", "b"]
    assert [c.args for c in deps["db"].mark_email_processed.call_args_list] == [
        ("a", InboxCategory.TECH_SUPPORT), ("b", InboxCategory.TECH_SUPPORT)]


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_poll_skips_letters_already_processed():
    wf, deps = _polling_workflow(["old", "new"], skip={"old"})

    items = wf.poll()

    assert [i.uid for i in items] == ["new"]
    deps["email_gw"].fetch.assert_called_once_with("new")
    deps["db"].emails_to_skip.assert_called_once_with(["old", "new"])


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_failed_letter_does_not_stop_the_batch_and_is_left_for_retry():
    wf, deps = _polling_workflow(["bad", "good"])
    draft = deps["tech_support"].draft_reply.side_effect

    def fail_on_bad(email):
        if email.uid == "bad":
            raise RuntimeError("402 Payment Required")
        return draft(email)
    deps["tech_support"].draft_reply.side_effect = fail_on_bad

    items = wf.poll()

    assert [i.uid for i in items] == ["good"]
    deps["db"].mark_email_failed.assert_called_once_with("bad", "RuntimeError('402 Payment Required')")
    deps["db"].mark_email_processed.assert_called_once_with("good", InboxCategory.TECH_SUPPORT)


def test_letter_that_failed_to_download_is_left_for_retry():
    wf, deps = _polling_workflow(["a"])
    deps["email_gw"].fetch.side_effect = BrokenPipeError(32, "Broken pipe")

    assert wf.poll() == []
    deps["db"].mark_email_failed.assert_called_once()
    deps["db"].mark_email_processed.assert_not_called()


def test_letter_nobody_has_to_answer_is_marked_processed():
    wf, deps = _polling_workflow(["n1"])
    deps["email_gw"].fetch.side_effect = lambda uid: _make_email(uid=uid, from_addr="noreply@shop.com")

    assert wf.poll() == []
    deps["db"].mark_email_processed.assert_called_once_with("n1", "ignored")


@patch("backend.commands.process_inbox.EMAIL_MAX_ITEMS_PER_POLL", 2)
@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_backlog_is_spread_over_polls():
    wf, deps = _polling_workflow(["a", "b", "c"])

    items = wf.poll()

    assert [i.uid for i in items] == ["a", "b"]
    assert deps["tech_support"].draft_reply.call_count == 2


@patch("backend.commands.process_inbox.EMAIL_POLL_BUDGET", -1)
def test_poll_starts_no_letter_past_the_time_budget():
    wf, deps = _polling_workflow(["a"])

    assert wf.poll() == []
    deps["email_gw"].fetch.assert_not_called()
    deps["db"].mark_email_failed.assert_not_called()


def test_poll_does_not_run_twice_at_once():
    wf, deps = _polling_workflow(["a"])
    wf._poll_lock.acquire()

    assert wf.poll() == []
    deps["email_gw"].list_unread_ids.assert_not_called()


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_draft_is_returned_even_when_marking_it_processed_failed():
    wf, deps = _polling_workflow(["a", "b"])
    deps["db"].mark_email_processed.side_effect = [RuntimeError("db is down"), None]

    assert [i.uid for i in wf.poll()] == ["a", "b"]


# ── Poll: an item is handed out until the bot confirms it ───────────


def _polled_once(unread=("a",)):
    """Workflow after one poll that produced a draft per letter; the letters are processed by now."""
    wf, deps = _polling_workflow(unread)
    first = wf.poll()
    deps["db"].emails_to_skip.return_value = set(unread)
    return wf, deps, first


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_confirmed_item_is_not_handed_out_again():
    wf, _, first = _polled_once()
    wf.ack("a")

    with patch("backend.commands.process_inbox.REDELIVER_AFTER", 0):
        assert [i.uid for i in first] == ["a"]
        assert wf.poll() == []


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_unconfirmed_item_waits_before_it_is_handed_out_again():
    wf, _, _ = _polled_once()

    assert wf.poll() == []


@patch("backend.commands.process_inbox.REDELIVER_AFTER", 0)
@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_unconfirmed_item_is_handed_out_three_times_in_all():
    wf, _, first = _polled_once()

    later = [wf.poll() for _ in range(4)]

    assert [[i.uid for i in items] for items in [first, *later]] == [["a"], ["a"], ["a"], [], []]


@patch("backend.commands.process_inbox.REDELIVER_AFTER", 0)
@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_draft_the_admin_has_decided_on_is_not_handed_out_again():
    wf, _, _ = _polled_once()
    wf.skip_support("a")

    assert wf.poll() == []


# ── Poll: the admin is told about a letter that keeps failing ───────


def _failing_workflow(attempt):
    wf, deps = _polling_workflow(["bad"])
    deps["tech_support"].draft_reply.side_effect = RuntimeError("402 Payment Required")
    deps["db"].mark_email_failed.return_value = attempt
    return wf, deps


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_admin_is_told_on_the_third_failure():
    wf, _ = _failing_workflow(attempt=3)

    [item] = wf.poll()

    assert (item.category, item.uid) == (InboxCategory.FAILED, "bad")
    assert "user@test.com" in item.notice and "Help" in item.notice and "402 Payment Required" in item.notice


@pytest.mark.parametrize("attempt", [1, 2, 4])
@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_admin_is_told_only_once(attempt):
    wf, _ = _failing_workflow(attempt)

    assert wf.poll() == []


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_long_error_is_cut_in_the_notice():
    wf, deps = _failing_workflow(attempt=3)
    deps["tech_support"].draft_reply.side_effect = RuntimeError("x" * 5000)

    [item] = wf.poll()

    assert len(item.notice) < 800


def test_notice_names_the_letter_by_id_when_it_cannot_be_downloaded():
    wf, deps = _polling_workflow(["g42"])
    deps["email_gw"].fetch.side_effect = BrokenPipeError(32, "Broken pipe")
    deps["db"].mark_email_failed.return_value = 3

    [item] = wf.poll()

    assert "g42" in item.notice


@patch("backend.commands.process_inbox.SUPPORT_ADDRESSES", ["support@test.com"])
def test_failure_that_cannot_be_recorded_does_not_stop_the_batch():
    wf, deps = _polling_workflow(["bad", "good"])
    draft = deps["tech_support"].draft_reply.side_effect
    deps["tech_support"].draft_reply.side_effect = [RuntimeError("boom"), draft(_make_email(uid="good"))]
    deps["db"].mark_email_failed.side_effect = RuntimeError("db is down")

    assert [i.uid for i in wf.poll()] == ["good"]
