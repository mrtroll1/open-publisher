"""Tests for the T-Bank (Сплетник ИП) statement parser."""

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.commands.bank.parse_tbank_statement import (
    NEEDS_REVIEW,
    ParseTBankStatement,
    service_month,
)
from backend.commands.bank.parse_tbank_statement import (
    _revenue as parse_revenue_row,
)

_SAMPLE = Path(__file__).resolve().parent.parent / "docs" / "sample-data" / "tbank-spletnik-aug-2026.csv"


def _run():
    return ParseTBankStatement(MagicMock()).execute(_SAMPLE, upload=False)


def _revenue(contractor_part):
    revenues, _ = _run()
    return next(r for r in revenues if contractor_part in r.contractor)


def test_splits_credit_and_debit_rows():
    revenues, expenses = _run()
    assert len(revenues) == 6
    assert len(expenses) == 32


def test_all_rows_on_ip_entity():
    revenues, expenses = _run()
    assert {r.entity for r in revenues} | {e.entity for e in expenses} == {"ip-trushkova"}
    assert {r.source for r in revenues} == {"spletnik"}


@pytest.mark.parametrize(("contractor", "payed"), [
    ("Яндекс", "2026-07-31"),       # "за Июль 2026"
    ("Гнездо", "2026-07-31"),       # "с 01.07.2026г. по 31.07.2026г."
    ("РУНЕТ", "2026-07-31"),        # "за июль 2026 г."
    ("ВИ-ТЕХНОЛОГИИ", "2026-06-30"),  # "Счет на оплату № 11 от 30 июня 2026"
    ("БИТ", "2026-06-30"),          # "июнь 2026", paid in August
])
def test_rtb_booked_into_service_month(contractor, payed):
    rev = _revenue(contractor)
    assert rev.group == "rtb"
    assert rev.payed == payed
    assert rev.description.endswith("поступило " + {"Яндекс": "19.08.2026", "Гнездо": "20.08.2026",
                                                      "РУНЕТ": "20.08.2026", "ВИ-ТЕХНОЛОГИИ": "14.08.2026",
                                                      "БИТ": "28.08.2026"}[contractor])


def test_non_rtb_income_stays_in_payment_month_and_flagged():
    rev = _revenue("Мишина")
    assert rev.payed == "2026-08-10"
    assert rev.group == "specials"
    assert rev.description.startswith(NEEDS_REVIEW)


def test_known_non_rtb_payer_is_not_flagged():
    rev = parse_revenue_row({
        "Тип операции (пополнение/списание)": "Кредит",
        "Дата проведения": "10.09.2026",
        "Сумма в валюте счёта": "300000,0",
        "ИНН контрагента": "7743423859",
        "Наименование контрагента": 'ООО "Чайка Метрополис"',
        "Назначение платежа": "Оплата по счету № 7 от 01.09.2026",
    })
    assert rev.group == "specials"
    assert rev.payed == "2026-09-10"
    assert rev.description == "Оплата по счету № 7 от 01.09.2026"


@pytest.mark.parametrize(("purpose", "paid_on", "expected"), [
    ("ОПЛАТА ПО СЧЕТУ 69 ОТ 31.12.2025 РАЗМЕЩЕНИЕ РЕКЛАМНЫХ МАТЕРИАЛОВ", date(2026, 4, 17), (2025, 12)),
    ("Оплата по сч.73 от 31.12.25 предоставл рекл места", date(2026, 3, 26), (2025, 12)),
    ("Оплата за размещение РМ в феврале 2026 г. по договору № ПРТ- 2025-01 от 01.06.2025", date(2026, 3, 30), (2026, 2)),
    ("Оплата по счету № 5 от 31 января 2026 г. за технические услуги", date(2026, 3, 30), (2026, 1)),
    ("РИМ за май 2026 по договору от 1 марта 2026", date(2026, 6, 10), (2026, 5)),
    ("ОПЛАТА ПО ДОГОВОРУ 170725- РЕД-ОТМВН ОТ 17.07.2025", date(2026, 3, 31), None),
])
def test_service_month(purpose, paid_on, expected):
    assert service_month(purpose, paid_on) == expected


def test_author_payment_uses_title_case_name_and_keeps_purpose():
    _, expenses = _run()
    oleni = next(e for e in expenses if e.contractor == "Оленин Вадим Валентинович")
    assert oleni.group == "authors"
    assert oleni.unit == "spletnik"
    assert oleni.amount_rub == 17000.0
    assert "исключительного права" in oleni.comment


def test_bank_fees_are_banking():
    _, expenses = _run()
    fees = [e for e in expenses if e.group == "banking"]
    assert len(fees) == 13
    assert {e.unit for e in fees} == {"backoffice spletnik"}


def test_known_card_services():
    _, expenses = _run()
    by_contractor = {e.contractor: e for e in expenses}
    assert by_contractor["Селектел АО"].amount_rub == 60000.0
    assert by_contractor["DDoS-Guard"].group == "infrastructure"
    assert by_contractor["DashaMail"].comment == ""


def test_known_counterparties_by_inn():
    _, expenses = _run()
    by_contractor = {e.contractor: e for e in expenses}
    assert by_contractor["Роскомнадзор"].group == "taxes"
    assert by_contractor["Галло Имиджес РУС ООО"].group == "photo"


def test_owner_transfer_is_managers():
    _, expenses = _run()
    owner = next(e for e in expenses if e.contractor == "Трушкова Александра")
    assert owner.group == "managers"
    assert owner.comment == ""


def test_lustov_is_developer():
    _, expenses = _run()
    lustov = next(e for e in expenses if e.contractor == "ИП Лустов Степан Андреевич")
    assert lustov.group == "developers"
    assert lustov.comment.startswith("Платеж по счету")


def test_nothing_flagged_in_august_expenses():
    _, expenses = _run()
    assert not any(e.comment.startswith(NEEDS_REVIEW) for e in expenses)


def test_upload_invoked_when_flag_set():
    gw = MagicMock()
    ParseTBankStatement(gw).execute(_SAMPLE, upload=True)
    gw.upload_revenues.assert_called_once()
    gw.upload_expenses.assert_called_once()
