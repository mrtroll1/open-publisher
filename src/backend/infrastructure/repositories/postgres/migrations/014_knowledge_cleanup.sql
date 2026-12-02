-- 014: Knowledge base cleanup (REP-124).
-- Rows are addressed by id, so on a fresh database every statement but the domain
-- descriptions is a no-op. Nothing is deleted from units_of_knowledge: removed entries
-- become inactive. Rewritten entries get embedding = NULL and are re-embedded on API start.

-- 1. Facts about tables move to the domains the SQL composer reads.
UPDATE units_of_knowledge SET domain = 'republic_db', updated_at = NOW()
WHERE id = 'eed94469-b4c1-4e5a-a61b-70f72b41be25';  -- table thesis (was in domain "meta")

UPDATE units_of_knowledge SET domain = 'redefine_db', updated_at = NOW()
WHERE id = 'b2ebdad6-7150-4209-bb52-388a92fcc2db';  -- audit_log payment flow (was in "databases")

UPDATE units_of_knowledge SET domain = 'agent_db', updated_at = NOW()
WHERE id = '14d490fe-b868-4be1-a216-1f49bd724a83';  -- where digests live (was in "databases")

-- Magazine aliases (posts.magazine_id -> tags.alias): raw chat line rewritten, "weekly" merged in.
UPDATE units_of_knowledge
SET domain = 'republic_db',
    title = 'Журналы и рубрики Republic: tags.alias',
    content = 'Журнал или рубрика статьи: posts.magazine_id ссылается на tags.id (tags._type = 6), журнал определяется по tags.alias.

- power — журнал «Власть»
- money — журнал «Деньги»
- society — журнал «Общество»
- arts — журнал «Культура»
- photo — фотожурнал
- weekly — еженедельник Weekly
- republic — общий журнал, если материал некуда отнести
- proshu_slova — рубрика «Прошу слова» с текстами подписчиков
- propoved — спецпроект «Воскресная проповедь»
- sinopsis — «Синопсис», бесконечный роман Станислава Белковского в частях
- cold_war_eighty — спецпроект к 80-летию холодной войны
- revision — спецпроект «Ревизия 2.0» Ксении Лученко',
    embedding = NULL,
    updated_at = NOW()
WHERE id = '60c7c9c2-f073-4950-9d88-3d4d2a4fcd0a';

-- A Republic channel digest stored under its own domain joins the other digests.
UPDATE units_of_knowledge SET domain = 'competitors', updated_at = NOW()
WHERE id = 'a2bf4772-4309-4808-805d-b8f7d76565d4';

-- 2. Schema descriptions lose the chat line they were taught with ("запомни, пожалуйста, ...").
UPDATE units_of_knowledge
SET content = regexp_replace(content, '^запомни, пожалуйста[^\n]*\n+', ''),
    embedding = NULL,
    updated_at = NOW()
WHERE id IN ('d2e2bfc8-7e47-4198-a706-86f70c35aaea',   -- redefine_db
             '104d5c06-160e-49ce-9378-0762bc528f6c')   -- republic_db
  AND content LIKE 'запомни, пожалуйста%';

-- 3. Duplicates and raw chat lines.
UPDATE units_of_knowledge SET is_active = FALSE, updated_at = NOW()
WHERE id IN (
    'a7d2cc60-13d4-4d7c-a96d-ff434315c27b',  -- agent_db: partial copy of f9e1479d
    'ebf2fd8d-1e3a-4e28-8d51-6e66ed8116f5',  -- agent_db: copy of f9e1479d
    '34a0cbdd-9a5a-4117-b330-00b8505ddacd',  -- agent_db: copy of f9e1479d
    '59ffd818-4190-46e0-92dd-557c392f6c2f',  -- meta: raw chat line with prices, copy of c8c5db74
    '0d56249f-1964-4f6f-b105-2224b96e814a',  -- meta: "republic.ru не работает", copy of core 09a3cc44
    '1126aa28-c9b7-42a7-a1fb-4d5842ca9fa8',  -- raw chat line about alias weekly, merged above
    '52449520-c245-4a7b-b1b1-e856e81572b8'   -- request to edit the republic_db entry, already applied
);

-- 4. Domains: the described ones are offered to the /teach classifier.
INSERT INTO knowledge_domains (name, description) VALUES
    ('republic_db', 'Таблицы, колонки и значения полей базы Republic: статьи, авторы, журналы и теги, комментарии, пользователи'),
    ('redefine_db', 'Таблицы, колонки и значения полей базы Redefine: аккаунты, подписки, платежи, цены, чтения, audit_log'),
    ('agent_db', 'Таблицы, колонки и значения полей внутренней базы бота: знания, сообщения, окружения, run_logs, права'),
    ('tech_support', 'Ответы читателям в техподдержке: подписка, оплата, доступ, аккаунты'),
    ('support_triage', 'Какие данные пользователя нужны, чтобы разобрать обращение в поддержку'),
    ('contractor', 'Контрагенты: сбор данных, договоры, документы'),
    ('payments', 'Выплаты, банковские выписки, бухгалтерия'),
    ('editorial', 'Редакция: состав, рубрики, процессы'),
    ('republic_content', 'Материалы Republic: журналы, форматы, ссылки на статьи'),
    ('internal_releases', 'Релизы и планы продукта: что вышло и что готовится'),
    ('partnership', 'Партнёрства и совместные проекты'),
    ('email_inbox', 'Входящая почта: что приходит и как это разбирать'),
    ('code', 'Кодовая база Republic и Redefine'),
    ('identity', 'Кто ты и как себя ведёшь: правила на все случаи'),
    ('general', 'Всё, что не подходит ни в один другой домен')
ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description;

-- One-off topical domains nobody stores anything in (incl. names glued with commas).
DELETE FROM knowledge_domains
WHERE description = ''
  AND name NOT IN (SELECT domain FROM units_of_knowledge WHERE is_active);
