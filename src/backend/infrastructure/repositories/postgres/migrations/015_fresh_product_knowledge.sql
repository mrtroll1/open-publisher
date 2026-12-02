-- 015: Product knowledge brought up to date (REP-119).
-- Prices are no longer text: {{SUBSCRIPTION_PRICES}} is filled from Redefine subscription_price.
-- The subscription is now bought and managed on republicmag.io (Redefine is the billing behind it),
-- roubles go through Tribute, the iOS app sells through Apple, the support agent can fix subscriptions.
-- Rows are addressed by id (no-ops on a fresh database). Rewritten rows get embedding = NULL
-- and are re-embedded on API start.

-- Prices: the raw chat line "15 евро в месяц или 150 в год. 1995 рублей ..." becomes a live entry.
UPDATE units_of_knowledge
SET domain = 'tech_support',
    title = 'Цены на подписку Republic',
    content = 'Цены на подписку Republic — актуальные, подставляются из базы Redefine (subscription_price):
{{SUBSCRIPTION_PRICES}}

Картой на republicmag.io подписка продаётся в евро. В рублях — через Telegram (Tribute): тарифы там заданы в евро (месяц и год), Tribute пересчитывает их в рубли по своему курсу и добавляет свою комиссию, поэтому точную сумму в рублях показывает сам Tribute. Цены в рублях выше — для тех, у кого осталось прежнее рублёвое автопродление с карты.',
    embedding = NULL, updated_at = NOW()
WHERE id = 'c8c5db74-1dd2-4be6-9215-0f24f068fce8';

-- tech_support, always loaded: how the subscription works and what support can do.
UPDATE units_of_knowledge
SET title = 'Техподдержка: как устроена подписка',
    content = '### Техподдержка: как устроена подписка

Подписка на Republic оформляется и управляется на republicmag.io: оформить — republicmag.io/subscribe, управлять (тариф, автопродление, карта, история платежей, подарок) — republicmag.io/profile#subscription. Старые ссылки redefine.media перенаправляют туда же. Redefine — наш биллинг под капотом: читателю нужен один аккаунт, на Republic, он связан с аккаунтом Redefine. Republic узнаёт о подписке от Redefine по API; старая схема через cookie (быть залогиненным на redefine.media в том же браузере) работает только для аккаунтов, которые ещё не связаны.

Платить можно картой в евро, рублями через Telegram (Tribute) или в iOS-приложении (Apple). У части читателей осталось прежнее рублёвое автопродление с карты.

Письма читателей разбирает агент поддержки: он смотрит аккаунт, подписку и платежи в базах Republic и Redefine и может починить подписку или привязку аккаунтов — изменение выполняется после подтверждения администратора. Возвраты денег, удаление аккаунта и отписку от рассылок он сам не делает.',
    embedding = NULL, updated_at = NOW()
WHERE id = '79e8898c-38ed-4999-a935-54e8f5154c9e';

-- "За что списали 1995 рублей?" — the example no longer names a price or the old link.
UPDATE units_of_knowledge
SET content = replace(replace(content,
        'за что списали 1995 рублей? кто вы такие?', 'за что списали деньги? кто вы такие?'),
        'redefine.media/subscription', 'republicmag.io/profile#subscription'),
    embedding = NULL, updated_at = NOW()
WHERE id = 'f0f50eae-86fc-4bac-944d-2092e4ab0e8d' AND content LIKE '%1995 рублей%';

-- Access problems: one login on Republic instead of "log in to Redefine in the same browser".
UPDATE units_of_knowledge
SET content = '- Иногда бывают проблемы с доступом
    Чтобы читать материалы Republic, нужно войти на republicmag.io в тот аккаунт, к которому привязана подписка. Статус подписки виден на republicmag.io/profile#subscription. Отдельно входить на redefine.media больше не нужно.
    - Если подписка активна, а статьи закрыты — скорее всего, читатель вошёл под другой почтой или его аккаунт Republic не связан с аккаунтом, на котором подписка. Это можно починить.
    - Если подписки не видно — возможно, она на аккаунте с другой почтой, оплачена через Telegram (Tribute) и ещё не привязана или куплена в iOS-приложении под другим аккаунтом.

- Например

Письмо: не открываются статьи целиком

Хороший ответ: Хм. Странно. Ваша подписка активна. А вы вошли на republicmag.io под почтой ...?

Альтернативный хороший ответ: У аккаунта с почтой ... нет активной подписки. Точно ли у вас есть подписка? Может быть, на аккаунте с другой почтой или через Telegram?

Плохой ответ: Здравствуйте. Подписку можно купить по ссылке republicmag.io/subscribe. Если проблема повторится, обратитесь к нам снова.',
    embedding = NULL, updated_at = NOW()
WHERE id = 'a52c3884-b3db-4fa9-84c9-0751c63b20d4';

-- Several accounts: no longer "accounts on Redefine".
UPDATE units_of_knowledge
SET title = 'Иногда бывает так, что у читателя несколько аккаунтов',
    content = '- Иногда бывает так, что у читателя несколько аккаунтов
    Если списали деньги, а написано, что подписка неактивна — значит, скорее всего, подписка на аккаунте с другой почтой (или оформлена через Telegram и ещё не привязана).

- Например

Письмо: списали деньги а подписка неактивна.

Хороший ответ: Хм. А у аккаунта с почтой ... нет активной подписки. Может быть, у вас есть еще один аккаунт?

Хороший ответ: Кажется, что все-таки не списали. Вижу, что оплата была отклонена.',
    embedding = NULL, updated_at = NOW()
WHERE id = 'bafe20dd-7541-4184-8be1-86f9ffac584a';

-- Cancelling: on Republic; Tribute and Apple are cancelled on their side.
UPDATE units_of_knowledge
SET content = '- Иногда просят отменить подписку
    Автопродление отключается на republicmag.io/profile#subscription — доступ остаётся до конца оплаченного периода. Подписку, оформленную через Telegram (Tribute), отменяют в самом Tribute (бот @tribute в Telegram), купленную в iOS-приложении — в подписках Apple ID: из нашей базы их отключить нельзя.',
    embedding = NULL, updated_at = NOW()
WHERE id = '20d5cc80-cd95-400c-9ecf-ef2053238f7a';

-- Roubles: Tribute instead of the old rouble checkout.
UPDATE units_of_knowledge
SET content = '- Иногда спрашивают, как купить подписку в рублях
    В рублях подписка оформляется через Telegram: republicmag.io/subscription/rub. Оплата проходит в сервисе Tribute, он добавляет к цене свою комиссию. После оплаты нужно на той же странице войти в аккаунт Republic и нажать «Войти через Telegram» — тем же Telegram, с которого платили: так подписка привяжется к аккаунту и откроет статьи на сайте. Доступ действует, пока читатель остаётся в платном канале. Отмена автопродления и возврат — на стороне Tribute (бот @tribute в Telegram).',
    embedding = NULL, updated_at = NOW()
WHERE id = '63c5a64b-a977-48cd-8e4b-e0fec1a6da02';

-- Password: one account, on Republic.
UPDATE units_of_knowledge
SET content = '- Иногда пишут, что забыли пароль или что выдают ошибку "аккаунт с такой почтой уже существует"
    Пароль восстанавливается на republicmag.io — по ссылке восстановления в форме входа. Аккаунт у читателя один, на Republic; войти можно и с почтой и паролем, с которыми раньше покупали подписку на redefine.media.',
    embedding = NULL, updated_at = NOW()
WHERE id = '24ac8393-92f7-4a00-b3fe-52da70e22ba9';

-- "No such account": accounts are no longer independent.
UPDATE units_of_knowledge
SET content = '- Иногда пишут, что пытаются войти, а аккаунта с такой почтой якобы нет
    Аккаунт теперь один — на republicmag.io. Тем, кто раньше покупал подписку на redefine.media, заводить новый не нужно: можно войти на Republic с той же почтой и паролем, аккаунт Republic создастся и свяжется с подпиской сам. Если всё равно пишет, что аккаунта нет — скорее всего, опечатка в почте или регистрация была на другую почту (либо через Google или Telegram).

- Например

Письмо: пытаюсь войти, а пишет что нет аккаунта с такой почтой.

Хороший ответ: Проверил. Аккаунта с такой почтой действительно нет. Возможно, вы регистрировались на другую почту?

Хороший ответ: Хм. Вижу, что аккаунт с почтой ... есть. Точно ли вы не опечатались?',
    embedding = NULL, updated_at = NOW()
WHERE id = '5e01b1d2-b09e-4f41-8676-52be21b7cf6a';

-- Refunds: who refunds Tribute and Apple purchases.
UPDATE units_of_knowledge
SET content = '- Иногда просят вернуть деньги (возврат, refund)
    Ты не можешь делать возвраты самостоятельно. Не обещай возврат. Скажи, что передашь запрос и с ними свяжутся. Возврат за подписку через Telegram оформляет Tribute, за покупку в iOS-приложении — Apple: об этом стоит сказать читателю сразу.',
    embedding = NULL, updated_at = NOW()
WHERE id = 'afbd8dab-de41-450d-9331-7e0e468d009c';

-- iOS app: new entry.
INSERT INTO units_of_knowledge (id, tier, domain, title, content, source, visibility)
VALUES ('7ffbe298-4348-4581-bb0f-8cd8edad1390', 'specific', 'tech_support',
        'Иногда пишут про подписку из iOS-приложения',
        '- Иногда пишут про подписку из iOS-приложения
    В iOS-приложении Republic подписка покупается через Apple (In-App Purchase) и привязывается к аккаунту Republic, под которым читатель вошёл в приложение. Отменить автопродление или вернуть деньги за такую покупку можно только через Apple (подписки в настройках Apple ID); из нашей базы это сделать нельзя.',
        'seed', 'public')
ON CONFLICT (id) DO NOTHING;

-- Triage: accounts are linked, the subscription is bought on Republic.
UPDATE units_of_knowledge
SET content = replace(content,
        'Подписка покупается на Redefine (redefine.media). Аккаунты на двух сайтах независимы.',
        'Подписка оформляется на republicmag.io, биллинг ведёт Redefine (redefine.media); аккаунт Republic связан с аккаунтом Redefine. Платят картой, через Telegram (Tribute) или в iOS-приложении (Apple).'),
    embedding = NULL, updated_at = NOW()
WHERE id = '21c6bb95-3741-47c9-9801-98575667e622' AND content LIKE '%Аккаунты на двух сайтах независимы.%';

-- Identity (core): the paragraph about where the subscription is bought.
UPDATE units_of_knowledge
SET content = regexp_replace(content,
        'Технически, Republic.*?(?=\n\n## Кто такой Лука)',
        'Технически, Republic - это сайт с текстовым медиа-контентом, который находится за пейволлом. Чтобы читать материалы целиком, нужна подписка. Она оформляется и управляется прямо на republicmag.io (оформить — republicmag.io/subscribe, управлять — republicmag.io/profile#subscription). Биллинг под капотом ведёт наш отдельный сервис Redefine (redefine.media, за него отвечаю тоже я); старые ссылки redefine.media перенаправляют на Republic. Платить можно картой в евро, рублями через Telegram (сервис Tribute) или в iOS-приложении (через Apple). Republic узнаёт о подписке от Redefine по API: аккаунт Republic хранит redefine_user_id. Старая схема через общую cookie осталась только для аккаунтов, которые ещё не связаны.'),
    embedding = NULL, updated_at = NOW()
WHERE id = '2402f6ae-13d2-49ac-aedd-0c87b0d17e6f' AND content LIKE '%именно на домене redefine.media%';

-- "Скоро будет доступно iOS приложение" (March 2026) is no longer an announcement.
UPDATE units_of_knowledge
SET title = 'Тезисы в статьях и iOS-приложение',
    content = 'Статьи с тезисами (читатели голосуют «согласен» / «не согласен») выходят с 19 марта 2026 года. iOS-приложение Republic существует; подписка в нём оформляется через Apple.',
    embedding = NULL, updated_at = NOW()
WHERE id = '43de087d-dc91-42ba-8bda-de0726feb7a7';
