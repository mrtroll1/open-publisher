"""Current subscription prices, read from Redefine — never stored as knowledge text."""

from __future__ import annotations

import logging
from decimal import Decimal

logger = logging.getLogger(__name__)

# The weekly plan is on sale only while the Redefine feature flag says so.
_SQL = """SELECT type, currency, value FROM subscription_price
          WHERE status = 'ACTIVE'
            AND (type <> 'WEEK' OR (SELECT is_enabled FROM feature_flag WHERE key = 'show-weekly-plan'))"""
_PERIODS = {"WEEK": "неделя", "MONTH": "месяц", "YEAR": "год"}
_SIGNS = {"EUR": "€", "RUB": "₽"}
_RUB_VAT_PERCENT = 5  # Redefine adds VAT to rouble prices when it charges the card


def _amount(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01')).normalize():f}"


def _price(currency: str, value: Decimal) -> str:
    sign = _SIGNS.get(currency, currency)
    if currency != "RUB":
        return f"{_amount(value)} {sign}"
    charged = value * (100 + _RUB_VAT_PERCENT) / 100
    return f"{_amount(charged)} {sign} ({_amount(value)} {sign} + {_RUB_VAT_PERCENT}% НДС)"


def subscription_prices(redefine) -> str:
    """One line per period, e.g. «- месяц: 20 € или 2625 ₽ (2500 ₽ + 5% НДС)»."""
    if not redefine:
        return "(нет подключения к базе Redefine — цены не называй)"
    try:
        rows = redefine.execute(_SQL)
    except Exception:
        logger.exception("Could not read subscription prices")
        return "(цены сейчас недоступны — не называй их)"
    lines = []
    for period, name in _PERIODS.items():
        prices = sorted((r["currency"], Decimal(str(r["value"]))) for r in rows if r["type"] == period)
        if prices:
            lines.append(f"- {name}: " + " или ".join(_price(*p) for p in prices))
    return "\n".join(lines)
