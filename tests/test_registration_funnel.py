"""REP-111: BIC/SWIFT is needed only without an IBAN; every registration step is logged for the funnel."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

from backend.commands.contractor.validate import SWIFT_NEEDED, validate_fields
from backend.commands.invoice.generate import GenerateInvoice
from backend.interact import handle
from backend.interact.contractor import ContractorHandlers
from backend.models import ContractorType, Currency, GlobalContractor, Invoice, InvoiceStatus

MOD = "backend.interact.contractor"
GLOBAL = {"name_en": "Anna Author", "address": "Hauptstr. 1, Berlin", "bank_name": "N26",
          "bank_account": "DE89370400440532013000"}
NON_IBAN = {**GLOBAL, "bank_account": "0011223344"}


def _global_contractor(**overrides):
    fields = {"id": "c1", "email": "", "telegram": "42", "secret_code": "x", "swift": "", **GLOBAL, **overrides}
    return GlobalContractor(**fields)


def _steps(db):
    return [(c.args[1], c.args[2]) for c in db.log_registration_step.call_args_list]


# ── SWIFT: prompt, validation and the proforma say the same ──────────


def test_swift_not_needed_with_iban():
    assert "swift" not in GlobalContractor.required_fields()
    assert validate_fields(GLOBAL, ContractorType.GLOBAL) == []


def test_swift_needed_for_non_iban_account():
    assert validate_fields(NON_IBAN, ContractorType.GLOBAL) == [SWIFT_NEEDED]
    assert validate_fields({**NON_IBAN, "swift": "CHASUS33"}, ContractorType.GLOBAL) == []


def test_swift_not_asked_before_the_account_is_known():
    assert validate_fields({"name_en": "Anna Author"}, ContractorType.GLOBAL) == []


def test_global_prompt_states_the_swift_rule():
    result = handle("type_selection", {"text": "3"}, {"user_id": 42, "fsm_data": {}})

    prompt = result["messages"][0]["text"]
    assert "BIC/SWIFT — нужен, только если счёт не в формате IBAN" in prompt
    assert "если есть" not in prompt


@patch(f"{MOD}.RegistrationParser")
def test_registration_with_iban_completes_without_swift(mock_parser_cls):
    mock_parser_cls.return_value.parse.return_value = {**GLOBAL, "swift": ""}
    fsm = {"contractor_type": "global", "collected_data": {}}

    with patch.object(ContractorHandlers, "_complete_registration", return_value={"done": True}) as complete:
        result = handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    assert result["done"] is True
    complete.assert_called_once()


@patch(f"{MOD}.RegistrationParser")
def test_registration_without_iban_waits_for_swift(mock_parser_cls, registration_db):
    mock_parser_cls.return_value.parse.return_value = dict(NON_IBAN)
    fsm = {"contractor_type": "global", "collected_data": {}}

    result = handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    data = result["messages"][0]["data"]
    assert data["warnings"] == [SWIFT_NEEDED]
    assert data["can_confirm"] is False
    assert registration_db.log_registration_step.call_args.kwargs["details"]["blocking"] == [SWIFT_NEEDED]


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_is_not_blocked_by_an_odd_swift_on_file(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _global_contractor(swift="044525225")  # a Russian BIK saved long ago
    mock_parser_cls.return_value.parse.return_value = {"email": "new@mail.com"}

    handle("update_data", {"text": "new@mail.com"}, {"user_id": 42})

    mock_update.assert_called_once_with("c1", {"email": "new@mail.com"})


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_to_non_iban_account_needs_swift(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _global_contractor()
    mock_parser_cls.return_value.parse.return_value = {"bank_account": "0011223344"}

    result = handle("update_data", {"text": "счёт 0011223344"}, {"user_id": 42})

    mock_update.assert_not_called()
    assert SWIFT_NEEDED in result["messages"][0]["text"]


@patch(f"{MOD}.update_contractor_fields")
@patch(f"{MOD}.RegistrationParser")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_update_to_non_iban_account_keeps_swift_on_file(mock_find, _, mock_parser_cls, mock_update):
    mock_find.return_value = _global_contractor(swift="CHASUS33")
    mock_parser_cls.return_value.parse.return_value = {"bank_account": "0011223344"}

    handle("update_data", {"text": "счёт 0011223344"}, {"user_id": 42})

    mock_update.assert_called_once_with("c1", {"bank_account": "0011223344"})


def _proforma_replacements(contractor):
    docs = MagicMock()
    invoice = Invoice(contractor_id="c1", invoice_number=1, month="2026-11", amount=Decimal(100),
                      currency=Currency.EUR, status=InvoiceStatus.DRAFT)
    GenerateInvoice(docs, MagicMock())._generate_global(contractor, invoice, [], date(2026, 12, 1), "folder")
    return docs.replace_text.call_args.args[1]


def test_proforma_without_swift_has_no_empty_line():
    assert _proforma_replacements(_global_contractor())["{{BIC_SWIFT}}"] == "N/A"
    assert _proforma_replacements(_global_contractor(swift="COBADEFF"))["{{BIC_SWIFT}}"] == "COBADEFF"


# ── Funnel: each step reached is a row in registration_steps ─────────


@patch(f"{MOD}.fuzzy_find", return_value=[])
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id", return_value=None)
def test_new_registration_logs_each_step(_find, _load, _fuzzy, registration_db):
    handle("start_callback", {}, {"user_id": 42})
    handle("free_text", {"text": "Анна"}, {"user_id": 42})
    handle("type_selection", {"text": "3"}, {"user_id": 42, "fsm_data": {"alias": "Анна"}})

    assert _steps(registration_db) == [("registration", "name_asked"), ("registration", "type_asked"),
                                       ("registration", "data_asked")]
    assert registration_db.log_registration_step.call_args.args[0] == 42
    assert registration_db.log_registration_step.call_args.kwargs["contractor_type"] == "global"


@patch(f"{MOD}.RegistrationParser")
def test_incomplete_data_logs_what_is_missing(mock_parser_cls, registration_db):
    mock_parser_cls.return_value.parse.return_value = {"name_en": "Anna Author"}
    fsm = {"contractor_type": "global", "collected_data": {}}

    handle("data_input", {"text": "Anna Author"}, {"user_id": 42, "fsm_data": fsm})

    assert _steps(registration_db) == [("registration", "data_incomplete")]
    assert registration_db.log_registration_step.call_args.kwargs["details"]["missing"] == [
        "address", "bank_name", "bank_account"]


@patch(f"{MOD}.load_invoices", return_value=[])
@patch(f"{MOD}.InvoiceService")
@patch(f"{MOD}.ContractorFactory.create")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.RegistrationParser")
def test_completed_registration_is_logged_and_marks_the_final_parse(
        mock_parser_cls, _load, mock_create, mock_service, _invoices, registration_db):
    mock_parser_cls.return_value.parse.return_value = {**GLOBAL, "_validation_id": "msg-1"}
    mock_parser_cls.return_value.translate_name.return_value = ""
    mock_create.return_value = (_global_contractor(id="c7"), "code")
    mock_service.return_value.prepare_unpaid.return_value = None
    fsm = {"contractor_type": "global", "collected_data": {}}

    handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    registration_db.log_registration_step.assert_called_once_with(
        42, "registration", "completed", contractor_type="global", contractor_id="c7", completed=True)
    registration_db.update_metadata.assert_called_once_with("msg-1", {"is_final": True})


@patch(f"{MOD}.load_invoices", return_value=[])
@patch(f"{MOD}.InvoiceService")
@patch(f"{MOD}.ContractorFactory.create")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.RegistrationParser")
def test_db_failure_does_not_fail_a_saved_registration(
        mock_parser_cls, _load, mock_create, mock_service, _invoices, registration_db):
    """The contractor is already in the sheet: an error here would make a retry create a second one."""
    mock_parser_cls.return_value.parse.return_value = {**GLOBAL, "_validation_id": "msg-1"}
    mock_parser_cls.return_value.translate_name.return_value = ""
    mock_create.return_value = (_global_contractor(id="c7"), "code")
    mock_service.return_value.prepare_unpaid.return_value = None
    registration_db.log_registration_step.side_effect = RuntimeError("db down")
    registration_db.update_metadata.side_effect = RuntimeError("db down")
    fsm = {"contractor_type": "global", "collected_data": {}}

    result = handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    assert result["messages"][0]["data"]["type"].value == "registration_complete"
    assert result["fsm_state"] is None  # no longer waiting for data — «да» again cannot register twice
    mock_create.assert_called_once()


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id", return_value=None)
def test_db_failure_does_not_stop_a_step(_find, _load, registration_db):
    registration_db.log_registration_step.side_effect = RuntimeError("db down")

    result = handle("start_callback", {}, {"user_id": 42})

    assert result["fsm_state"] == "lookup"


@patch(f"{MOD}.RegistrationParser")
def test_logged_details_hold_no_contractor_values(mock_parser_cls, registration_db):
    sent = {"name_ru": "Иванов Иван Иванович", "passport_series": "50", "passport_number": "528914",
            "inn": "5401378349", "address": "Новосибирск, ул. Давыдова, 1", "email": "ivanov-at-mail",
            "bank_name": "Сбербанк", "bank_account": "408178106440578", "bik": "04500464",
            "comment": "Иванов Иван — возможно, опечатка в ИНН 5401378349"}
    mock_parser_cls.return_value.parse.return_value = dict(sent)
    fsm = {"contractor_type": "самозанятый", "collected_data": {}}

    handle("data_input", {"text": "мои данные"}, {"user_id": 42, "fsm_data": fsm})

    details = registration_db.log_registration_step.call_args.kwargs["details"]
    assert details == {
        "missing": ["corr_account"],
        "blocking": ["Номер счёта должен содержать 20 цифр", "БИК должен содержать 9 цифр",
                     "Формат email выглядит некорректно"],
        "soft": ["Серия паспорта РФ — 4 цифры",
                 "В адресе, возможно, не хватает: почтовый индекс (6 цифр), номер квартиры/офиса"],
        "llm_comment": True,
    }
    assert not [v for v in sent.values() if v in str(details)]


@patch(f"{MOD}.bind_telegram_id")
@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_id")
def test_binding_an_existing_contractor_is_a_completed_link(mock_find, _load, _bind, registration_db):
    mock_find.return_value = _global_contractor(telegram="")

    handle("dup_callback", {"callback_data": "dup:c1"}, {"user_id": 42})
    handle("verification_code", {"text": "X"}, {"user_id": 42, "fsm_data": {"pending_contractor_id": "c1"}})

    assert _steps(registration_db) == [("link", "code_asked"), ("link", "linked")]
    assert registration_db.log_registration_step.call_args.kwargs == {"contractor_id": "c1", "completed": True}


@patch(f"{MOD}.load_all_contractors", return_value=[])
@patch(f"{MOD}.find_contractor_by_telegram_id")
def test_change_type_is_its_own_flow(mock_find, _load, registration_db):
    mock_find.return_value = _global_contractor()

    first = handle("change_type", {}, {"user_id": 42})
    handle("type_selection", {"text": "1"}, {"user_id": 42, "fsm_data": first["fsm_data"]})

    assert _steps(registration_db) == [("change_type", "type_asked"), ("change_type", "data_asked")]
    assert registration_db.log_registration_step.call_args.kwargs["contractor_id"] == "c1"
