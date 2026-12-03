"""Contractor field validation rules."""

from __future__ import annotations

import re

from backend.models import ContractorType


def _digits_only(val: str) -> str:
    return re.sub(r"\D", "", val)


def _check_email(email: str, warnings: list[str]) -> None:
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email.strip()):
        warnings.append(f"Формат email выглядит некорректно (сейчас: {email})")


def validate_fields(collected: dict, ctype: ContractorType) -> list[str]:
    """Hard checks: payment would fail or the document would be wrong. Block until fixed."""
    warnings: list[str] = []

    if ctype in (ContractorType.SAMOZANYATY, ContractorType.IP):
        _validate_person_fields(collected, warnings)

    if ctype == ContractorType.IP:
        _validate_ip_fields(collected, warnings)

    if ctype == ContractorType.GLOBAL:
        _validate_global_fields(collected, warnings)

    return warnings


def soft_warnings(collected: dict, ctype: ContractorType) -> list[str]:
    """Heuristics that can be wrong (foreign passport, unusual address). Shown once, never block."""
    warnings: list[str] = []
    if ctype in (ContractorType.SAMOZANYATY, ContractorType.IP):
        for field, expected, label in _PASSPORT_CHECKS:
            _check_digit_field(collected.get(field, ""), expected, label, warnings)
        pc = collected.get("passport_code", "")
        if pc and not re.match(r"^\d{3}-?\d{3}$", pc.strip()):
            warnings.append(f"Код подразделения: формат NNN-NNN (сейчас: {pc})")
        _validate_address_ru(collected.get("address", ""), warnings)
    return warnings


_PASSPORT_CHECKS = [
    ("passport_series", 4, "Серия паспорта РФ — 4 цифры"),
    ("passport_number", 6, "Номер паспорта РФ — 6 цифр"),
]

_DIGIT_CHECKS = [
    ("inn", (10, 12), "ИНН должен содержать 10 или 12 цифр"),
    ("bank_account", 20, "Номер счёта должен содержать 20 цифр"),
    ("bik", 9, "БИК должен содержать 9 цифр"),
    ("corr_account", 20, "Корр. счёт должен содержать 20 цифр"),
]


def _check_digit_field(val: str, expected, label: str, warnings: list[str]) -> None:
    if not val:
        return
    length = len(_digits_only(val))
    valid = length in expected if isinstance(expected, tuple) else length == expected
    if not valid:
        warnings.append(f"{label} (сейчас: {val})")


def _validate_person_fields(collected: dict, warnings: list[str]) -> None:
    for field, expected, label in _DIGIT_CHECKS:
        _check_digit_field(collected.get(field, ""), expected, label, warnings)
    _check_email(collected.get("email", ""), warnings)


def _validate_address_ru(address: str, warnings: list[str]) -> None:
    if not address:
        return
    issues = []
    if not re.search(r"\d{6}", address):
        issues.append("почтовый индекс (6 цифр)")
    if not re.search(r"(кв|квартира|офис|оф|пом|комн)\W*\d", address, re.IGNORECASE):
        issues.append("номер квартиры/офиса")
    if issues:
        warnings.append(f"В адресе, возможно, не хватает: {', '.join(issues)}")


def _validate_ip_fields(collected: dict, warnings: list[str]) -> None:
    ogrnip = collected.get("ogrnip", "")
    if ogrnip and len(_digits_only(ogrnip)) != 15:
        warnings.append(f"ОГРНИП должен содержать 15 цифр (сейчас: {len(_digits_only(ogrnip))})")


SWIFT_NEEDED = "Для счёта не в формате IBAN нужен BIC/SWIFT банка"


def _looks_like_iban(account: str) -> bool:
    return bool(re.match(r"^[A-Za-z]{2}", account.strip()))


def needs_swift(collected: dict) -> bool:
    """A transfer by IBAN finds the bank itself; any other account number needs the bank's BIC/SWIFT."""
    account = collected.get("bank_account", "")
    return bool(account.strip()) and not _looks_like_iban(account) and not collected.get("swift", "").strip()


def _validate_global_fields(collected: dict, warnings: list[str]) -> None:
    swift = collected.get("swift", "")
    account = collected.get("bank_account", "")

    if swift and not re.match(r"^[A-Z0-9]{8}([A-Z0-9]{3})?$", swift.strip().upper()):
        warnings.append(f"SWIFT/BIC должен содержать 8 или 11 буквенно-цифровых символов (сейчас: {swift})")
    if needs_swift(collected):
        warnings.append(SWIFT_NEEDED)

    upper_account = account.strip().upper() if account else ""
    if _looks_like_iban(upper_account) and not re.match(r"^[A-Z]{2}\d{2}[A-Z0-9]{4,30}$", upper_account.replace(" ", "")):
        warnings.append(f"Формат IBAN выглядит некорректно (сейчас: {account})")

    _check_email(collected.get("email", ""), warnings)

    address = collected.get("address", "")
    if address and re.search(r"[а-яёА-ЯЁ]", address):
        warnings.append("Адрес должен быть латиницей (English)")
