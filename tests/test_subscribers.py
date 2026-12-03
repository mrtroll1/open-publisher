"""Subscriber metrics: fixed SQL over the Redefine DB, site and Tribute together."""

from pathlib import Path

import pytest

from backend.brain.tools import make_query_db_tools, make_subscribers_tool

MIGRATION = (
    Path(__file__).parent.parent
    / "src/backend/infrastructure/repositories/postgres/migrations/017_subscribers_and_tribute.sql"
).read_text()

PERIOD_REPORTS = ["new", "lost", "revenue", "churn"]


class FakeGateway:
    """Stands in for the read-only Redefine connection: remembers the query, returns canned rows."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return self.rows


def _run(report, rows=(), **args):
    gateway = FakeGateway(rows)
    result = make_subscribers_tool(gateway).execute({"report": report, **args}, None)
    return result, gateway.calls


def test_active_subscribers_count_site_and_tribute_and_each_person_once():
    result, [(sql, params)] = _run("active", rows=[
        {"источник": "Tribute", "подписок": 2, "людей": 2},
        {"источник": "сайт", "подписок": 4, "людей": 4},
        {"источник": "всего", "подписок": 6, "людей": 5},
    ])

    assert params == ()
    assert "from subscription" in sql and "from tribute_subscription" in sql
    assert "status = 'ACTIVE' and end_date > now()" in sql
    assert "case ts.status when 'EXPIRED' then 'CANCELLED' else 'ACTIVE' end" in sql  # Tribute: all but EXPIRED
    assert "md5('tribute:' || ts.telegram_user_id)::uuid" in sql  # not linked yet is still a person
    assert "count(distinct user_id)" in sql
    assert "источник: всего | подписок: 6 | людей: 5" in result["result"]
    assert result["result"].startswith("Действующие подписки сейчас")


@pytest.mark.parametrize("report", PERIOD_REPORTS)
def test_period_report_covers_whole_moscow_days(report):
    _, [(sql, params)] = _run(report, date_from="2026-11-01", date_to="2026-11-30")

    assert params == ("2026-11-01", "2026-11-30")
    assert ">= %s::date::timestamp at time zone 'Europe/Moscow'" in sql
    assert "< (%s::date + 1)::timestamp at time zone 'Europe/Moscow'" in sql
    assert sql.count("%s") == 2


@pytest.mark.parametrize("report", PERIOD_REPORTS)
def test_period_report_without_dates_asks_for_them(report):
    result, calls = _run(report)

    assert result == {"error": "Для этого отчёта нужны date_from и date_to"}
    assert calls == []


@pytest.mark.parametrize("report", ["new", "lost", "revenue"])
def test_period_report_reads_tribute_next_to_the_site(report):
    _, [(sql, _)] = _run(report, date_from="2026-11-01", date_to="2026-11-30")

    assert "from subscription" in sql and "from tribute_subscription" in sql


def test_revenue_is_completed_payments_in_roubles_with_tribute_after_its_fee():
    _, [(sql, _)] = _run("revenue", date_from="2026-11-01", date_to="2026-11-30")

    assert "t.status = 'COMPLETED'" in sql
    assert "SUCCEEDED" not in sql  # the status the composed SQL once invented
    assert "coalesce(tp.amount_rub, tp.amount::numeric / 100)" in sql
    assert "t.parent_id is null or parent.status = 'COMPLETED'" in sql


def test_new_and_lost_subscribers_leave_promo_codes_out():
    for report in ("new", "lost"):
        _, [(sql, _)] = _run(report, date_from="2026-11-01", date_to="2026-11-30")
        assert "not s.is_promo" in sql or "not is_promo" in sql


def test_churn_is_failed_monthly_charges_over_all_attempts():
    result, [(sql, _)] = _run(
        "churn", rows=[{"попыток списания": 5, "неудачных": 2, "отток, %": 40.0}],
        date_from="2026-11-01", date_to="2026-11-30",
    )

    assert "type = 'MONTH' and status in ('COMPLETED', 'FAILED')" in sql
    assert "попыток списания: 5 | неудачных: 2 | отток, %: 40.0" in result["result"]


def test_tool_says_what_it_cannot_do_and_takes_over_from_raw_sql():
    tool = make_subscribers_tool(FakeGateway())
    redefine_db = next(t for t in make_query_db_tools({"redefine_db": None}, None) if t.name == "redefine_db")

    assert tool.conversational and not tool.nl_routable
    assert "по изданиям, авторам и статьям здесь не посчитать" in tool.description
    assert "Tribute" in tool.description
    assert "subscribers" in redefine_db.description


def test_migration_grants_the_tool_and_teaches_the_composer_tribute():
    assert "('subscribers', '*', ARRAY['admin'])" in MIGRATION
    assert "('subscribers', 'ceo_group', ARRAY['*'])" in MIGRATION
    for fact in (
        "tribute_subscription", "tribute_payment", "amount_rub",
        "status <> ''EXPIRED'' and expires_at > now()",
        "type (varchar, WEEK, MONTH or YEAR)",
        "currency (varchar, RUB, EUR or TON)",
        "kind (varchar, CARD, PROMO_CODE or TRIBUTE)",
    ):
        assert fact in MIGRATION, fact
    assert "apple_iap" not in MIGRATION  # mobile apps are not active
    # the rewritten entry is re-embedded in the background
    assert "embedding = NULL,\n    updated_at = NOW()\nWHERE id = 'd2e2bfc8-7e47-4198-a706-86f70c35aaea'" in MIGRATION
