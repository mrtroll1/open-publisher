-- 017: Subscriber analytics sees Tribute (REP-117).
-- 1. The subscribers tool: fixed reports over the Redefine DB, for the admin and the CEO group.
-- 2. The redefine_db schema the SQL composer reads catches up with Redefine: WEEK subscriptions,
--    TON, payment_method.kind, refunds, Moscow time — and the Tribute tables it never knew about.
-- Rewritten rows get embedding = NULL and are re-embedded in the background on API start.

INSERT INTO tool_permissions (tool_name, environment, allowed_roles) VALUES
    ('subscribers', '*', ARRAY['admin']),
    ('subscribers', 'ceo_group', ARRAY['*'])
ON CONFLICT DO NOTHING;

-- The schema entry is addressed by id: a no-op on a fresh database.
UPDATE units_of_knowledge
SET title = 'Ключевые таблицы и поля в базе данных Redefine',
    content = 'Redefine — биллинг подписки Republic. Все timestamp-колонки — timestamptz; сутки и месяцы считаются по Москве: (колонка at time zone ''Europe/Moscow'').
Подписки, оплаченные через Telegram (Tribute), лежат отдельно — в tribute_subscription и tribute_payment; в subscription и payment_transaction их нет.

ключевые поля таблицы "user" (имя таблицы всегда в кавычках):
id (uuid)
email (varchar)
telegram_id (varchar, Telegram-аккаунт читателя, если известен)
created_at (timestamp)
is_admin (bool)
is_super_admin (bool)

ключевые поля таблицы subscription (подписки, оформленные на сайте):
id (uuid)
user_id (uuid, FK to "user")
type (varchar, WEEK, MONTH or YEAR)
next_type (varchar, WEEK, MONTH or YEAR — тариф следующего продления)
currency (varchar, RUB, EUR or TON)
next_currency (varchar, RUB, EUR or TON)
auto_renewal (bool)
status (varchar, ACTIVE, CANCELLED, WAITING_FOR_PAYMENT)
start_date (timestamp)
end_date (timestamp)
cancelled_at (timestamp, когда читатель отключил автопродление)
is_promo (bool, подписка по промокоду, без оплаты)
referrer (text, страница, с которой оформили подписку)
created_at (timestamp)
updated_at (timestamp)
Действующая подписка: status = ''ACTIVE'' and end_date > now().
Потерянная: status = ''CANCELLED''; если она закрыта в день создания (created_at и updated_at — один день), это неудачная первая оплата, а не ушедший подписчик.

ключевые поля таблицы payment_transaction (каждое списание с карты):
id (uuid)
subscription_id (uuid, FK to subscription)
user_id (uuid, FK to "user")
parent_id (uuid, FK to payment_transaction — исходный платёж для повторной попытки или возврата)
amount (numeric(12,2), всегда в рублях: RUB как есть, EUR и TON пересчитаны по курсу)
currency_amount (numeric, сумма в валюте платежа)
currency (varchar, RUB, EUR or TON)
type (varchar, WEEK, MONTH or YEAR — оплаченный период)
payment_method_id (uuid, FK to payment_method)
status (varchar, COMPLETED, FAILED or IN_PROGRESS — других значений нет)
created_at (timestamp)
updated_at (timestamp)
Возврат — отдельная строка с отрицательным amount и parent_id исходного платежа. Нулевой amount — промокод.
Поступления за период: sum(amount) where status = ''COMPLETED''.

ключевые поля таблицы payment_method:
id (uuid)
user_id (uuid, FK to "user")
kind (varchar, CARD, PROMO_CODE or TRIBUTE)
status (varchar,  ACTIVE, REMOVED, WAITING_FOR_REMOVING or WAITING_FOR_PAYMENT)
created_at (timestamp)
currency (varchar, RUB, EUR or TON)

ключевые поля таблицы subscription_price:
id (uuid)
type (varchar, WEEK, MONTH, YEAR)
currency (varchar, RUB, EUR, TON)
value (numeric(12,2))
status (varchar, ACTIVE, ARCHIVED)
created_at (timestamp)

ключевые поля таблицы read_stats:
id (bigint)
customer_id (uuid, Fk to "user")
article_authors (json, [{"id":"...","name":"..."}])
article_media (text, we only need ''republic'')
article_id (varchar)
article_url (varchar)
created_at (timestamp)
article_published_at (timestamp)

ключевые поля таблицы audit_log:
id (uuid)
action (varchar)
params (jsonb, input parameters (varies by action))
initiated_by (varchar, who triggered it (often empty for system actions))
comment (varchar, human-readable note)
result (jsonb, output/response data (varies by action))
status (varchar, COMPLETED, FAILED)
created_at (timestamp)
updated_at (timestamp)',
    embedding = NULL,
    updated_at = NOW()
WHERE id = 'd2e2bfc8-7e47-4198-a706-86f70c35aaea';

INSERT INTO units_of_knowledge (id, tier, domain, title, content, source) VALUES (
    '5b1d0c3e-6a52-4c0e-9d0b-0f1e7a117017', 'meta', 'redefine_db',
    'Tribute в базе Redefine: tribute_subscription и tribute_payment',
    'Tribute — подписка на Republic, оплаченная через платный Telegram-канал (так платят рублями). Эти подписки и платежи лежат только в tribute_subscription и tribute_payment: в subscription и payment_transaction их нет, поэтому любой подсчёт подписчиков или денег по одной subscription / payment_transaction занижен.

ключевые поля таблицы tribute_subscription (одна строка на Telegram-аккаунт, текущее состояние):
id (uuid)
telegram_user_id (bigint, unique)
telegram_username (varchar)
user_id (uuid, FK to "user"; NULL, пока читатель не привязал Telegram к аккаунту — подписка при этом настоящая и оплаченная)
period (varchar, monthly or yearly)
price (integer, цена тарифа в минимальных единицах валюты: 2000 = 20.00)
amount (integer, сколько дошло до нас после комиссии Tribute, в минимальных единицах)
currency (varchar, в нижнем регистре, обычно eur)
status (varchar, ACTIVE, CANCELLED or EXPIRED; CANCELLED — отключено автопродление, доступ действует до expires_at)
expires_at (timestamp)
linked_at (timestamp, когда привязали к аккаунту)
last_event (varchar), last_event_at (timestamp)
created_at (timestamp), updated_at (timestamp)
Действующая подписка Tribute: status <> ''EXPIRED'' and expires_at > now().
Всего действующих подписчиков = действующие в subscription + действующие в tribute_subscription (один человек может быть в обеих).

ключевые поля таблицы tribute_payment (по строке на каждый оплаченный период; только прошедшие платежи):
id (uuid)
telegram_user_id (bigint; связь с tribute_subscription — по нему)
user_id (uuid, FK to "user"; NULL до привязки)
period (varchar, monthly or yearly)
price (integer, цена тарифа в минимальных единицах)
amount (integer, дошло до нас после комиссии Tribute, в минимальных единицах валюты)
amount_rub (numeric(12,2), то же в рублях по курсу на день платежа — складывается с payment_transaction.amount)
currency (varchar)
event (varchar, new_subscription or renewed_subscription)
paid_at (timestamp)
expires_at (timestamp)
Поступления через Tribute за период: sum(coalesce(amount_rub, amount / 100.0)) по paid_at.',
    'seed'
) ON CONFLICT (id) DO NOTHING;

UPDATE knowledge_domains
SET description = 'Таблицы, колонки и значения полей базы Redefine: аккаунты, подписки, платежи, Tribute, цены, чтения, audit_log'
WHERE name = 'redefine_db';
