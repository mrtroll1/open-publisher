"""Contractor interaction handlers."""

import base64
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from backend.commands.budget.redirect import redirect_in_budget, unredirect_in_budget
from backend.commands.contractor.create import ContractorFactory
from backend.commands.contractor.registration import RegistrationParser
from backend.commands.contractor.validate import SWIFT_NEEDED, needs_swift
from backend.commands.contractor.validate import soft_warnings as soft_contractor_warnings
from backend.commands.contractor.validate import validate_fields as validate_contractor_fields
from backend.commands.invoice.generate import GenerateInvoice
from backend.commands.invoice.resolve_amount import fmt_money
from backend.commands.invoice.service import DeliveryAction, InvoiceService
from backend.config import ADMIN_TELEGRAM_TAG, PRODUCT_NAME
from backend.infrastructure.gateways.drive_gateway import DriveGateway
from backend.infrastructure.gateways.republic_gateway import RepublicGateway
from backend.infrastructure.repositories.postgres import DbGateway
from backend.infrastructure.repositories.sheets.contractor_repo import (
    bind_telegram_id,
    change_contractor_type,
    find_contractor_by_id,
    find_contractor_by_telegram_id,
    fuzzy_find,
    load_all_contractors,
    update_contractor_fields,
)
from backend.infrastructure.repositories.sheets.invoice_repo import (
    delete_invoice,
    load_invoices,
    update_invoice_status,
    update_receipt_url,
)
from backend.infrastructure.repositories.sheets.rules_repo import (
    add_redirect_rule,
    find_redirect_rules_by_target,
    remove_redirect_rule,
)
from backend.interact.helpers import (
    InteractContext,
    Payload,
    file_msg,
    invoice_admin_data,
    msg,
    prev_month,
    recent_months,
    respond,
    side_msg,
)
from backend.interact.images import UnreadableImageError, images_to_pdf, is_image
from backend.models import (
    CONTRACTOR_CLASS_BY_TYPE,
    ArticleEntry,
    ContractorType,
    Currency,
    GlobalContractor,
    InvoiceStatus,
    RoleCode,
    SamozanyatyContractor,
    SideMessageTrackType,
)
from backend.models import ResponseDataType as DT

logger = logging.getLogger(__name__)

_CONFIRM_WORDS = {"ок", "ok", "да", "верно", "всё верно", "все верно", "подтверждаю"}
_AMOUNT_RE = re.compile(r"(\d[\d\s]*)([.,]\d{1,2})?\s*(€|eur|евро|₽|руб\.?|рублей|р\.?)?", re.IGNORECASE)
_QUESTION_RE = re.compile(r"Вопрос от .+ \(id (\d+)\):")
_WARNING_VALUE_RE = re.compile(r"\s*\(сейчас: .*\)$", re.DOTALL)  # the value a validation warning quotes
_ASK_ADMIN_ROW = [{"text": f"Передать вопрос {ADMIN_TELEGRAM_TAG}", "data": "ask:admin"}]
_UPDATE_PROMPT = ("Пришлите сами новые реквизиты в свободной форме — например, "
                  "«IBAN DE00…, BIC XXXXXXXX» или «счёт 4081…, БИК 0445…».\n\n"
                  "Отправьте «отмена» для отмены.")


@dataclass(frozen=True)
class MenuAction:
    """Кнопка меню подрядчика. Описана один раз — отсюда клавиатура, обработка нажатия, /menu и контекст агента."""
    key: str  # callback data: menu:<key>
    label: str  # текст кнопки
    what: str  # что произойдёт
    handler: str  # метод ContractorHandlers
    editors_only: bool = False


MENU_ACTIONS = (
    MenuAction("contract", "Подписать договор для выплат",
               "пришлю один документ на подпись — за все неоплаченные месяцы сразу", "sign_doc"),
    MenuAction("update", "Обновить мои платежные данные",
               "попрошу новые реквизиты и покажу, что изменилось", "update_payment_data"),
    MenuAction("editor", "Настроить, за кого я получаю деньги",
               "редакторам: добавить или убрать авторов, за которых приходят деньги", "manage_redirects",
               editors_only=True),
    MenuAction("change_type", "Сменить тип контрагента",
               "самозанятый, ИП или зарубежный контрагент — данные соберу заново", "change_type"),
)

# Что подрядчик может без команд и кнопок: действие interact → описание для /menu и контекста агента
SCENARIOS = {
    "document": "Прислать файл или фото — подписанный документ (PDF или фото страницы, из фото сам сделаю PDF) "
                "сохраню и передам администратору, от самозанятого приму как чек",
    "receipt_link": "Самозанятым: прислать ссылку на чек из «Мой налог» — сохраню к счёту",
    "dm_text": "Написать вопрос текстом — сам не отвечаю, но передам администратору",
}


_NOT_SIGNED = "no"  # signed:no — the photo is not a signed document


def _is_confirm(text: str) -> bool:
    return text.lower().strip(" .!") in _CONFIRM_WORDS


class ContractorHandlers:

    _TYPE_MAP: ClassVar = {
        "1": ContractorType.SAMOZANYATY, "2": ContractorType.IP, "3": ContractorType.GLOBAL,
        "самозанятый": ContractorType.SAMOZANYATY, "ип": ContractorType.IP, "global": ContractorType.GLOBAL,
    }

    _DATA_PROMPTS: ClassVar = {
        ContractorType.SAMOZANYATY: (
            "Отправьте ваши данные в свободной форме или по пунктам:\n\n"
            "- ФИО\n- Серия и номер паспорта\n- ИНН\n- Адрес\n- Email\n"
            "- Банк, номер счёта (рубли), БИК, корр. счёт\n\n"
            "Можно одним сообщением — я разберусь."
        ),
        ContractorType.IP: (
            "Отправьте ваши данные в свободной форме или по пунктам:\n\n"
            "- ФИО\n- ОГРНИП\n- Серия и номер паспорта\n"
            "- Кем выдан, дата выдачи, код подразделения\n"
            "- Email\n- Банк, номер счёта (рубли), БИК, корр. счёт\n\n"
            "Можно одним сообщением — я разберусь."
        ),
        ContractorType.GLOBAL: (
            "Отправьте ваши данные в свободной форме или по пунктам:\n\n"
            "- Полное имя (латиницей)\n- Адрес\n- Email\n"
            "- Название банка, IBAN или номер счёта\n"
            "- BIC/SWIFT — нужен, только если счёт не в формате IBAN\n\n"
            "Можно одним сообщением — я разберусь."
        ),
    }

    # ── Public handlers: entry & menu ──

    def start(self, _payload: Payload, ctx: InteractContext) -> dict:
        if ctx.get("is_admin"):
            return respond([], fsm_state=None)
        return respond([msg(
            "Привет!\n\n"
            "Если вы работаете на Republic и хотите оформить документы — "
            "нажмите кнопку ниже.",
            keyboard=[[{"text": "Я работаю на Republic", "data": "start:contractor"}]],
        )], fsm_state=None)

    def start_callback(self, _payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        if contractor:
            return self._menu_response(contractor)
        self._track(ctx, "name_asked")
        return self._greeting()

    def menu(self, _payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        if contractor:
            return self._menu_response(contractor)
        return self._not_a_contractor()

    def free_text(self, payload: Payload, ctx: InteractContext) -> dict:
        contractor, contractors = self._get_contractor(ctx["user_id"])
        if contractor:
            return self._menu_response(contractor)
        query = payload.get("text", "").strip()
        matches = fuzzy_find(query, contractors, threshold=0.6)
        if matches:
            self._track(ctx, "duplicates_shown")
            return self._suggest_duplicates(matches, query)
        self._track(ctx, "type_asked")
        return self._start_registration(query)

    def dm_text(self, payload: Payload, ctx: InteractContext) -> dict:
        """Free text outside any flow: no LLM guessing — offer actions or hand the question to the admin."""
        contractor, _ = self._get_contractor(ctx["user_id"])
        fsm_data = {**ctx.get("fsm_data", {}), "pending_question": payload.get("text", "").strip()}
        if contractor:
            return respond([msg(
                "Я оформляю документы для выплат и на свободные сообщения не отвечаю.\n\n"
                f"Выберите действие — или я передам ваше сообщение {ADMIN_TELEGRAM_TAG}.",
                keyboard=[*self._menu_keyboard(contractor), _ASK_ADMIN_ROW],
            )], fsm_data=fsm_data)
        return respond([msg(
            f"Я бот для оформления выплат {PRODUCT_NAME} и на свободные сообщения не отвечаю.\n\n"
            f"Если вы работаете на {PRODUCT_NAME} — нажмите кнопку ниже, оформим документы. "
            f"Или я передам ваше сообщение {ADMIN_TELEGRAM_TAG}.",
            keyboard=[[{"text": f"Я работаю на {PRODUCT_NAME}", "data": "start:contractor"}], _ASK_ADMIN_ROW],
        )], fsm_data=fsm_data)

    def ask_admin(self, _payload: Payload, ctx: InteractContext) -> dict:
        fsm_data = dict(ctx.get("fsm_data", {}))
        question = fsm_data.pop("pending_question", "")
        if not question:
            return respond([msg("Напишите вопрос одним сообщением, и я предложу его передать.")])
        contractor, _ = self._get_contractor(ctx["user_id"])
        sender = contractor.display_name if contractor else "незарегистрированного пользователя"
        sides = [side_msg(admin_id, text=f"Вопрос от {sender} (id {ctx['user_id']}):\n\n{question}\n\n"
                                         "Ответьте на это сообщение — я перешлю ответ.")
                 for admin_id in ctx.get("admin_ids", [])]
        return respond([msg(f"Передал {ADMIN_TELEGRAM_TAG}. Ответ придёт в этот чат.")],
                       side_messages=sides, fsm_data=fsm_data)

    def admin_answer(self, payload: Payload, _ctx: InteractContext) -> dict:
        """Admin replied to a forwarded question — deliver the answer to its author."""
        asker = _QUESTION_RE.match(payload.get("reply_text", ""))
        if not asker:
            return respond([msg("Не нашёл, кому переслать ответ.")])
        answer = f"Ответ от {ADMIN_TELEGRAM_TAG}:\n\n{payload.get('text', '').strip()}"
        return respond([msg("Ответ отправлен.")], side_messages=[side_msg(int(asker.group(1)), text=answer)])

    def type_selection(self, payload: Payload, ctx: InteractContext) -> dict:
        text = payload.get("text", "").strip().rstrip(".")
        ctype = self._TYPE_MAP.get(text.lower())
        if not ctype:
            return respond([msg("Пожалуйста, выберите 1, 2 или 3.")])
        prev_fsm = ctx.get("fsm_data", {})
        alias = prev_fsm.get("alias", "")
        fsm_data = {"contractor_type": ctype.value,
                    "collected_data": {"aliases": [alias]} if alias else {}}
        if prev_fsm.get("claiming_stub_id"):
            fsm_data["claiming_stub_id"] = prev_fsm["claiming_stub_id"]
        if prev_fsm.get("changing_type_id"):
            fsm_data["changing_type_id"] = prev_fsm["changing_type_id"]
        self._track(ctx, "data_asked", contractor_type=ctype.value)
        return respond(
            [msg(self._DATA_PROMPTS[ctype])], fsm_state="waiting_data",
            fsm_data=fsm_data,
        )

    def data_input(self, payload: Payload, ctx: InteractContext) -> dict:
        fsm_data = ctx.get("fsm_data", {})
        ctype = ContractorType(fsm_data["contractor_type"])
        raw_text = payload.get("text", "").strip()
        collected = fsm_data.get("collected_data", {})
        if ctx.get("progress"):
            ctx["progress"].emit("parse_data", "Обрабатываю данные")
        parsed = {} if collected and _is_confirm(raw_text) else self._parse_input(raw_text, ctype, collected)
        if "parse_error" in parsed:
            return respond([msg("Не удалось обработать сообщение. Попробуйте отправить данные ещё раз.")])
        return self._process_parsed(parsed, collected, ctype, fsm_data, raw_text, ctx)

    def verification_code(self, payload: Payload, ctx: InteractContext) -> dict:
        fsm_data = ctx.get("fsm_data", {})
        contractor = find_contractor_by_id(fsm_data.get("pending_contractor_id"), load_all_contractors())
        if not contractor:
            return respond([msg("Контрагент не найден.")], fsm_state=None)
        code = payload.get("text", "").strip()
        if code.casefold() == contractor.secret_code.casefold():
            return self._bind_contractor(contractor, ctx)
        return self._verification_failed(fsm_data)

    def sign_doc(self, _payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return self._not_a_contractor()
        if ctx.get("progress"):
            ctx["progress"].emit("find_unpaid", "Ищу неоплаченные публикации")
        invoices = self._own_invoices(contractor)
        return (self._start_invoice_flow(contractor, invoices, {})
                or self._deliver_open_invoice(contractor, invoices, ctx.get("admin_ids", []))
                or self._no_publications())

    def amount_input(self, payload: Payload, ctx: InteractContext) -> dict:
        fsm_data = ctx.get("fsm_data", {})
        contractor = find_contractor_by_id(fsm_data.get("invoice_contractor_id"), load_all_contractors())
        if not contractor:
            return respond([msg("Контрагент не найден.")], fsm_state=None)
        text = payload.get("text", "").strip()
        amount = self._parse_amount(text, fsm_data.get("invoice_default_amount", 0))
        if amount is None:
            return respond([msg(
                "Не понял сумму. Отправьте только число (например, 30000) или «ок» для подтверждения.\n\n"
                f"Если публикации посчитаны неверно — я передам ваше сообщение {ADMIN_TELEGRAM_TAG}.",
                keyboard=[_ASK_ADMIN_ROW],
            )], fsm_data={**fsm_data, "pending_question": text})
        months = fsm_data.get("invoice_months") or [fsm_data["invoice_month"]]
        return self._generate_contractor_invoice(contractor, months, fsm_data["invoice_article_ids"], amount, ctx)

    def update_payment_data(self, _payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return self._not_a_contractor()
        return respond(
            [msg(_UPDATE_PROMPT)], fsm_state="waiting_update_data")

    def update_data(self, payload: Payload, ctx: InteractContext) -> dict:
        text = payload.get("text", "").strip()
        if text.lower() == "отмена":
            return respond([msg("Обновление отменено.")], fsm_state=None)
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return respond([msg("Контрагент не найден.")], fsm_state=None)
        return self._apply_data_update(text, contractor, ctx.get("admin_ids", []))

    def manage_redirects(self, _payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor or contractor.role_code != RoleCode.REDAKTOR:
            return self._not_a_contractor()
        return self._show_editor_sources(contractor)

    def editor_source_name(self, payload: Payload, ctx: InteractContext) -> dict:
        text = payload.get("text", "").strip()
        if text.lower() == "отмена":
            return respond([msg("Добавление отменено.")], fsm_state=None)
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return respond([msg("Контрагент не найден.")], fsm_state=None)
        return self._add_editor_source(text, contractor)

    def dup_callback(self, payload: Payload, ctx: InteractContext) -> dict:
        callback_data = payload.get("callback_data", "")
        if callback_data == "dup:new":
            self._track(ctx, "type_asked")
            return respond([self._type_selection_prompt()], fsm_state="waiting_type")
        contractor_id = callback_data.removeprefix("dup:")
        contractor = find_contractor_by_id(contractor_id, load_all_contractors())
        if not contractor:
            return respond([msg("Контрагент не найден.")])
        return self._verify_or_reject(contractor, ctx)

    def esrc_callback(self, payload: Payload, ctx: InteractContext) -> dict:  # noqa: PLR0911
        data = payload.get("callback_data", "").removeprefix("esrc:")
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return respond([msg("Контрагент не найден.")])
        if data.startswith("rm:"):
            return self._remove_editor_source(data.removeprefix("rm:"), contractor)
        if data == "add":
            return respond([msg("Введите имя автора.\nОтправьте «отмена» для отмены.")],
                          fsm_state="waiting_editor_source_name")
        if data == "back":
            return respond([msg("Что хотите сделать?", keyboard=self._menu_keyboard(contractor))])

        fsm_data = ctx.get("fsm_data", {})
        source_name = fsm_data.get("pending_source_name", "")
        editor_id = fsm_data.get("editor_id", contractor.id)
        contractors = load_all_contractors()
        editor = find_contractor_by_id(editor_id, contractors) or contractor

        if data.startswith("link:"):
            linked_id = data.removeprefix("link:")
            linked = find_contractor_by_id(linked_id, contractors)
            name = linked.display_name if linked else source_name
            return self._finalize_editor_source(name, editor)
        if data == "stub":
            return self._create_stub_and_link(source_name, editor, contractors)
        if data == "raw":
            return self._finalize_editor_source(source_name, editor)
        return respond([msg("Неизвестное действие.")])

    def menu_callback(self, payload: Payload, ctx: InteractContext) -> dict:
        key = payload.get("callback_data", "").removeprefix("menu:")
        action = next((a for a in MENU_ACTIONS if a.key == key), None)
        if not action:
            return respond([msg("Неизвестное действие.")])
        return getattr(self, action.handler)(payload, ctx)

    def change_type(self, _payload: Payload, ctx: InteractContext) -> dict:
        """Start type change flow."""
        contractor_id = ctx.get("fsm_data", {}).get("target_contractor_id")
        if contractor_id:
            contractor = find_contractor_by_id(contractor_id, load_all_contractors())
        else:
            contractor, _ = self._get_contractor(ctx["user_id"])
        if not contractor:
            return respond([msg("Контрагент не найден.")], fsm_state=None)
        if contractor.is_stub:
            return respond([msg("Заглушка не имеет типа.")], fsm_state=None)
        self._track(ctx, "type_asked", flow="change_type", contractor_id=contractor.id)
        return respond(
            [msg(f"Текущий тип: {contractor.type.value}. Выберите новый тип:"),
             self._type_selection_prompt()],
            fsm_state="waiting_type",
            fsm_data={"alias": contractor.display_name,
                      "changing_type_id": contractor.id},
        )

    def document(self, payload: Payload, ctx: InteractContext) -> dict:
        contractor, _ = self._get_contractor(ctx["user_id"])
        try:
            return self._accept_document(contractor, payload, ctx)
        except UnreadableImageError:
            return respond([msg("Не получилось открыть это изображение: файл повреждён или слишком большой. "
                               "Пришлите, пожалуйста, другое фото или PDF.\n\n"
                               f"Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}.")])

    def _accept_document(self, contractor, payload: Payload, ctx: InteractContext) -> dict:
        is_photo = bool(payload.get("file_b64")) and is_image(payload.get("mime", ""), payload.get("filename", ""))
        # GlobalContractor: a photo of the signed page, saved once the contractor confirms
        if isinstance(contractor, GlobalContractor) and is_photo:
            return self._signed_photo(contractor, payload)
        # Samozanyaty: receipt upload
        if isinstance(contractor, SamozanyatyContractor) and payload.get("file_b64"):
            if is_photo and payload.get("more_files_b64"):  # an album is one receipt, a page per photo
                payload = {**payload, "file_b64": self._photos_pdf_b64(payload), "mime": "application/pdf"}
            return self._handle_receipt_upload(contractor, payload, ctx)
        # GlobalContractor: signed PDF upload
        drive_link = self._handle_pdf_upload(contractor, payload, ctx.get("progress"))
        if isinstance(drive_link, dict):
            return drive_link
        return self._document_received(contractor, drive_link, ctx)

    def signed_month_callback(self, payload: Payload, ctx: InteractContext) -> dict:
        """The contractor said which sent document the file belongs to, or that the photo is not a signed one."""
        month = payload.get("callback_data", "").removeprefix("signed:")
        if month == _NOT_SIGNED:
            return respond([msg("Хорошо, фото не сохраняю. Если у вас вопрос — напишите его текстом, "
                               "я передам администратору.")], fsm_data={})
        contractor, _ = self._get_contractor(ctx["user_id"])
        pending = ctx.get("fsm_data", {}).get("pending_signed")
        if not contractor or not pending:
            return respond([msg("Сессия истекла. Пожалуйста, отправьте документ ещё раз.")], fsm_data={})
        if month not in [i.month for i in self._sent_invoices(contractor.id)]:
            return respond([msg(f"Документ за {month} уже подписан или не найден.")], fsm_data={})
        link = self._save_signed_pdf(contractor, month, pending["filename"],
                                     base64.b64decode(pending["file_b64"]), ctx.get("progress"))
        result = self._document_received(contractor, link, ctx)
        result["fsm_data"] = {}
        return result

    def non_document(self, _payload: Payload, ctx: InteractContext) -> dict:
        if ctx.get("fsm_state") is not None:
            return respond([msg("Пожалуйста, отправьте текстовое сообщение.")])
        contractor, _ = self._get_contractor(ctx["user_id"])
        if isinstance(contractor, GlobalContractor):
            return respond([msg(
                "Мы ожидаем от вас подписанный документ — PDF или фото подписанной страницы. "
                "Пожалуйста, отправьте его в этот чат.\n\n"
                f"Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}.")])
        return respond([])

    # ── Private helpers ──

    def _track(self, ctx, step, *, flow=None, **fields):
        """Registration funnel: which step this person reached (table registration_steps)."""
        fsm_data = ctx.get("fsm_data", {})
        flow = flow or ("claim_stub" if fsm_data.get("claiming_stub_id")
                        else "change_type" if fsm_data.get("changing_type_id") else "registration")
        fields.setdefault("contractor_id", fsm_data.get("claiming_stub_id") or fsm_data.get("changing_type_id"))
        try:  # metrics never fail a registration: the contractor may already be saved
            DbGateway().log_registration_step(ctx["user_id"], flow, step, **fields)
        except Exception:
            logger.exception("Registration step %s not logged", step)

    def _mark_final_parse(self, validation_id):
        """The parse a contractor was created from: is_final in its log row."""
        try:
            DbGateway().update_metadata(validation_id, {"is_final": True})
        except Exception:
            logger.exception("Parse %s not marked final", validation_id)

    def _binding_flow(self, contractor):
        return "claim_stub" if contractor.is_stub else "link"

    def _get_contractor(self, user_id):
        contractors = load_all_contractors()
        return find_contractor_by_telegram_id(user_id, contractors), contractors

    def _greeting(self):
        return respond([msg(
            "Здравствуйте! Я бот для оформления оплаты.\n\n"
            f"Под каким именем/псевдонимом вы работаете на {PRODUCT_NAME}?"
        )], fsm_state="lookup")

    def _not_a_contractor(self):
        return respond([msg(
            "Эта функция доступна только для контрагентов Republic.\n\n"
            "Если вы работаете на Republic — нажмите /start."
        )])

    def _menu_keyboard(self, contractor):
        is_editor = contractor.role_code == RoleCode.REDAKTOR
        return [[{"text": a.label, "data": f"menu:{a.key}"}]
                for a in MENU_ACTIONS if is_editor or not a.editors_only]

    def _menu_response(self, contractor):
        return respond(
            [msg("Что хотите сделать?", keyboard=self._menu_keyboard(contractor))],
            fsm_state=None,
        )

    def _dup_label(self, c):
        alias = c.aliases[0] if c.aliases else ""
        return f"{alias} ({c.display_name})" if alias and alias != c.display_name else c.display_name

    def _editor_keyboard(self, rules):
        rows = [[{"text": f"❌ {r.source_name}", "data": f"esrc:rm:{r.source_name}"}] for r in rules]
        if rules:
            text = "Сейчас вы получаете деньги за:\n" + "".join(f"\n  - {r.source_name}" for r in rules)
        else:
            text = "У вас пока нет привязанных авторов."
        rows += [
            [{"text": "Добавить автора", "data": "esrc:add"}],
            [{"text": "← Назад", "data": "esrc:back"}],
        ]
        return text, rows

    def _show_editor_sources(self, contractor):
        rules = find_redirect_rules_by_target(contractor.id)
        text, keyboard = self._editor_keyboard(rules)
        return respond([msg(text, keyboard=keyboard)])

    def _type_selection_prompt(self):
        return msg("Какой у вас статус?\n\n"
                   "1. Самозанятый (хочу получать в рублях)\n"
                   "2. ИП (хочу получать в рублях)\n"
                   "3. Зарубежный контрагент (хочу получать в евро)\n\n"
                   "Отправьте цифру (1, 2 или 3).")

    def _no_publications(self):
        return respond([msg("Неоплаченных публикаций не найдено.\n"
                           f"Если это ошибка — напишите об этом сюда, я передам {ADMIN_TELEGRAM_TAG}.")])

    def _own_invoices(self, contractor):
        return [i for i in load_invoices() if i.contractor_id == contractor.id]

    def _start_invoice_flow(self, contractor, invoices, fsm_data):
        """One amount and one document for every recent month not invoiced yet."""
        data = InvoiceService().prepare_unpaid(contractor, recent_months(), invoices)
        if not data:
            return None
        new_data = {**fsm_data, "invoice_contractor_id": contractor.id,
                    "invoice_months": data.months, "invoice_article_ids": data.article_ids,
                    "invoice_default_amount": data.default_amount}
        return respond([msg(data={"type": DT.INVOICE_PROMPT, "pub_word": data.pub_word,
                                  "month": ", ".join(data.months), "explanation": data.explanation,
                                  "default_amount": data.default_amount})],
                       fsm_state="waiting_amount", fsm_data=new_data)

    def _deliver_open_invoice(self, contractor, invoices, admin_ids):
        """Everything is invoiced: resend the latest recent document that is still waiting for a signature."""
        recent = recent_months()
        waiting = [i.month for i in invoices
                   if i.month in recent and i.status in (InvoiceStatus.DRAFT, InvoiceStatus.SENT)]
        return self._deliver_existing_invoice(contractor, max(waiting), admin_ids) if waiting else None

    def _deliver_existing_invoice(self, contractor, month, admin_ids):
        result = InvoiceService().resolve_existing(contractor, month)
        if not result:
            return None
        pdf = result.prepared.pdf_bytes
        filename = f"{contractor.display_name}+Unsigned.pdf"
        return self._dispatch_delivery(result.action, result.prepared.invoice,
                                       contractor, month, pdf, filename, admin_ids)

    def _dispatch_delivery(self, action, inv, contractor, month, pdf, filename, admin_ids):  # noqa: PLR0913
        if action == DeliveryAction.SEND_PROFORMA:
            return self._send_proforma(inv, month, pdf, filename)
        if action == DeliveryAction.PROFORMA_ALREADY_SENT:
            return respond([msg("Ваша проформа уже отправлена, проверьте историю чата.")])
        if action == DeliveryAction.SEND_RUB_WITH_LEGIUM:
            return self._send_rub_legium(inv, month, pdf, filename)
        if action == DeliveryAction.SEND_RUB_DRAFT:
            return self._send_rub_draft(contractor, inv, month, pdf, filename, admin_ids)
        if action == DeliveryAction.RUB_ALREADY_SENT:
            return respond([msg("Ссылка на Легиум уже отправлена, проверьте историю чата.")])
        return None

    def _send_proforma(self, inv, month, pdf, filename):
        update_invoice_status(inv.contractor_id, month, InvoiceStatus.SENT)
        return respond([file_msg(pdf, filename,
                                 "Ваша проформа. Пожалуйста, подпишите и отправьте обратно в этот чат.")])

    def _send_rub_legium(self, inv, month, pdf, filename):
        if inv.status == InvoiceStatus.DRAFT:
            update_invoice_status(inv.contractor_id, month, InvoiceStatus.SENT)
        caption = (f"Ссылка на Легиум:\n\n{inv.legium_link}\n\n"
                   f"Перейдите по ссылке и подпишите. "
                   f"Если в документе есть ошибка — напишите {ADMIN_TELEGRAM_TAG}.")
        return respond([file_msg(pdf, filename, caption)])

    def _send_rub_draft(self, contractor, inv, month, pdf, filename, admin_ids):  # noqa: PLR0913
        caption = "Ваш счёт-оферта. Скоро пришлю ссылку на Легиум."
        sides = [side_msg(
            admin_id, data=invoice_admin_data(contractor, month, inv.amount),
            file=(pdf, filename),
            track={"type": SideMessageTrackType.ADMIN_REPLY,
                   "contractor_telegram": contractor.telegram or "",
                   "contractor_id": contractor.id},
        ) for admin_id in admin_ids]
        return respond([file_msg(pdf, filename, caption)], side_messages=sides)

    def _suggest_duplicates(self, matches, query):
        buttons = [[{"text": self._dup_label(c), "data": f"dup:{c.id}"}] for c, _ in matches[:5]]
        buttons.append([{"text": "Я новый контрагент", "data": "dup:new"}])
        return respond(
            [msg("Похожие контрагенты уже есть в базе.\n"
                 "Если это вы — нажмите на соответствующую кнопку.", keyboard=buttons)],
            fsm_data={"alias": query},
        )

    def _start_registration(self, query):
        return respond(
            [msg("Не нашёл вас в базе. Давайте зарегистрируемся!"),
             self._type_selection_prompt()],
            fsm_state="waiting_type",
            fsm_data={"alias": query},
        )

    def _parse_input(self, raw_text, ctype, collected):
        prev_warnings = ([*validate_contractor_fields(collected, ctype), *soft_contractor_warnings(collected, ctype)]
                         if collected else [])
        return RegistrationParser().parse(raw_text, ctype, collected, prev_warnings or None)

    def _process_parsed(self, parsed, collected, ctype, fsm_data, raw_text, ctx):  # noqa: PLR0913
        llm_comment = parsed.pop("comment", None)
        validation_id = parsed.pop("_validation_id", None)
        self._merge_parsed(parsed, collected, validation_id)
        cls = CONTRACTOR_CLASS_BY_TYPE[ctype]
        _, missing = ContractorFactory().check_complete(collected, cls.required_fields())
        blocking = validate_contractor_fields(collected, ctype)
        shown = fsm_data.get("shown_warnings", [])
        soft = self._unseen_soft_warnings(collected, ctype, llm_comment, shown)
        if missing or blocking or soft:
            fsm_data = {**fsm_data, "shown_warnings": [*shown, *soft]}
            progress = self._registration_progress(cls, collected, missing, [*blocking, *soft.values()], fsm_data)
            progress["messages"][0]["data"]["can_confirm"] = not missing and not blocking
            self._track(ctx, "data_incomplete", contractor_type=ctype.value,
                        details=self._incomplete_details(missing, blocking, soft))
            return progress
        return self._complete_registration(collected, ctype, cls, raw_text, ctx)

    def _incomplete_details(self, missing, blocking, soft):
        """What stopped the registration — field names and warning kinds only, never the contractor's values."""
        return {"missing": list(missing),
                "blocking": [_WARNING_VALUE_RE.sub("", w) for w in blocking],
                "soft": [_WARNING_VALUE_RE.sub("", w) for key, w in soft.items() if key != "llm_comment"],
                "llm_comment": "llm_comment" in soft}

    def _unseen_soft_warnings(self, collected, ctype, llm_comment, shown):
        """Soft warnings (heuristics, LLM comment) are shown once: the contractor may know better."""
        soft = {w: w for w in soft_contractor_warnings(collected, ctype)}
        if llm_comment:
            soft["llm_comment"] = llm_comment
        return {key: text for key, text in soft.items() if key not in shown}

    def _merge_parsed(self, parsed, collected, validation_id):
        for key, value in parsed.items():
            if isinstance(value, str) and value.strip():
                collected[key] = value.strip()
        if validation_id:
            collected["_validation_id"] = validation_id

    def _registration_progress(self, cls, collected, missing, warnings, fsm_data):
        filled = [
            {"label": label, "value": collected[field]}
            for field, label in cls.all_field_labels().items()
            if collected.get(field)
        ]
        return respond(
            [msg(data={"type": DT.REGISTRATION_PROGRESS, "filled": filled,
                       "missing": list(missing.values()) if missing else [],
                       "warnings": warnings})],
            fsm_data={**fsm_data, "collected_data": collected},
        )

    def _complete_registration(self, collected, ctype, cls, raw_text, ctx):
        self._maybe_add_russian_alias(collected, ctype)
        telegram_id = str(ctx["user_id"])
        contractors = load_all_contractors()
        fsm_data = ctx.get("fsm_data", {})
        claiming_stub_id = fsm_data.get("claiming_stub_id")
        changing_type_id = fsm_data.get("changing_type_id")
        if claiming_stub_id:
            contractor, secret_code = self._upgrade_stub(
                claiming_stub_id, collected, ctype, telegram_id, contractors)
        elif changing_type_id:
            contractor = self._execute_type_change(changing_type_id, collected, ctype, contractors)
            if not contractor:
                return respond([msg("Контрагент не найден.")], fsm_state=None)
            secret_code = contractor.secret_code
        else:
            contractor, secret_code = ContractorFactory().create(collected, ctype, telegram_id, contractors)
        self._track(ctx, "completed", contractor_type=ctype.value, contractor_id=contractor.id, completed=True)
        if collected.get("_validation_id"):
            self._mark_final_parse(collected["_validation_id"])
        sides = self._admin_registration_notify(collected, ctype, raw_text, ctx.get("admin_ids", []))
        messages = [self._registration_complete_msg(cls, collected, secret_code)]
        return self._try_invoice_after_registration(contractor, messages, sides)

    def _upgrade_stub(self, stub_id, collected, ctype, telegram_id, contractors):
        return ContractorFactory().upgrade_from_stub(
            stub_id, collected, ctype, telegram_id, contractors)

    def _execute_type_change(self, contractor_id, collected, new_type, contractors):
        old = find_contractor_by_id(contractor_id, contractors)
        if not old:
            logger.error("Contractor %s not found for type change", contractor_id)
            return None
        return change_contractor_type(old, new_type, collected)

    def _maybe_add_russian_alias(self, collected, ctype):
        if ctype != ContractorType.GLOBAL:
            return
        name_en = collected.get("name_en", "")
        if not name_en:
            return
        name_ru = RegistrationParser().translate_name(name_en)
        if name_ru:
            aliases = collected.get("aliases", [])
            if name_ru not in aliases:
                aliases.append(name_ru)
            collected["aliases"] = aliases

    def _admin_registration_notify(self, collected, ctype, raw_text, admin_ids):
        admin_data = {k: v for k, v in collected.items() if v and not k.startswith("_")}
        return [side_msg(admin_id, data={
            "type": DT.NEW_REGISTRATION, "contractor_type": ctype.value,
            "raw_text": raw_text, "parsed_data": admin_data,
        }) for admin_id in admin_ids]

    def _registration_complete_msg(self, cls, collected, secret_code):
        fields = [
            {"label": label, "value": collected.get(field, "")}
            for field, label in cls.all_field_labels().items()
            if collected.get(field)
        ]
        return msg(data={
            "type": DT.REGISTRATION_COMPLETE, "fields": fields,
            "aliases": collected.get("aliases", []),
            "secret_code": secret_code,
        })

    def _try_invoice_after_registration(self, contractor, messages, sides):
        invoice_result = self._start_invoice_flow(contractor, self._own_invoices(contractor), {})
        if invoice_result:
            messages.extend(invoice_result["messages"])
            return respond(messages, side_messages=sides,
                          fsm_state=invoice_result.get("fsm_state"),
                          fsm_data=invoice_result.get("fsm_data"))
        messages.append(self._no_publications()["messages"][0])
        return respond(messages, side_messages=sides, fsm_state=None)

    def _bind_contractor(self, contractor, ctx):
        bind_telegram_id(contractor.id, ctx["user_id"])
        sides = [side_msg(admin_id,
                          text=f"Контрагент {contractor.display_name} привязался к Telegram.")
                 for admin_id in ctx.get("admin_ids", [])]
        self._track(ctx, "type_asked" if contractor.is_stub else "linked", flow=self._binding_flow(contractor),
                    contractor_id=contractor.id, completed=not contractor.is_stub)
        if contractor.is_stub:
            return respond([
                msg(f"Отлично! Вы привязаны как {contractor.display_name}."),
                self._type_selection_prompt(),
            ], side_messages=sides, fsm_state="waiting_type",
               fsm_data={"alias": contractor.display_name, "claiming_stub_id": contractor.id})
        return respond([
            msg(f"Отлично! Вы привязаны как {contractor.display_name}."),
            msg("Что хотите сделать?", keyboard=self._menu_keyboard(contractor)),
        ], side_messages=sides, fsm_state=None)

    def _verification_failed(self, fsm_data):
        attempts = fsm_data.get("verification_attempts", 0) + 1
        if attempts >= 3:
            return respond(
                [msg(f"Превышено количество попыток. Обратитесь к {ADMIN_TELEGRAM_TAG}.")],
                fsm_state=None)
        return respond(
            [msg(f"Неверный код. Осталось попыток: {3 - attempts}.")],
            fsm_data={**fsm_data, "verification_attempts": attempts})

    def _parse_amount(self, text, default):
        """Amount only from a bare number: digits inside a sentence are not an amount."""
        if _is_confirm(text):
            return Decimal(str(default))
        number = _AMOUNT_RE.fullmatch(text)
        if not number:
            return None
        return Decimal(re.sub(r"\s", "", number.group(1)) + (number.group(2) or "").replace(",", "."))

    def _generate_contractor_invoice(self, contractor, months, article_ids, amount, ctx):
        """One document for all `months`; in the invoices sheet it is the row of the last one.

        The articles are the ones the amount was shown for: asking Republic again could return fewer,
        and a month whose articles are missing from the row would be billed a second time.
        """
        if ctx.get("progress"):
            ctx["progress"].emit("generate_invoice", f"Генерирую документ для {contractor.display_name}")
        articles = [ArticleEntry(article_id=a, role_code=contractor.role_code) for a in article_ids]
        try:
            result = GenerateInvoice().create_and_save(contractor, months[-1], amount, articles)
        except Exception as e:
            logger.exception("Generate failed for %s", contractor.display_name)
            return respond([msg(f"Ошибка генерации: {e}")], fsm_state=None)
        return self._format_contractor_invoice(result, contractor, months, ctx.get("admin_ids", []))

    def _format_contractor_invoice(self, result, contractor, months, admin_ids):
        month = months[-1]
        invoice = result.invoice
        pdf = result.pdf_bytes
        filename = f"{contractor.display_name}+Unsigned.pdf"
        messages = [msg("Генерирую документ...")]
        if contractor.currency == Currency.EUR:
            messages.append(file_msg(pdf, filename,
                                     "Ваша проформа. Пожалуйста, подпишите и отправьте обратно в этот чат."))
            update_invoice_status(invoice.contractor_id, month, InvoiceStatus.SENT)
            return respond(messages, fsm_state=None)
        return self._format_rub_invoice(contractor, invoice, ", ".join(months), pdf, filename, messages, admin_ids)

    def _format_rub_invoice(self, contractor, invoice, period, pdf, filename, messages, admin_ids):  # noqa: PLR0913
        messages.append(file_msg(pdf, filename, "Ваш счёт-оферта. Скоро пришлю ссылку на Легиум."))
        sides = [side_msg(
            admin_id, data=invoice_admin_data(contractor, period, invoice.amount),
            file=(pdf, filename),
            track={"type": SideMessageTrackType.ADMIN_REPLY,
                   "contractor_telegram": contractor.telegram or "",
                   "contractor_id": contractor.id},
        ) for admin_id in admin_ids]
        return respond(messages, side_messages=sides, fsm_state=None)

    def _apply_data_update(self, text, contractor, admin_ids):
        parsed = RegistrationParser().parse(text, contractor.type)
        if "parse_error" in parsed:
            return respond([msg("Не удалось обработать сообщение. Попробуйте ещё раз.")])
        labels = CONTRACTOR_CLASS_BY_TYPE[contractor.type].all_field_labels()
        updates = {k: v.strip() for k, v in parsed.items() if k in labels and isinstance(v, str) and v.strip()}
        if not updates:
            return respond([msg("Не нашёл в сообщении новых реквизитов. " + _UPDATE_PROMPT)])
        warnings = validate_contractor_fields(updates, contractor.type)
        if isinstance(contractor, GlobalContractor) and not needs_swift({"swift": contractor.swift, **updates}):
            warnings = [w for w in warnings if w != SWIFT_NEEDED]  # the SWIFT on file covers the new account
        if warnings:
            return respond([msg("Ничего не изменил — проверьте данные и пришлите ещё раз:\n"
                                + "\n".join(f"  ⚠ {w}" for w in warnings))])
        update_contractor_fields(contractor.id, updates)
        changed = "\n".join(f"  {labels[k]}: {v}" for k, v in updates.items())
        sides = [side_msg(admin_id, text=f"{contractor.display_name} обновил данные:\n{changed}")
                 for admin_id in admin_ids]
        return respond([msg(
            f"Обновил:\n{changed}\n\n"
            "Новые реквизиты попадут в следующие документы. Если нужно переделать уже выставленный — "
            f"напишите об этом сюда, я передам {ADMIN_TELEGRAM_TAG}.",
        )], side_messages=sides, fsm_state=None)

    def _add_editor_source(self, source_name, contractor):
        contractors = load_all_contractors()
        matches = fuzzy_find(source_name, contractors, threshold=0.6)
        if matches:
            return self._suggest_source_contractors(matches, source_name, contractor)
        return self._offer_stub_or_raw(source_name, contractor)

    def _suggest_source_contractors(self, matches, source_name, editor):
        buttons = []
        for c, _ in matches[:5]:
            label = f"{c.display_name} (заглушка)" if c.is_stub else c.display_name
            buttons.append([{"text": label, "data": f"esrc:link:{c.id}"}])
        buttons.append([{"text": "Создать заглушку", "data": "esrc:stub"}])
        buttons.append([{"text": "Добавить как есть", "data": "esrc:raw"}])
        return respond(
            [msg(f"Найдены похожие контрагенты для «{source_name}»:", keyboard=buttons)],
            fsm_data={"editor_id": editor.id, "pending_source_name": source_name},
        )

    def _offer_stub_or_raw(self, source_name, editor):
        buttons = [
            [{"text": "Создать заглушку", "data": "esrc:stub"}],
            [{"text": "Добавить как есть", "data": "esrc:raw"}],
        ]
        return respond(
            [msg(f"Контрагент «{source_name}» не найден.", keyboard=buttons)],
            fsm_data={"editor_id": editor.id, "pending_source_name": source_name},
        )

    def _create_stub_and_link(self, source_name, editor, contractors=None):
        if contractors is None:
            contractors = load_all_contractors()
        ContractorFactory().create_stub(source_name, contractors)
        return self._finalize_editor_source(source_name, editor)

    def _finalize_editor_source(self, source_name, editor):
        month = prev_month()
        add_redirect_rule(source_name, editor.id)
        self._drop_stale_draft(editor, month)
        redirect_in_budget(source_name, editor, month)
        rules = find_redirect_rules_by_target(editor.id)
        text, keyboard = self._editor_keyboard(rules)
        return respond([msg(f"Автор «{source_name}» добавлен."),
                        msg(text, keyboard=keyboard)], fsm_state=None)

    def _remove_editor_source(self, source_name, contractor):
        month = prev_month()
        if remove_redirect_rule(source_name, contractor.id):
            self._drop_stale_draft(contractor, month)
            unredirect_in_budget(source_name, contractor, month)
        rules = find_redirect_rules_by_target(contractor.id)
        text, keyboard = self._editor_keyboard(rules)
        return respond([msg(text, keyboard=keyboard)])

    def _drop_stale_draft(self, contractor, month):
        """A redirect changes the month's amount, so its draft is dropped to be made anew.

        Only a draft for that month alone: a document already sent, signed or paid stays,
        and so does one that also covers earlier months (it lists articles from outside the month).
        """
        draft = next((i for i in self._own_invoices(contractor)
                      if i.month == month and i.status == InvoiceStatus.DRAFT), None)
        if not draft:
            return
        try:
            of_month = {a.article_id for a in RepublicGateway().fetch_articles(contractor, month)}
        except Exception:  # Republic down: keep the draft rather than half-apply the redirect
            logger.exception("Stale draft check failed for %s %s", contractor.id, month)
            return
        if set(draft.article_ids) <= of_month:
            delete_invoice(contractor.id, month)

    def _verify_or_reject(self, contractor, ctx):
        if contractor.telegram and contractor.telegram != str(ctx["user_id"]):
            return respond([msg(
                f"{contractor.display_name} уже привязан к другому аккаунту Telegram. "
                f"Обратитесь к {ADMIN_TELEGRAM_TAG}, если это ошибка.")])
        self._track(ctx, "code_asked", flow=self._binding_flow(contractor), contractor_id=contractor.id)
        return respond(
            [msg(f"✓ {contractor.display_name}"),
             msg(f"Введите секретный код для {contractor.display_name}. "
                 f"Если не знаете, обратитесь к {ADMIN_TELEGRAM_TAG}.")],
            fsm_state="waiting_verification",
            fsm_data={"pending_contractor_id": contractor.id, "verification_attempts": 0})

    def _handle_pdf_upload(self, contractor, payload, progress):
        if not isinstance(contractor, GlobalContractor) or not payload.get("file_b64"):
            return None
        if not payload.get("mime", "").endswith("/pdf"):
            return respond([msg("Пожалуйста, отправьте подписанный документ в формате PDF или фотографией.\n\n"
                               f"Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}.")])
        return self._upload_signed_pdf(contractor, payload, progress)

    def _signed_photo(self, contractor, payload: Payload) -> dict:
        """A photo of the signed page is as good as a PDF: nobody should have to convert it by hand.

        But a photo can be anything — a screenshot, a question — so nothing is saved or marked signed
        until the contractor confirms which document it is. No document awaiting a signature: nothing to save.
        """
        sent = self._sent_invoices(contractor.id)
        if not sent:
            return respond([msg(
                "Сейчас у вас нет документа, ожидающего подписи, поэтому фото я не сохранил.\n\n"
                "Подписанный документ можно прислать сюда в PDF или фотографией — после того как получите его "
                f"на подпись. Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}.")])
        pending = {"file_b64": self._photos_pdf_b64(payload), "filename": f"{contractor.display_name}+Signed.pdf"}
        no = [{"text": "Нет", "data": f"signed:{_NOT_SIGNED}"}]
        if len(sent) > 1:
            return self._ask_signed_month(contractor, sent, pending, extra_row=no)
        month = sent[0].month
        return respond([msg(f"Это подписанный документ за {month}?",
                            keyboard=[[{"text": "Да", "data": f"signed:{month}"}], no])],
                       fsm_data={"pending_signed": pending})

    @staticmethod
    def _photos_pdf_b64(payload: Payload) -> str:
        pages = (payload["file_b64"], *(payload.get("more_files_b64") or []))
        return base64.b64encode(images_to_pdf([base64.b64decode(page) for page in pages])).decode()

    def _upload_signed_pdf(self, contractor, payload, progress):
        """The signed PDF belongs to the proforma we sent, not to whatever month is 'previous' today."""
        filename = payload.get("filename", "document")
        sent = self._sent_invoices(contractor.id)
        if len(sent) > 1:
            return self._ask_signed_month(contractor, sent, {"file_b64": payload["file_b64"], "filename": filename})
        month = sent[0].month if sent else prev_month()
        return self._save_signed_pdf(contractor, month, filename, base64.b64decode(payload["file_b64"]), progress)

    def _sent_invoices(self, contractor_id: str) -> list:
        return sorted((i for i in load_invoices()
                       if i.contractor_id == contractor_id and i.status == InvoiceStatus.SENT),
                      key=lambda i: i.month)

    def _ask_signed_month(self, contractor, sent, pending: dict, extra_row: list | None = None) -> dict:
        buttons = [[{"text": f"{i.month} — {fmt_money(int(i.amount), contractor)}", "data": f"signed:{i.month}"}]
                   for i in sent]
        if extra_row:
            buttons.append(extra_row)
        return respond([msg("У вас несколько документов на подписи. К какому относится этот файл?", keyboard=buttons)],
                       fsm_data={"pending_signed": pending})

    def _save_signed_pdf(self, contractor, month, filename, content, progress):
        if progress:
            progress.emit("upload_drive", "Загружаю документ на Google Drive")
        link = DriveGateway().upload_invoice_pdf(contractor, month, filename, content)
        update_invoice_status(contractor.id, month, InvoiceStatus.SIGNED)
        return link

    def _document_received(self, contractor, drive_link, ctx):
        user_id = ctx["user_id"]
        sender_info = contractor.display_name if contractor else f"TG#{user_id}"
        sides = [side_msg(aid, data={"type": DT.DOCUMENT_RECEIVED, "sender": sender_info,
                                     "drive_link": drive_link})
                 for aid in ctx.get("admin_ids", []) if aid != user_id]
        return respond([msg("Спасибо! Документ получен.")], side_messages=sides)

    def _missing_receipt_months(self, contractor_id: str) -> list[str]:
        invoices = load_invoices()
        months = [i.month for i in invoices
                  if i.contractor_id == contractor_id and not i.receipt_url]
        return sorted(set(months))

    def _ask_receipt_month(self, months: list[str], pending: dict) -> dict:
        buttons = [[{"text": m, "data": f"rcpt:{m}"}] for m in months]
        return respond(
            [msg("За какой месяц этот чек?", keyboard=buttons)],
            fsm_data={"pending_receipt": pending},
        )

    def receipt_link(self, payload: Payload, ctx: InteractContext) -> dict:
        user_id = ctx["user_id"]
        contractor, _ = self._get_contractor(user_id)
        if not isinstance(contractor, SamozanyatyContractor):
            return respond([msg("Эта функция доступна только для самозанятых.")])
        url = payload.get("text", "").strip()
        months = self._missing_receipt_months(contractor.id)
        if not months:
            return respond([msg("У вас нет счетов, ожидающих чека.")])
        if len(months) == 1:
            return self._save_receipt_link(contractor, months[0], url, ctx)
        return self._ask_receipt_month(months, {"kind": "link", "url": url})

    def _save_receipt_link(self, contractor, month: str, url: str, ctx) -> dict:
        update_receipt_url(contractor.id, month, url)
        admin_ids = ctx.get("admin_ids", [])
        sides = [side_msg(aid, text=f"Чек (ссылка) от {contractor.display_name} за {month}:\n{url}")
                 for aid in admin_ids]
        return respond([msg(f"Спасибо! Ссылка на чек за {month} сохранена.")], side_messages=sides)

    def _handle_receipt_upload(self, contractor, payload, ctx):
        months = self._missing_receipt_months(contractor.id)
        if not months:
            return respond([msg("У вас нет счетов, ожидающих чека.")])
        if len(months) == 1:
            return self._save_receipt_file(contractor, months[0],
                                           payload["file_b64"],
                                           payload.get("mime", "application/pdf"), ctx)
        return self._ask_receipt_month(months, {
            "kind": "file",
            "file_b64": payload["file_b64"],
            "mime": payload.get("mime", "application/pdf"),
        })

    def _save_receipt_file(self, contractor, month: str, file_b64: str, mime: str, ctx) -> dict:
        content = base64.b64decode(file_b64)
        ext = "jpg" if "image" in mime else "pdf"
        filename = f"Receipt_{contractor.display_name}_{month}.{ext}"
        progress = ctx.get("progress")
        if progress:
            progress.emit("upload_drive", "Загружаю чек на Google Drive")
        link = DriveGateway().upload_receipt(contractor, month, filename, content, mime)
        update_receipt_url(contractor.id, month, link)
        admin_ids = ctx.get("admin_ids", [])
        sides = [side_msg(aid, text=f"Чек от {contractor.display_name} за {month}:\n{link}")
                 for aid in admin_ids]
        return respond([msg(f"Спасибо! Чек за {month} получен.")], side_messages=sides)

    def receipt_month_callback(self, payload: Payload, ctx: InteractContext) -> dict:
        month = payload.get("callback_data", "").removeprefix("rcpt:")
        contractor, _ = self._get_contractor(ctx["user_id"])
        if not isinstance(contractor, SamozanyatyContractor):
            return respond([msg("Эта функция доступна только для самозанятых.")], fsm_data={})
        pending = ctx.get("fsm_data", {}).get("pending_receipt")
        if not pending:
            return respond([msg("Сессия истекла. Пожалуйста, отправьте чек ещё раз.")], fsm_data={})
        if month not in self._missing_receipt_months(contractor.id):
            return respond([msg(f"За {month} чек уже загружен или счёт отсутствует.")], fsm_data={})
        if pending["kind"] == "link":
            result = self._save_receipt_link(contractor, month, pending["url"], ctx)
        else:
            result = self._save_receipt_file(contractor, month,
                                             pending["file_b64"], pending["mime"], ctx)
        result["fsm_data"] = {}
        return result
