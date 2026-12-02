"""Contractor DM flows — cases taken from real conversations where the bot got stuck or made things up."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from backend.commands.contractor.validate import soft_warnings, validate_fields
from backend.commands.invoice.service import DeliveryAction, NewInvoiceData
from backend.interact import handle
from backend.interact.contractor import ContractorHandlers
from backend.interact.helpers import recent_months
from backend.models import ArticleEntry, ContractorType, Currency, GlobalContractor, Invoice, InvoiceStatus, RoleCode

ADMIN = 1
MOD = "backend.interact.contractor"


def _contractor(ctype=ContractorType.GLOBAL):
    c = MagicMock()
    c.id = "c1"
    c.display_name = "Автор"
    c.role_code = RoleCode.AUTHOR
    c.type = ctype
    return c


def _button_data(result):
    return [b["data"] for m in result["messages"] for row in m.get("keyboard", []) for b in row]


# ── Free text outside a flow: no LLM, menu + hand-over to admin ──────


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_dm_text_contractor_gets_menu_and_ask_button(mock_find, _):
    mock_find.return_value = _contractor()

    result = handle("dm_text", {"text": "Когда ждать оплаты?"}, {"user_id": 42})

    assert _button_data(result) == ["menu:contract", "menu:update", "menu:change_type", "ask:admin"]
    assert result["fsm_data"]["pending_question"] == "Когда ждать оплаты?"


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id", return_value=None)
def test_dm_text_stranger_gets_registration_and_ask_button(*_):
    result = handle("dm_text", {"text": "Я хочу оплаты за мои материалы"}, {"user_id": 42})

    assert _button_data(result) == ["start:contractor", "ask:admin"]


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id", return_value=None)
def test_dm_text_keeps_pending_receipt(*_):
    ctx = {"user_id": 42, "fsm_data": {"pending_receipt": {"kind": "link", "url": "u"}}}

    result = handle("dm_text", {"text": "это за март"}, ctx)

    assert result["fsm_data"]["pending_receipt"] == {"kind": "link", "url": "u"}


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_ask_admin_forwards_question_to_admins(mock_find, _):
    mock_find.return_value = _contractor()
    ctx = {"user_id": 42, "admin_ids": [ADMIN], "fsm_data": {"pending_question": "Когда ждать оплаты?"}}

    result = handle("ask_admin", {"callback_data": "ask:admin"}, ctx)

    side = result["side_messages"][0]
    assert side["chat_id"] == ADMIN
    assert side["text"].startswith("Вопрос от Автор (id 42):\n\nКогда ждать оплаты?")
    assert "pending_question" not in result["fsm_data"]
    assert "fsm_state" not in result  # asking must not drop the contractor out of a running flow


def test_ask_admin_without_question_asks_to_write_it():
    result = handle("ask_admin", {"callback_data": "ask:admin"}, {"user_id": 42, "admin_ids": [ADMIN]})

    assert "side_messages" not in result
    assert len(result["messages"]) == 1


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_admin_answer_reaches_the_asker(mock_find, _):
    mock_find.return_value = _contractor()
    asked = handle("ask_admin", {}, {"user_id": 42, "admin_ids": [ADMIN],
                                     "fsm_data": {"pending_question": "Когда оплата?\nЖду с июня."}})
    forwarded = asked["side_messages"][0]["text"]

    result = handle("admin_answer", {"text": "В пятницу.", "reply_text": forwarded}, {"user_id": ADMIN})

    side = result["side_messages"][0]
    assert side["chat_id"] == 42
    assert side["text"].endswith("В пятницу.")


def test_admin_answer_to_unrelated_message_sends_nothing():
    result = handle("admin_answer", {"text": "ок", "reply_text": "Чек от Автор за 2026-05"}, {"user_id": ADMIN})

    assert "side_messages" not in result


# ── Amount: only a bare number is an amount ──────────────────────────


@pytest.mark.parametrize(("text", "expected"), [
    ("ок", Decimal(1000)),
    ("Да", Decimal(1000)),
    ("верно.", Decimal(1000)),
    ("30000", Decimal(30000)),
    ("30 000 руб.", Decimal(30000)),
    ("200 евро", Decimal(200)),
    ("150,50", Decimal("150.50")),
    ("было 3 публикации, а не 2", None),  # used to become 32
    ("было три публикации", None),
    ("30.000", None),  # ambiguous: 30 or 30000
])
def test_parse_amount(text, expected):
    assert ContractorHandlers()._parse_amount(text, 1000) == expected


@patch(f"{MOD}.GenerateInvoice")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_id")
def test_amount_input_sentence_generates_nothing_and_offers_admin(mock_find, _, mock_gen):
    mock_find.return_value = _contractor()
    fsm = {"invoice_contractor_id": "c1", "invoice_months": ["2026-08"], "invoice_default_amount": 1000}

    result = handle("amount_input", {"text": "было 3 публикации, а не 2"}, {"user_id": 42, "fsm_data": fsm})

    mock_gen.return_value.create_and_save.assert_not_called()
    assert _button_data(result) == ["ask:admin"]
    assert result["fsm_data"] == {**fsm, "pending_question": "было 3 публикации, а не 2"}
    assert "fsm_state" not in result


# ── Registration: soft warnings are shown once and never block ───────

SAMOZANYATY = {
    "name_ru": "Иванов Иван Иванович", "passport_series": "5008", "passport_number": "528914",
    "inn": "540137834929", "address": "630084, Новосибирск, ул. Дениса Давыдова, 1/1",
    "email": "a@b.ru", "bank_name": "Сбербанк", "bank_account": "40817810644057875172",
    "bik": "045004641", "corr_account": "30101810500000000641",
}


def test_address_and_foreign_passport_are_soft_not_blocking():
    collected = {**SAMOZANYATY, "passport_series": "PD", "passport_number": "0454547"}

    assert validate_fields(collected, ContractorType.SAMOZANYATY) == []
    assert len(soft_warnings(collected, ContractorType.SAMOZANYATY)) == 3


def test_city_without_prefix_is_not_a_warning():
    collected = {"address": "630084, Новосибирск, ул. Дениса Давыдова, 1/1, кв. 30"}

    assert soft_warnings(collected, ContractorType.SAMOZANYATY) == []


def test_wrong_bank_account_still_blocks():
    collected = {**SAMOZANYATY, "bank_account": "4081781064405787517"}

    assert len(validate_fields(collected, ContractorType.SAMOZANYATY)) == 1


@patch(f"{MOD}.RegistrationParser")
def test_soft_warning_shown_once_then_confirm_completes(mock_parser_cls):
    mock_parser_cls.return_value.parse.return_value = dict(SAMOZANYATY)
    fsm = {"contractor_type": "самозанятый", "collected_data": {}}

    first = handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    data = first["messages"][0]["data"]
    assert data["warnings"] == ["В адресе, возможно, не хватает: номер квартиры/офиса"]
    assert data["can_confirm"] is True

    with patch.object(ContractorHandlers, "_complete_registration", return_value={"done": True}) as complete:
        second = handle("data_input", {"text": "Верно"}, {"user_id": 42, "fsm_data": first["fsm_data"]})

    assert second["done"] is True
    complete.assert_called_once()
    mock_parser_cls.return_value.parse.assert_called_once()  # «верно» is not sent to the LLM


@patch(f"{MOD}.RegistrationParser")
def test_blocking_warning_cannot_be_confirmed(mock_parser_cls):
    mock_parser_cls.return_value.parse.return_value = {**SAMOZANYATY, "bik": "04452522"}
    fsm = {"contractor_type": "самозанятый", "collected_data": {}}

    first = handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})
    assert first["messages"][0]["data"]["can_confirm"] is False

    second = handle("data_input", {"text": "верно"}, {"user_id": 42, "fsm_data": first["fsm_data"]})

    assert any("БИК" in w for w in second["messages"][0]["data"]["warnings"])


# ── Update payment data: validate, show what changed, tell the admin ─


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_data_shows_changes_and_notifies_admin(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _contractor()
    mock_parser_cls.return_value.parse.return_value = {
        "bank_account": "EE707700771013601408", "swift": "LHVBEE22", "email": "",
        "comment": "смена счёта", "_validation_id": "v1", "telegram": "999",
    }

    result = handle("update_data", {"text": "новый счёт"}, {"user_id": 42, "admin_ids": [ADMIN]})

    updates = {"bank_account": "EE707700771013601408", "swift": "LHVBEE22"}
    mock_update.assert_called_once_with("c1", updates)
    assert "IBAN / номер счёта: EE707700771013601408" in result["messages"][0]["text"]
    assert "BIC/SWIFT: LHVBEE22" in result["side_messages"][0]["text"]
    assert result["side_messages"][0]["chat_id"] == ADMIN
    assert result["fsm_state"] is None


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_data_invalid_value_writes_nothing(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _contractor()
    mock_parser_cls.return_value.parse.return_value = {"swift": "LHV"}

    result = handle("update_data", {"text": "swift LHV"}, {"user_id": 42})

    mock_update.assert_not_called()
    assert "fsm_state" not in result  # still waiting for corrected data


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_data_without_values_explains_what_to_send(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _contractor()
    mock_parser_cls.return_value.parse.return_value = {"comment": "нет данных"}

    result = handle("update_data", {"text": "изменился номер счета для оплаты"}, {"user_id": 42})

    mock_update.assert_not_called()
    assert "IBAN" in result["messages"][0]["text"]


# ── Months: documents go to the invoice they belong to ───────────────


def _invoice(month, status, legium_link=""):
    return Invoice(contractor_id="c1", invoice_number=1, month=month, amount=Decimal(100),
                   currency=Currency.EUR, status=status, legium_link=legium_link)


def _global_contractor():
    return GlobalContractor(
        id="c1", email="a@b.c", bank_name="Bank", bank_account="DE00", mags="", invoice_number=1,
        telegram="42", secret_code="x", name_en="Author", address="Berlin", swift="BELADEBE")


@patch(f"{MOD}.prev_month", return_value="2026-10")
@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_signed_pdf_goes_to_the_sent_invoice_not_prev_month(mock_find, _, mock_invoices, mock_drive, mock_status, __):
    contractor = _global_contractor()
    mock_find.return_value = contractor
    mock_invoices.return_value = [_invoice("2026-07", InvoiceStatus.PAID), _invoice("2026-08", InvoiceStatus.SENT)]

    handle("document", {"file_b64": "cGRm", "mime": "application/pdf", "filename": "s.pdf"}, {"user_id": 42})

    mock_drive.return_value.upload_invoice_pdf.assert_called_once_with(contractor, "2026-08", "s.pdf", b"pdf")
    mock_status.assert_called_once_with("c1", "2026-08", InvoiceStatus.SIGNED)


@patch("backend.interact.admin.prev_month", return_value="2026-10")
@patch("backend.interact.admin.load_invoices")
@patch("backend.interact.admin.update_legium_link")
@patch("backend.interact.admin.load_all_contractors", return_value=[])
@patch("backend.interact.admin.find_contractor_by_id", return_value=None)
def test_legium_link_goes_to_the_invoice_awaiting_it(_find, _load, mock_update, mock_invoices, _prev):
    mock_invoices.return_value = [
        _invoice("2026-07", InvoiceStatus.SENT, legium_link="https://sign.legium.io/old"),
        _invoice("2026-08", InvoiceStatus.DRAFT),
    ]

    handle("admin_legium_reply", {"text": "https://sign.legium.io/new", "contractor_id": "c1"}, {"user_id": ADMIN})

    mock_update.assert_called_once_with("c1", "2026-08", "https://sign.legium.io/new", mark_sent=False)


# ── Sign doc: one sum and one document for every unpaid month ────────

RECENT = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]


def test_recent_months_cross_the_year():
    with patch("backend.interact.helpers.date") as mock_date:
        mock_date.today.return_value = date(2027, 2, 3)

        assert recent_months(4) == ["2026-10", "2026-11", "2026-12", "2027-01"]


@patch(f"{MOD}.recent_months", return_value=RECENT)
@patch(f"{MOD}.InvoiceService")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_sign_doc_asks_one_amount_for_all_unpaid_months(mock_find, _, mock_invoices, mock_svc, __):
    mock_find.return_value = _global_contractor()
    own, foreign = _invoice("2026-08", InvoiceStatus.PAID), _invoice("2026-09", InvoiceStatus.PAID)
    foreign.contractor_id = "c2"
    mock_invoices.return_value = [own, foreign]
    mock_svc.return_value.prepare_unpaid.return_value = NewInvoiceData(
        default_amount=300, explanation="2026-09: 2 публикации — 200€\n2026-11: 1 публикация — 100€\nИтого: 300€",
        article_ids=["a1", "a2", "a3"], num_articles=3, pub_word="3 публикации", months=["2026-09", "2026-11"])

    result = handle("sign_doc", {}, {"user_id": 42})

    mock_svc.return_value.prepare_unpaid.assert_called_once_with(mock_find.return_value, RECENT, [own])
    prompt = result["messages"][0]["data"]
    assert (prompt["month"], prompt["pub_word"], prompt["default_amount"]) == ("2026-09, 2026-11", "3 публикации", 300)
    assert prompt["explanation"].endswith("Итого: 300€")
    assert result["fsm_state"] == "waiting_amount"
    assert result["fsm_data"]["invoice_months"] == ["2026-09", "2026-11"]


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.GenerateInvoice")
@patch(f"{MOD}.RepublicGateway")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_id")
def test_confirmed_amount_becomes_one_document_on_the_last_month(mock_find, _, mock_gw, mock_gen, mock_status):
    contractor = _global_contractor()
    mock_find.return_value = contractor
    mock_gw.return_value.fetch_articles.return_value = []  # Republic answers 5xx: an empty list
    mock_gen.return_value.create_and_save.return_value = MagicMock(pdf_bytes=b"pdf", invoice=_invoice("2026-11", "draft"))
    fsm = {"invoice_contractor_id": "c1", "invoice_months": ["2026-09", "2026-11"],
           "invoice_article_ids": ["a1", "a2"], "invoice_default_amount": 300}

    result = handle("amount_input", {"text": "ок"}, {"user_id": 42, "fsm_data": fsm})

    # the articles the amount was shown for, or September would be billed again
    mock_gen.return_value.create_and_save.assert_called_once_with(
        contractor, "2026-11", Decimal(300), [ArticleEntry(article_id="a1"), ArticleEntry(article_id="a2")])
    mock_status.assert_called_once_with("c1", "2026-11", InvoiceStatus.SENT)
    assert [m["filename"] for m in result["messages"] if "filename" in m] == ["Author+Unsigned.pdf"]
    assert result["fsm_state"] is None


@patch(f"{MOD}.GenerateInvoice")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_id")
def test_rub_document_for_several_months_tells_the_admin_the_period(mock_find, _, mock_gen):
    mock_find.return_value = _contractor(ContractorType.SAMOZANYATY)
    mock_find.return_value.currency = Currency.RUB
    mock_find.return_value.telegram = "42"
    mock_gen.return_value.create_and_save.return_value = MagicMock(pdf_bytes=b"pdf", invoice=MagicMock(amount=30000))
    fsm = {"invoice_contractor_id": "c1", "invoice_months": ["2026-10", "2026-11"],
           "invoice_article_ids": [], "invoice_default_amount": 30000}

    result = handle("amount_input", {"text": "30000"}, {"user_id": 42, "fsm_data": fsm, "admin_ids": [ADMIN]})

    caption = result["side_messages"][0]["data"]
    assert (caption["month"], caption["amount"]) == ("2026-10, 2026-11", 30000)


@patch(f"{MOD}.recent_months", return_value=RECENT)
@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.InvoiceService")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_sign_doc_with_everything_invoiced_resends_the_document_still_unsigned(
        mock_find, _, mock_invoices, mock_svc, mock_status, __):
    """The draft is from October and today's previous month is November: it used to answer 'nothing found'."""
    contractor = _global_contractor()
    mock_find.return_value = contractor
    mock_invoices.return_value = [
        _invoice("2026-03", InvoiceStatus.DRAFT),  # too old to resend
        _invoice("2026-09", InvoiceStatus.PAID), _invoice("2026-10", InvoiceStatus.DRAFT)]
    svc = mock_svc.return_value
    svc.prepare_unpaid.return_value = None
    svc.resolve_existing.return_value = MagicMock(action=DeliveryAction.SEND_PROFORMA, prepared=MagicMock(pdf_bytes=b"pdf"))

    result = handle("sign_doc", {}, {"user_id": 42})

    svc.resolve_existing.assert_called_once_with(contractor, "2026-10")
    mock_status.assert_called_once()
    assert result["messages"][0]["filename"] == "Author+Unsigned.pdf"


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.GenerateInvoice")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_id")
def test_amount_confirmed_in_a_chat_started_before_the_release(mock_find, _, mock_gen, __):
    """The prompt was sent by the previous version: one month under the old key."""
    contractor = _global_contractor()
    mock_find.return_value = contractor
    mock_gen.return_value.create_and_save.return_value = MagicMock(pdf_bytes=b"pdf", invoice=_invoice("2026-11", "draft"))
    fsm = {"invoice_contractor_id": "c1", "invoice_month": "2026-11",
           "invoice_article_ids": ["a1"], "invoice_default_amount": 100}

    handle("amount_input", {"text": "ок"}, {"user_id": 42, "fsm_data": fsm})

    mock_gen.return_value.create_and_save.assert_called_once_with(
        contractor, "2026-11", Decimal(100), [ArticleEntry(article_id="a1")])


# ── Signed PDF with several documents awaiting signature ─────────────

SIGNED_PDF = {"file_b64": "cGRm", "mime": "application/pdf", "filename": "s.pdf"}


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_signed_pdf_with_two_sent_documents_asks_which_one(mock_find, _, mock_invoices, mock_drive, mock_status):
    """A document for several months and one more proforma are both out: guessing would sign the wrong row."""
    mock_find.return_value = _global_contractor()
    mock_invoices.return_value = [_invoice("2026-10", InvoiceStatus.SENT), _invoice("2026-11", InvoiceStatus.SENT)]

    result = handle("document", SIGNED_PDF, {"user_id": 42, "admin_ids": [ADMIN]})

    assert _button_data(result) == ["signed:2026-10", "signed:2026-11"]
    assert result["fsm_data"] == {"pending_signed": {"file_b64": "cGRm", "filename": "s.pdf"}}
    assert "side_messages" not in result
    mock_drive.return_value.upload_invoice_pdf.assert_not_called()
    mock_status.assert_not_called()


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_signed_pdf_goes_to_the_document_the_contractor_chose(mock_find, _, mock_invoices, mock_drive, mock_status):
    contractor = _global_contractor()
    mock_find.return_value = contractor
    mock_invoices.return_value = [_invoice("2026-10", InvoiceStatus.SENT), _invoice("2026-11", InvoiceStatus.SENT)]
    mock_drive.return_value.upload_invoice_pdf.return_value = "https://drive/signed"
    ctx = {"user_id": 42, "admin_ids": [ADMIN],
           "fsm_data": {"pending_signed": {"file_b64": "cGRm", "filename": "s.pdf"}}}

    result = handle("signed_month_callback", {"callback_data": "signed:2026-10"}, ctx)

    mock_drive.return_value.upload_invoice_pdf.assert_called_once_with(contractor, "2026-10", "s.pdf", b"pdf")
    mock_status.assert_called_once_with("c1", "2026-10", InvoiceStatus.SIGNED)
    assert result["side_messages"][0]["data"]["drive_link"] == "https://drive/signed"
    assert result["fsm_data"] == {}


@patch(f"{MOD}.update_invoice_status")
@patch(f"{MOD}.DriveGateway")
@patch(f"{MOD}.load_invoices", return_value=[])
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_signed_month_button_without_a_pending_file_saves_nothing(mock_find, _, __, mock_drive, mock_status):
    mock_find.return_value = _global_contractor()

    result = handle("signed_month_callback", {"callback_data": "signed:2026-10"}, {"user_id": 42, "fsm_data": {}})

    mock_drive.return_value.upload_invoice_pdf.assert_not_called()
    mock_status.assert_not_called()
    assert "ещё раз" in result["messages"][0]["text"]


# ── Redirects drop only an unsent draft of that one month ────────────


def _redirect_removed(invoice, articles_of_month):
    """An editor removes a redirected author; returns the delete_invoice mock."""
    with patch(f"{MOD}.prev_month", return_value="2026-11"), \
         patch(f"{MOD}.unredirect_in_budget"), \
         patch(f"{MOD}.remove_redirect_rule", return_value=True), \
         patch(f"{MOD}.find_redirect_rules_by_target", return_value=[]), \
         patch(f"{MOD}.load_all_contractors", return_value=[]), \
         patch(f"{MOD}.find_contractor_by_telegram_id", return_value=_global_contractor()), \
         patch(f"{MOD}.load_invoices", return_value=[invoice]), \
         patch(f"{MOD}.RepublicGateway") as republic, \
         patch(f"{MOD}.delete_invoice") as delete:
        republic.return_value.fetch_articles.return_value = [ArticleEntry(article_id=a) for a in articles_of_month]
        handle("esrc_callback", {"callback_data": "esrc:rm:Автор"}, {"user_id": 42})
    return delete


def _invoice_with(status, article_ids):
    invoice = _invoice("2026-11", status)
    invoice.article_ids = article_ids
    return invoice


def test_redirect_change_drops_the_unsent_draft_of_the_month():
    delete = _redirect_removed(_invoice_with(InvoiceStatus.DRAFT, ["a1"]), ["a1", "a2"])

    delete.assert_called_once_with("c1", "2026-11")


@pytest.mark.parametrize("status", [InvoiceStatus.SENT, InvoiceStatus.SIGNED, InvoiceStatus.PAID])
def test_redirect_change_keeps_a_document_already_out(status):
    delete = _redirect_removed(_invoice_with(status, ["a1"]), ["a1"])

    delete.assert_not_called()


def test_redirect_change_keeps_a_draft_for_several_months():
    """The November row also lists October's article: deleting it would lose October."""
    delete = _redirect_removed(_invoice_with(InvoiceStatus.DRAFT, ["oct-1", "nov-1"]), ["nov-1"])

    delete.assert_not_called()
