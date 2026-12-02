"""Subscriber metrics from the Redefine DB — fixed SQL instead of a composed one.

The queries repeat Redefine's own reports (redefine-back/accounting/src/subscription/use-cases/report):
site subscriptions and Tribute ones live in separate tables and are projected onto the same columns,
so every number is split by origin and nothing is lost when a reader paid through Telegram.
"""

from __future__ import annotations

from backend.brain.tool import Tool, ToolContext

# A reader who paid in Tribute but has not linked an account yet still counts as one person.
_TRIBUTE_PERSON = "coalesce({t}.user_id, md5('tribute:' || {t}.telegram_user_id)::uuid)"
_TRIBUTE_TYPE = "case {t}.period when 'yearly' then 'YEAR' else 'MONTH' end"

# Tribute: CANCELLED only means auto-renewal is off, the paid period still counts; EXPIRED is a loss.
_SUBSCRIPTIONS = f"""(
    select id, user_id, type, currency, auto_renewal, status, end_date, is_promo,
           created_at, updated_at, 'сайт' as origin
    from subscription
    union all
    select ts.id, {_TRIBUTE_PERSON.format(t="ts")}, {_TRIBUTE_TYPE.format(t="ts")}, upper(ts.currency),
           ts.status = 'ACTIVE', case ts.status when 'EXPIRED' then 'CANCELLED' else 'ACTIVE' end,
           ts.expires_at, false, ts.created_at, ts.updated_at, 'Tribute'
    from tribute_subscription ts
)"""

# payment_transaction.amount is always in roubles. A Tribute payment is what reached us after
# Tribute's fee, in minor units of its currency; amount_rub is its rouble value at payment time.
_PAYMENTS = f"""(
    select id, parent_id, subscription_id, amount, type, status, created_at, updated_at, 'сайт' as origin
    from payment_transaction
    union all
    select tp.id, null::uuid, ts.id, coalesce(tp.amount_rub, tp.amount::numeric / 100),
           {_TRIBUTE_TYPE.format(t="tp")}, 'COMPLETED', tp.paid_at, tp.paid_at, 'Tribute'
    from tribute_payment tp
    join tribute_subscription ts on ts.telegram_user_id = tp.telegram_user_id
)"""

# A retry or a refund counts only when the payment it points to went through.
_PAID = "t.status = 'COMPLETED' and (t.parent_id is null or parent.status = 'COMPLETED')"


def _day(column: str) -> str:
    return f"({column} at time zone 'Europe/Moscow')::date"


def _within(column: str) -> str:
    """Both dates inclusive, days are Moscow days."""
    return (f"{column} >= %s::date::timestamp at time zone 'Europe/Moscow' "
            f"and {column} < (%s::date + 1)::timestamp at time zone 'Europe/Moscow'")


# Each report: rows per origin and type, a subtotal per origin and a grand total («всего»).
_REPORTS = {
    "active": (
        "Действующие подписки сейчас: статус ACTIVE и срок не истёк; у Tribute — всё, кроме EXPIRED, с неистёкшим сроком. "
        "В строке «всего» колонка «людей» — уникальные читатели: тот, у кого подписка и на сайте, и в Tribute, посчитан один раз.",
        f"""
        select coalesce(origin, 'всего') as "источник", coalesce(type, 'все') as "тип",
               coalesce(currency, 'все') as "валюта", count(*) as "подписок",
               count(distinct user_id) as "людей",
               count(*) filter (where is_promo) as "по промокоду",
               count(*) filter (where auto_renewal) as "с автопродлением"
        from {_SUBSCRIPTIONS} s
        where status = 'ACTIVE' and end_date > now()
        group by grouping sets ((origin, type, currency), (origin), ())
        order by grouping(origin), origin, grouping(type), type, currency
        """,
    ),
    "new": (
        "Новые подписчики за период: подписка создана в эти дни и в тот же день прошла оплата. "
        "Промокоды не считаются. Сумма — первые платежи в рублях.",
        f"""
        select coalesce(s.origin, 'всего') as "источник", coalesce(s.type, 'все') as "тип",
               count(distinct s.user_id) as "новых подписчиков", coalesce(sum(t.amount), 0) as "сумма, руб"
        from {_SUBSCRIPTIONS} s
        join {_PAYMENTS} t on t.subscription_id = s.id
        left join payment_transaction parent on parent.id = t.parent_id
        where {_within("s.created_at")}
          and {_day("t.created_at")} = {_day("s.created_at")}
          and {_PAID} and not s.is_promo
        group by grouping sets ((s.origin, s.type), (s.origin), ())
        order by grouping(s.origin), s.origin, grouping(s.type), s.type
        """,
    ),
    # A subscription closed on the day it was opened is a failed first payment, not a lost subscriber.
    "lost": (
        "Потерянные подписчики за период: подписка закончилась в эти дни и не продлена. "
        "«Отказались сами» — автопродление было выключено; «не прошло списание» — было включено. Промокоды не считаются.",
        f"""
        select coalesce(origin, 'всего') as "источник", coalesce(type, 'все') as "тип", count(*) as "потеряно",
               count(*) filter (where not auto_renewal) as "отказались сами",
               count(*) filter (where auto_renewal) as "не прошло списание"
        from {_SUBSCRIPTIONS} s
        where {_within("end_date")}
          and status = 'CANCELLED' and not is_promo
          and {_day("created_at")} <> {_day("updated_at")}
        group by grouping sets ((origin, type), (origin), ())
        order by grouping(origin), origin, grouping(type), type
        """,
    ),
    "revenue": (
        "Поступления за период в рублях: успешные платежи, возвраты уже вычтены. Сайт — сумма списания "
        "(евро и TON пересчитаны в рубли по курсу), Tribute — то, что дошло до нас после его комиссии. "
        "«Продления» — платежи не в день оформления подписки. Это деньги от подписок (как в CMS Redefine: "
        "без подарочных покупок без привязки к подписке, ~1% выручки), а не выручка по изданиям и авторам.",
        f"""
        select coalesce(t.origin, 'всего') as "источник", coalesce(t.type, 'все') as "тип",
               count(*) filter (where t.amount > 0) as "платежей", coalesce(sum(t.amount), 0) as "сумма, руб",
               coalesce(sum(t.amount) filter (where {_day("t.created_at")} <> {_day("s.created_at")}), 0)
                   as "из них продления, руб",
               coalesce(sum(t.amount) filter (where t.amount < 0), 0) as "возвраты, руб"
        from {_PAYMENTS} t
        join {_SUBSCRIPTIONS} s on s.id = t.subscription_id
        left join payment_transaction parent on parent.id = t.parent_id
        where {_within("t.updated_at")} and {_PAID}
        group by grouping sets ((t.origin, t.type), (t.origin), ())
        order by grouping(t.origin), t.origin, grouping(t.type), t.type
        """,
    ),
    "churn": (
        "Отток, как в отчётах команды: попытки списания за месячную подписку на сайте за период, "
        "отток = неудачные / все. Tribute списывает сам и о неудачах не сообщает — для него смотри отчёт lost.",
        f"""
        select count(*) as "попыток списания", count(*) filter (where status = 'FAILED') as "неудачных",
               round(100.0 * count(*) filter (where status = 'FAILED') / nullif(count(*), 0), 1) as "отток, %%"
        from payment_transaction
        where type = 'MONTH' and status in ('COMPLETED', 'FAILED') and {_within("created_at")}
        """,
    ),
}


def _format_rows(rows: list[dict]) -> str:
    return "\n".join(" | ".join(f"{k}: {v}" for k, v in row.items()) for row in rows)


def make_subscribers_tool(gateway) -> Tool:
    def fn(args: dict, _ctx: ToolContext) -> dict:
        how, sql = _REPORTS[args["report"]]
        if args["report"] == "active":
            rows = gateway.execute(sql)
        elif not (args.get("date_from") and args.get("date_to")):
            return {"error": "Для этого отчёта нужны date_from и date_to"}
        else:
            rows = gateway.execute(sql, (args["date_from"], args["date_to"]))
        return {"result": f"{how}\n{_format_rows(rows)}"}

    return Tool(
        name="subscribers",
        description=(
            "Подписчики и деньги от подписок Republic — готовые отчёты по базе Redefine, сайт и Tribute "
            "(оплата через Telegram) вместе. На вопросы «сколько подписчиков», «сколько новых», «сколько ушло», "
            "«какой отток», «сколько заработали», «сколько через Tribute» отвечай этим инструментом, "
            "а не через redefine_db. Дни считаются по московскому времени.\n"
            + "\n".join(f"- {name}: {how}" for name, (how, _sql) in _REPORTS.items())
            + "\nВыручку по изданиям, авторам и статьям здесь не посчитать: подписочный доход делится "
            "по прочтениям отдельным алгоритмом — это отчёт Revenue в CMS Redefine, не бот."
        ),
        parameters={
            "type": "object",
            "properties": {
                "report": {"type": "string", "enum": list(_REPORTS), "description": "Какой отчёт нужен"},
                "date_from": {
                    "type": "string",
                    "description": "Первый день периода, YYYY-MM-DD. Нужен всем отчётам, кроме active",
                },
                "date_to": {
                    "type": "string",
                    "description": "Последний день периода включительно, YYYY-MM-DD. Для churn бери целый месяц",
                },
            },
            "required": ["report"],
        },
        fn=fn,
        permissions={},
        examples=[
            "сколько у нас сейчас подписчиков?",
            "сколько заработали на подписках в ноябре?",
            "какой отток за прошлый месяц?",
            "сколько человек платит через Tribute?",
        ],
        nl_routable=False,
        conversational=True,
    )
