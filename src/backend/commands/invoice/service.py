"""Invoice delivery and flow business logic."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from backend.commands.invoice.prepare import PreparedInvoice, prepare_existing_invoice
from backend.commands.invoice.resolve_amount import budgeted_amount, fmt_money, plural_ru, resolve_amount
from backend.config import DRIVE_FOLDER_GLOBAL, DRIVE_FOLDER_RU
from backend.infrastructure.gateways.republic_gateway import RepublicGateway
from backend.infrastructure.repositories.sheets.budget_repo import load_all_amounts
from backend.models import Currency, GlobalContractor, InvoiceStatus


class DeliveryAction(Enum):
    SEND_PROFORMA = auto()
    PROFORMA_ALREADY_SENT = auto()
    SEND_RUB_WITH_LEGIUM = auto()
    SEND_RUB_DRAFT = auto()
    RUB_ALREADY_SENT = auto()


@dataclass
class ExistingInvoiceResult:
    prepared: PreparedInvoice
    action: DeliveryAction


@dataclass
class NewInvoiceData:
    default_amount: int
    explanation: str
    article_ids: list[str]
    num_articles: int
    pub_word: str
    months: list[str]


class InvoiceService:
    def resolve_existing(self, contractor, month):
        prepared = prepare_existing_invoice(contractor, month)
        if not prepared:
            return None
        action = self._determine_action(contractor, prepared.invoice)
        return ExistingInvoiceResult(prepared=prepared, action=action)

    def prepare_unpaid(self, contractor, months, invoices):
        """One sum for every month in `months` whose work is in none of the contractor's `invoices` yet."""
        unpaid = [data for m in months
                  if (data := self._unbilled_month(contractor, m, invoices, is_last=m == months[-1]))]
        if len(unpaid) < 2:
            return unpaid[0] if unpaid else None
        total = sum(d.default_amount for d in unpaid)
        lines = [f"{d.months[0]}: {d.pub_word} — {fmt_money(d.default_amount, contractor)}" for d in unpaid]
        num = sum(d.num_articles for d in unpaid)
        return NewInvoiceData(
            default_amount=total, explanation="\n".join([*lines, f"Итого: {fmt_money(total, contractor)}"]),
            article_ids=[a for d in unpaid for a in d.article_ids],
            num_articles=num, pub_word=self._pub_word(num), months=[d.months[0] for d in unpaid],
        )

    def billed_elsewhere(self, month, articles, invoices):
        """A month without its own row is billed by a document for several months that lists its articles.

        With no articles to compare (flat rate, or Republic did not answer) any later document counts.
        """
        if articles:
            billed = {a for i in invoices for a in i.article_ids}
            return any(a.article_id in billed for a in articles)
        return any(i.month > month for i in invoices)

    def _unbilled_month(self, contractor, month, invoices, *, is_last):
        """What the contractor is owed for a month that no invoice of theirs covers.

        The default rate per article is a guess for the month just finished, as it always was.
        An earlier month counts only on evidence: articles and an amount in that month's budget sheet.
        """
        if any(i.month == month for i in invoices):
            return None
        articles = RepublicGateway().fetch_articles(contractor, month)
        if self.billed_elsewhere(month, articles, invoices):
            return None
        budget = load_all_amounts(month)
        if not is_last and not (articles and budgeted_amount(budget, contractor)):
            return None
        default_amount, explanation = resolve_amount(budget, contractor, len(articles))
        if not default_amount:
            return None
        return self._build_new_data(articles, default_amount, explanation, month)

    def folder_path(self, contractor, month):
        if isinstance(contractor, GlobalContractor):
            return DRIVE_FOLDER_GLOBAL, month, contractor.name_en.replace(" ", "")
        parts = month.split("-")
        month_folder = f"{parts[1]}-{parts[0]}" if len(parts) == 2 else month
        return DRIVE_FOLDER_RU, month_folder, contractor.display_name.replace(" ", "")

    def _determine_action(self, contractor, inv):
        if contractor.currency == Currency.EUR:
            return (DeliveryAction.SEND_PROFORMA if inv.status == InvoiceStatus.DRAFT
                    else DeliveryAction.PROFORMA_ALREADY_SENT)
        if inv.legium_link:
            return DeliveryAction.SEND_RUB_WITH_LEGIUM
        if inv.status == InvoiceStatus.DRAFT:
            return DeliveryAction.SEND_RUB_DRAFT
        return DeliveryAction.RUB_ALREADY_SENT

    def _build_new_data(self, articles, default_amount, explanation, month):
        return NewInvoiceData(
            default_amount=default_amount, explanation=explanation,
            article_ids=[a.article_id for a in articles],
            num_articles=len(articles), pub_word=self._pub_word(len(articles)), months=[month],
        )

    def _pub_word(self, num):
        return plural_ru(num, "публикация", "публикации", "публикаций") if num else "0 публикаций"
