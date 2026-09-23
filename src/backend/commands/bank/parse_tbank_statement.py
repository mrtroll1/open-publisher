"""Use case: parse a T-Bank (ИП) CSV statement into Airtable revenue and expense rows.

RTB revenue is booked into the month the service was rendered (parsed from the payment
purpose), everything else into the month the money moved.
"""

from __future__ import annotations

import calendar
import csv
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from backend.config import TBANK_STATEMENT
from backend.infrastructure.gateways.airtable_gateway import AirtableGateway
from backend.models import AirtableExpense, AirtableRevenue

NEEDS_REVIEW = "NEEDS REVIEW"

_MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр")
_MONTH_NAME_RE = re.compile(r"(?<![а-я])(январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр)[а-я]*\s+(\d{4})", re.I)
_DATE_RE = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(\d{4}|\d{2})(?!\d)")
_VAT_RE = re.compile(r"НДС\s*\d+%\s*[-—]\s*([\d\s]+,\d{2})")
_CARD_MERCHANT_RE = re.compile(r"^Оплата в (.+)$")


class ParseTBankStatement:

    def __init__(self, airtable_gw: AirtableGateway | None = None):
        self._airtable = airtable_gw or AirtableGateway()

    def execute(
        self, filepath: str | Path, *, upload: bool = False,
    ) -> tuple[list[AirtableRevenue], list[AirtableExpense]]:
        revenues: list[AirtableRevenue] = []
        expenses: list[AirtableExpense] = []
        for row in _read_csv(Path(filepath)):
            if row["Тип операции (пополнение/списание)"] == "Кредит":
                revenues.append(_revenue(row))
            else:
                expenses.append(_expense(row))

        if upload:
            self._airtable.upload_revenues(revenues)
            self._airtable.upload_expenses(expenses)

        return revenues, expenses


def _read_csv(filepath: Path) -> list[dict[str, str]]:
    with open(filepath, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _amount(row: dict[str, str]) -> float:
    return float(Decimal(row["Сумма в валюте счёта"].replace(",", ".")))


def _paid_on(row: dict[str, str]) -> date:
    return datetime.strptime(row["Дата проведения"], "%d.%m.%Y").date()


def _counterparty(row: dict[str, str]) -> str:
    name = row["Наименование контрагента"].strip()
    name = re.sub(r"^ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ\s+", "ООО ", name, flags=re.I)
    if len(row["ИНН контрагента"]) == 12 and name.isupper():  # физлицо/ИП: ИВАНОВ ИВАН → Иванов Иван
        return re.sub(r"^Ип ", "ИП ", name.title())
    return name


# ---------------------------------------------------------------------------
#  Revenue
# ---------------------------------------------------------------------------

def _revenue(row: dict[str, str]) -> AirtableRevenue:
    purpose = row["Назначение платежа"]
    paid_on = _paid_on(row)
    description = purpose

    if row["ИНН контрагента"] in TBANK_STATEMENT["rtb_inns"]:
        month = service_month(purpose, paid_on)
        if month:
            payed = _month_end(*month)
        else:
            payed = _month_end(*_prev_month(paid_on))
            description = f"{NEEDS_REVIEW}: месяц услуги не найден, взят прошлый. {purpose}"
        description += f" | поступило {paid_on:%d.%m.%Y}"
        group = "rtb"
    else:
        payed = paid_on
        group = "specials"
        if row["ИНН контрагента"] not in TBANK_STATEMENT["other_income_inns"]:
            description = f"{NEEDS_REVIEW}: плательщик незнакомый, проверь группу и месяц. {purpose}"

    return AirtableRevenue(
        payed=payed.isoformat(),
        amount_rub=_amount(row),
        vat_rub=_vat(purpose),
        contractor=_counterparty(row),
        source=TBANK_STATEMENT["unit"],
        entity=TBANK_STATEMENT["entity"],
        group=group,
        description=description,
    )


def service_month(purpose: str, paid_on: date) -> tuple[int, int] | None:
    """Latest month mentioned in the purpose before the payment month.

    Month names ("за июль 2026", "от 30 июня 2026") and month-end dates ("по 31.07.2026",
    "счёт от 31.12.25") count; contract dates like "от 01.06.2026" do not.
    """
    candidates = [
        (int(year), _month_index(name))
        for name, year in _MONTH_NAME_RE.findall(purpose)
    ]
    for day, month, year in _DATE_RE.findall(purpose):
        y = int(year) if len(year) == 4 else 2000 + int(year)
        m = int(month)
        if 1 <= m <= 12 and int(day) == calendar.monthrange(y, m)[1]:
            candidates.append((y, m))
    earlier = [c for c in candidates if c < (paid_on.year, paid_on.month)]
    return max(earlier, default=None)


def _month_index(name: str) -> int:
    name = name.lower()
    return next(i for i, prefix in enumerate(_MONTHS, start=1) if name.startswith(prefix))


def _prev_month(d: date) -> tuple[int, int]:
    return (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _vat(purpose: str) -> float:
    match = _VAT_RE.search(purpose)
    return float(match.group(1).replace(" ", "").replace(",", ".")) if match else 0.0


# ---------------------------------------------------------------------------
#  Expenses
# ---------------------------------------------------------------------------

def _expense(row: dict[str, str]) -> AirtableExpense:
    cfg = TBANK_STATEMENT
    inn = row["ИНН контрагента"]
    purpose = row["Назначение платежа"]
    base = {
        "payed": _paid_on(row).isoformat(),
        "amount_rub": _amount(row),
        "entity": cfg["entity"],
        "unit": cfg["backoffice_unit"],
    }

    if inn == cfg["bank_inn"]:
        if "оплаты по карте" in purpose:
            return _card_expense(row["Описание операции"], base)
        return AirtableExpense(**base, contractor=row["Наименование контрагента"], group="banking",
                               description=row["Описание операции"])
    if "исключительного права" in purpose:
        return AirtableExpense(**base | {"unit": cfg["unit"]}, contractor=_counterparty(row),
                               group="authors", description="Гонорар автора", comment=purpose)
    if inn == cfg["own_inn"]:
        return AirtableExpense(**base, contractor=_counterparty(row), group="managers", description=purpose)
    known = cfg["counterparties"].get(inn)
    if known:
        return AirtableExpense(**base | {"unit": known["unit"]}, contractor=known["contractor"],
                               group=known["group"], description=known["description"], comment=purpose)
    return AirtableExpense(**base, contractor=_counterparty(row), group="goods and services",
                           description=purpose, comment=NEEDS_REVIEW)


def _card_expense(operation: str, base: dict) -> AirtableExpense:
    for key, service in TBANK_STATEMENT["card_services"].items():
        if key in operation.upper():
            return AirtableExpense(**base, contractor=service["contractor"], group=service["group"],
                                   description=service["description"])
    match = _CARD_MERCHANT_RE.match(operation)
    merchant = match.group(1) if match else operation
    return AirtableExpense(**base, contractor=merchant, group="infrastructure",
                           description=f"Оплата картой: {merchant}", comment=NEEDS_REVIEW)
