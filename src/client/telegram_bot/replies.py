"""Centralized bot reply strings, grouped by flow context.

Each class mirrors a flow or domain area. Plain strings for static replies,
.format()-style templates for dynamic ones.

Usage in handlers:
    from telegram_bot import replies
    await message.answer(replies.lookup.not_found)
    await message.answer(replies.invoice.proforma_caption)
    await message.answer(replies.verification.no_articles.format(month=month))
"""

from telegram_bot.config import ADMIN_TELEGRAM_TAG, PRODUCT_NAME

# ── /start ───────────────────────────────────────────────────────────

class start:
    admin = (
        "Привет! Я бот для работы с контрагентами.\n\n"
        "Список доступных комманд: /menu"
    )
    contractor = (
        "Здравствуйте! Я бот для оформления оплаты.\n\n"
        f"Под каким именем/псевдонимом вы работаете на {PRODUCT_NAME}?"
    )


# ── Contractor lookup ────────────────────────────────────────────────

class lookup:
    not_found = "Контрагент не найден."
    no_invoices = "На данный момент нет счетов за {month}."
    fuzzy_match = (
        "Похожие контрагенты уже есть в базе.\n"
        "Если это вы — нажмите на соответствующую кнопку."
    )
    fuzzy_suggestions = "Точного совпадения нет. Возможные варианты:\n{suggestions}"
    new_contractor_btn = "Я новый контрагент"
    selected = "✓ {name}"


# ── Registration ─────────────────────────────────────────────────────

class registration:
    begin = "Не нашёл вас в базе. Давайте зарегистрируемся!"
    type_prompt = (
        "Какой у вас статус?\n\n"
        "1. Самозанятый (хочу получать в рублях)\n"
        "2. ИП (хочу получать в рублях)\n"
        "3. Зарубежный контрагент (хочу получать в евро)\n\n"
        "Отправьте цифру (1, 2 или 3)."
    )
    type_invalid = "Пожалуйста, выберите 1, 2 или 3."
    parse_error = "Не удалось обработать сообщение. Попробуйте отправить данные ещё раз."
    progress_header = "Вот что я уже получил:\n{filled}"
    still_needed = "Ещё нужно: {fields}."
    send_corrections = "Пришлите исправленные/недостающие данные."
    complete_summary = "Ваши данные:\n{summary}\n\nВы добавлены в систему!"
    complete_secret = "\n\nВаш секретный код: *{code}*."
    no_articles = (
        "Публикаций за {month} не найдено.\n"
        f"Если это ошибка — напишите {ADMIN_TELEGRAM_TAG}."
    )


# ── Verification ─────────────────────────────────────────────────────

class verification:
    code_prompt = (
        "Введите секретный код для {name}. "
        f"Если не знаете, обратитесь к {ADMIN_TELEGRAM_TAG}."
    )
    success = "Отлично! Вы привязаны как {name}."
    wrong_code = "Неверный код. Осталось попыток: {remaining}."
    too_many_attempts = f"Превышено количество попыток. Обратитесь к {ADMIN_TELEGRAM_TAG}."
    already_bound = (
        "{name} уже привязан к другому аккаунту Telegram. "
        f"Обратитесь к {ADMIN_TELEGRAM_TAG}, если это ошибка."
    )


# ── Invoice (amount input + delivery) ────────────────────────────────

class invoice:
    amount_prompt = (
        "У вас {pub_word} за {month}.\n"
        "{explanation}\n\n"
        "Отправьте другую сумму или напишите «ок» для подтверждения."
    )
    amount_invalid = "Введите сумму числом или напишите «ок» для подтверждения."
    amount_parse_error = "Не удалось распознать сумму. Попробуйте ещё раз."
    generating = "Генерирую документ..."
    generating_for = "Генерирую документ для {name}..."
    generation_error = "Ошибка генерации: {error}"
    proforma_caption = "Ваша проформа. Пожалуйста, подпишите и отправьте обратно в этот чат."
    rub_invoice_caption = "Ваш счёт-оферта. Скоро пришлю ссылку на Легиум."
    proforma_already_sent = "Ваша проформа уже отправлена, проверьте историю чата."
    legium_already_sent = "Ссылка на Легиум уже отправлена, проверьте историю чата."
    legium_link = (
        "Ссылка на Легиум:\n\n{url}\n\n"
        "Перейдите по ссылке и подпишите. "
        f"Если в документе есть ошибка — напишите {ADMIN_TELEGRAM_TAG}."
    )
    legium_sent = "Ссылка отправлена контрагенту."
    legium_saved = "Контрагент не привязан к Telegram. Ссылка сохранена — отправится через /send_legium_links."
    legium_send_error = "Не удалось отправить: {error}"
    legium_admin_caption = (
        "{name} ({type}) — {month}\n"
        "Сумма: {amount} ₽\n\n"
        "Ответьте на это сообщение ссылкой из Легиума."
    )
    no_articles = "У {name} нет публикаций за {month}."
    delivery_error = (
        "Произошла ошибка при подготовке документа. "
        f"Попробуйте позже или напишите {ADMIN_TELEGRAM_TAG}."
    )


# ── /menu ────────────────────────────────────────────────────────────

class menu:
    prompt = "Что хотите сделать?"


# ── Linked user menu ─────────────────────────────────────────────────

class linked_menu:
    btn_contract = "Подписать договор для выплат"
    btn_update = "Обновить мои платежные данные"
    btn_editor_sources = "Настроить, за кого я получаю деньги"
    update_prompt = "Какие данные вы хотите обновить? Отправьте новые значения в свободной форме.\n\nОтправьте «отмена» для отмены."
    update_success = "Данные обновлены."
    update_cancelled = "Обновление отменено."
    no_changes = "Не удалось распознать изменения. Попробуйте ещё раз или отправьте «отмена»."


# ── Editor sources ───────────────────────────────────────────────────

class editor_sources:
    header = "Сейчас вы получаете деньги за:"
    empty = "У вас пока нет привязанных авторов."
    removed = "Автор «{name}» удалён из списка."
    add_prompt = "Введите имя автора.\nОтправьте «отмена» для отмены."
    added = "Автор «{name}» добавлен."
    add_cancelled = "Добавление отменено."
    btn_add = "Добавить автора"
    btn_remove = "❌"
    btn_back = "← Назад"


# ── Document upload ──────────────────────────────────────────────────

class document:
    received = "Спасибо! Документ получен."
    pdf_reminder = (
        "Мы ожидаем от вас подписанный PDF-документ. "
        "Пожалуйста, отправьте его в этот чат.\n\n"
        f"Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}."
    )
    pdf_required = (
        "Пожалуйста, отправьте подписанный документ в формате PDF.\n\n"
        f"Если возникли вопросы — напишите {ADMIN_TELEGRAM_TAG}."
    )
    forwarded_to_admin = "Документ от {name}:"
    forwarded_drive = "\nСохранено на Drive: {link}"


# ── Admin commands ───────────────────────────────────────────────────

class admin:
    voice_needs_text = (
        "Ответ подрядчику отправьте текстом — голосовое я ему не пересылаю. "
        "То же со ссылкой Легиума, правкой черновика поддержки и записи знаний."
    )
    generate_usage = "Использование: /generate <имя контрагента>"
    articles_usage = "Использование: /articles <имя> [YYYY-MM]"
    lookup_usage = "Использование: /lookup <имя>"
    support_usage = "Использование: /support <вопрос>\nФлаги: -e для технического ответа, -v без префикса"
    support_no_question = "Укажите вопрос после флага -v."
    support_error = "Не удалось получить ответ. Попробуйте позже."
    code_usage = "Использование: /code <запрос>\nФлаги: -e для технического ответа, -v без префикса"
    code_no_query = "Укажите запрос после флагов."
    code_error = "Не удалось выполнить запрос. Попробуйте позже."
    generate_caption = "Документ для {name}"
    proforma_ready = "Проформа готова. Отправьте контрагенту на подпись."
    invoice_ready = "Счёт-оферта готов. Ожидайте ссылки на Легиум."
    budget_generating = "Генерирую бюджетную таблицу за {month}..."
    budget_done = "Таблица готова: {url}"
    budget_error = "Ошибка при создании таблицы: {error}"
    no_draft_global = "Нет неотправленных глобальных счетов за {month}."
    upload_usage = "Прикрепите CSV-файл банковской выписки с подписью:\n/upload_to_airtable [курс EUR→RUB]"
    upload_spletnik_usage = "Прикрепите CSV-выписку ТБанка с подписью:\n/upload_spletnik"
    upload_processing = "Обрабатываю выписку (курс {rate} EUR→RUB)..."
    upload_done = "Загружено {count} записей в Airtable."
    upload_needs_review = "\n⚠ {count} записей требуют проверки (NEEDS REVIEW)."
    upload_error = "Ошибка загрузки: {error}"
    batch_generating = "Генерирую инвойсы за {month}..."
    batch_done = "{prefix}Генерация за {month} завершена."
    batch_counts = (
        "Сгенерировано: {global_} global, "
        "{samozanyaty} самозанятых, {ip} ИП"
    )
    batch_no_generated = "Новых счетов не сгенерировано."
    batch_errors = "Ошибки:\n{errors}"
    batch_no_new = "Нет новых счетов для генерации за {month}."
    send_global_done = "{prefix}Отправлено {count} глобальных счетов за {month}."
    no_legium_pending = "Нет неотправленных ссылок на Легиум за {month}."
    send_legium_done = "{prefix}Отправлено {count} ссылок на Легиум за {month}."
    not_in_budget = "Контрагент {name} не найден в бюджетной таблице за {month}."
    zero_amount = "Сумма для {name} за {month} не указана в бюджетной таблице."
    orphans_none = "Все записи в бюджете за {month} совпадают с контрагентами."
    orphans_found = "В бюджете за {month}, но нет привязанного контрагента ({count}):\n{lines}"
    env_summarize_no_env = "Чат не привязан к окружению. Используйте /env_bind сначала."
    env_summarize_no_telethon = "TELEGRAM_API_ID и TELEGRAM_API_HASH не настроены."
    env_summarize_no_messages = "Не удалось получить сообщения из чата."
    env_summarize_error = "Ошибка: {error}"


# ── Notifications (admin-facing) ────────────────────────────────────

class notifications:
    contractor_linked = "Контрагент {name} привязался к Telegram."
    new_registration = "Новая регистрация ({type}):\n\n{raw_text}"
    new_registration_parsed = "\n\nРаспознанные данные:\n{formatted}"


# ── Tech support ────────────────────────────────────────────────────

class tech_support:
    expired = "(истёк срок — письмо уже обработано)"
    reply_sent = "Ответ отправлен на {addr}"
    send_failed = ("Ответ не отправлен (ошибка: {error}). Письмо могло уйти: проверьте «Отправленные» в Gmail "
                   "перед повтором. Черновик остался, кнопки выше работают.")
    skipped = "Письмо от {from_addr} пропущено"
    draft_header = "--- Черновик ответа ---"
    draft_header_uncertain = "--- Черновик ответа (⚠ не уверен в ответе) ---"
    btn_send = "Отправить"
    btn_skip = "Пропустить"
    draft_header_no_reply = "--- Ответ не требуется ---"
    findings_header = "--- Что нашёл ---"
    actions_header = "--- Изменения в базах (ждут подтверждения) ---"
    actions_done_header = "--- Изменения в базах ---"
    action = "{n}. [{db}] {reason}\n{sql}\n→ {outcome}"
    btn_execute = "Подтвердить изменения"
    revising = "Переписываю..."
    executing = "Выполняю..."
    reply_hint = "Ответьте на это сообщение, чтобы я переписал черновик."


# ── Editorial ──────────────────────────────────────────────────────

class editorial:
    expired = "(истёк срок — письмо уже обработано)"
    forwarded = "Переслано в редакцию от {from_addr}: {subject}"
    skipped = "Письмо от {from_addr} пропущено"
    btn_forward = "Переслать"
    btn_skip = "Пропустить"


# ── Teaching & knowledge management ──────────────────────────────────

class teach:
    usage = "Использование: /teach <текст для запоминания>"


class knowledge:
    empty = "Записей не найдено."
    header = "Записи знаний ({count}):\n"
    entry = "{i}. {title}  ({source})\n   {id}"
    entry_verbose = "{i}. {title}\n   ID: {id}\n   Источник: {source}, {date}\n<pre>{content}</pre>"
    usage = "Использование: /knowledge [-v] [domain] [tier]"
    forget_done = "Запись удалена."
    forget_usage = "Использование: /forget <id>"
    edit_done = "Запись обновлена."
    edit_prompt = "Ответьте на это сообщение с новым текстом записи."
    edit_usage = "Использование: /kedit <id>"
    not_found = "Запись не найдена."


# ── Knowledge search ────────────────────────────────────────────────

class ksearch:
    usage = "Использование: /ksearch <запрос>"
    empty = "Ничего не найдено."
    header = "Результаты поиска «{query}» ({count}):\n"


# ── Environment management ─────────────────────────────────────────

class env:
    usage = "Использование: /env [name] — список всех или детали одного окружения"
    edit_usage = "Использование: /env_edit <name> <field> <value>\nПоля: description, system_context, telegram_handle"
    bind_usage = "Использование: /env_bind <name>"
    create_usage = "Использование: /env_create <name> <описание>"
    not_found = "Окружение не найдено."
    empty = "Окружений не найдено."
    updated = "Окружение «{name}» обновлено: {field}"
    update_failed = "Не удалось обновить окружение «{name}»."
    bound = "Чат привязан к окружению «{name}»."
    created = "Окружение <b>{name}</b> создано."
    unbound = "Чат отвязан от окружения."


# ── Generic ──────────────────────────────────────────────────────────

class generic:
    text_expected = "Пожалуйста, отправьте текстовое сообщение."
