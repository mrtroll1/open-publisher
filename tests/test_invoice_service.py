"""Tests for InvoiceService."""

from decimal import Decimal
from unittest.mock import MagicMock, patch

from backend.commands.invoice.batch import GenerateBatchInvoices
from backend.commands.invoice.service import (
    DeliveryAction,
    InvoiceService,
)
from backend.models import ArticleEntry, ContractorType, Currency, Invoice, InvoiceStatus


class TestFolderPath:
    def test_global_contractor(self):
        c = MagicMock(spec=["name_en"])
        c.name_en = "John Doe"
        # Make isinstance check work for GlobalContractor
        with patch("backend.commands.invoice.service.isinstance", side_effect=lambda obj, cls: True):
            _parent, month, name = InvoiceService().folder_path(c, "2025-01")
        assert name == "JohnDoe"
        assert month == "2025-01"

    def test_domestic_contractor(self):
        c = MagicMock()
        c.display_name = "Иван Петров"
        svc = InvoiceService()
        with patch("backend.commands.invoice.service.isinstance", return_value=False):
            _, month_folder, name = svc.folder_path(c, "2025-01")
        assert month_folder == "01-2025"
        assert name == "ИванПетров"


class TestResolveExisting:
    @patch("backend.commands.invoice.service.prepare_existing_invoice", return_value=None)
    def test_returns_none_when_no_invoice(self, _):
        result = InvoiceService().resolve_existing(MagicMock(), "2025-01")
        assert result is None

    @patch("backend.commands.invoice.service.prepare_existing_invoice")
    def test_draft_eur_returns_send_proforma(self, mock_prepare):
        inv = MagicMock(status=InvoiceStatus.DRAFT, legium_link=None)
        mock_prepare.return_value = MagicMock(invoice=inv)
        contractor = MagicMock(currency=Currency.EUR)

        result = InvoiceService().resolve_existing(contractor, "2025-01")

        assert result is not None
        assert result.action == DeliveryAction.SEND_PROFORMA

    @patch("backend.commands.invoice.service.prepare_existing_invoice")
    def test_rub_with_legium(self, mock_prepare):
        inv = MagicMock(status=InvoiceStatus.DRAFT, legium_link="https://legium.test")
        mock_prepare.return_value = MagicMock(invoice=inv)
        contractor = MagicMock(currency=Currency.RUB)

        result = InvoiceService().resolve_existing(contractor, "2025-01")

        assert result.action == DeliveryAction.SEND_RUB_WITH_LEGIUM


SVC = "backend.commands.invoice.service"


def _invoice(month, article_ids=()):
    return Invoice(contractor_id="c1", invoice_number=1, month=month, amount=Decimal(100),
                   currency=Currency.EUR, article_ids=list(article_ids))


def _budgets(by_month):
    """Budget sheets by month: {month: {name: (eur, rub, note)}}; a month without a sheet is empty."""
    return lambda month: by_month.get(month, {})


def _published(by_month):
    """Republic answers with the articles of the asked month."""
    gateway = MagicMock()
    gateway.fetch_articles.side_effect = lambda _c, month: [ArticleEntry(article_id=a) for a in by_month.get(month, [])]
    return gateway


@patch(f"{SVC}.load_all_amounts", return_value={})
@patch(f"{SVC}.RepublicGateway")
class TestPrepareUnpaid:
    MONTHS = ("2026-08", "2026-09", "2026-10", "2026-11")
    author = MagicMock(currency=Currency.EUR, display_name="Author")

    def test_nothing_published_nothing_to_sign(self, mock_gw, _budget):
        mock_gw.return_value = _published({})

        assert InvoiceService().prepare_unpaid(self.author, self.MONTHS, []) is None

    def test_one_month_keeps_the_usual_prompt(self, mock_gw, _budget):
        mock_gw.return_value = _published({"2026-11": ["a1", "a2"]})

        data = InvoiceService().prepare_unpaid(self.author, self.MONTHS, [])

        assert (data.months, data.default_amount, data.article_ids) == (["2026-11"], 200, ["a1", "a2"])
        assert data.explanation == "Сумма: 200€"

    def test_several_months_become_one_sum_with_a_line_per_month(self, mock_gw, mock_budget):
        mock_gw.return_value = _published({"2026-09": ["a1", "a2"], "2026-11": ["a3"]})
        mock_budget.side_effect = _budgets({"2026-09": {"author": (200, 0, "")}})

        data = InvoiceService().prepare_unpaid(self.author, self.MONTHS, [])

        assert data.months == ["2026-09", "2026-11"]
        assert data.default_amount == 300
        assert data.article_ids == ["a1", "a2", "a3"]
        assert data.pub_word == "3 публикации"
        assert data.explanation == "2026-09: 2 публикации — 200€\n2026-11: 1 публикация — 100€\nИтого: 300€"

    def test_month_with_its_own_invoice_is_not_billed_again(self, mock_gw, _budget):
        mock_gw.return_value = _published({"2026-10": ["a1"], "2026-11": ["a2"]})

        data = InvoiceService().prepare_unpaid(self.author, self.MONTHS, [_invoice("2026-10", ["a1"])])

        assert data.months == ["2026-11"]

    def test_months_inside_a_combined_invoice_are_not_billed_again(self, mock_gw, _budget):
        """One document for September-November is the November row; its articles mark the earlier months as billed."""
        mock_gw.return_value = _published({"2026-09": ["a1"], "2026-10": ["a2"], "2026-11": ["a3"]})
        combined = _invoice("2026-11", ["a1", "a2", "a3"])

        assert InvoiceService().prepare_unpaid(self.author, self.MONTHS, [combined]) is None

    def test_earlier_month_outside_its_budget_is_not_a_debt(self, mock_gw, mock_budget):
        """Prod data: the default rate turned old articles of people absent from those budgets into 'debts'."""
        mock_gw.return_value = _published({"2026-08": ["a1"], "2026-09": ["a2"], "2026-10": ["a3"], "2026-11": ["a4"]})
        mock_budget.side_effect = _budgets({
            "2026-08": {"someone else": (300, 0, "")},  # not in the budget
            "2026-09": {"author": (0, 15000, "")},  # in it, but nothing in the contractor's currency
            "2026-10": {"author": (250, 0, "")},
        })

        data = InvoiceService().prepare_unpaid(self.author, self.MONTHS, [])

        assert data.months == ["2026-10", "2026-11"]
        assert data.default_amount == 250 + 100  # October from its budget; November, just finished, by default rate
        assert data.article_ids == ["a3", "a4"]

    def test_earlier_month_without_articles_is_not_a_debt_even_when_budgeted(self, mock_gw, mock_budget):
        """No articles may be a flat rate or Republic not answering: only the month just finished is taken on trust."""
        mock_gw.return_value = _published({})
        mock_budget.return_value = {"author": (500, 0, "")}

        data = InvoiceService().prepare_unpaid(self.author, self.MONTHS, [])

        assert data.months == ["2026-11"]
        assert data.default_amount == 500


@patch("backend.commands.invoice.batch.load_all_amounts", return_value={"author": (100, 0, ""), "other": (100, 0, "")})
@patch("backend.commands.invoice.batch.load_invoices")
def test_batch_for_an_earlier_month_skips_work_already_inside_a_combined_invoice(mock_invoices, _budget):
    """`/generate_invoices 2026-10` after the author signed one document for October-November."""
    mock_invoices.return_value = [_invoice("2026-11", ["a1", "a2"])]
    author = MagicMock(id="c1", display_name="Author", currency=Currency.EUR, type=ContractorType.GLOBAL)
    other = MagicMock(id="c2", display_name="Other", currency=Currency.EUR, type=ContractorType.GLOBAL)
    generate = MagicMock()

    result = GenerateBatchInvoices(_published({"2026-10": ["a1"]}), generate).execute([author, other], "2026-10")

    assert [call.args[0] for call in generate.create_and_save.call_args_list] == [other]
    assert result.errors == ["Author: 2026-10 уже закрыт более поздним счётом"]


@patch("backend.commands.invoice.batch.load_all_amounts", return_value={"author": (500, 0, "")})
@patch("backend.commands.invoice.batch.load_invoices")
def test_batch_for_an_earlier_month_skips_flat_rate_with_a_later_invoice(mock_invoices, _budget):
    """No articles to compare: a later document of the contractor is taken as covering the month."""
    mock_invoices.return_value = [_invoice("2026-11")]
    author = MagicMock(id="c1", display_name="Author", currency=Currency.EUR, type=ContractorType.GLOBAL)
    generate = MagicMock()

    result = GenerateBatchInvoices(_published({}), generate).execute([author], "2026-10")

    generate.create_and_save.assert_not_called()
    assert result.errors == ["Author: 2026-10 уже закрыт более поздним счётом"]
