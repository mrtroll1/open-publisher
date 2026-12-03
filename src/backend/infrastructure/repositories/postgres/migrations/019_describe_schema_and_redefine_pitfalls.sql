-- 019: SQL tools take the query itself (REP-120).
-- 1. describe_schema: visible wherever one of the SQL tools is, to the same roles. The tool itself
--    checks the right to the database asked about, so this row only decides who sees the tool.
-- 2. Redefine pitfalls the queries kept failing on, as knowledge loaded with the schema.
-- 3. audit_log.initiated_by is uuid, not varchar as the schema entry of 017 said.
-- New and rewritten rows get their embedding in the background on API start.

INSERT INTO tool_permissions (tool_name, environment, allowed_roles)
SELECT 'describe_schema', environment, array_agg(DISTINCT role)
FROM tool_permissions, unnest(allowed_roles) AS role
WHERE tool_name IN ('republic_db', 'redefine_db', 'agent_db')
GROUP BY environment
ON CONFLICT DO NOTHING;

INSERT INTO units_of_knowledge (id, tier, domain, title, content, source) VALUES (
    '7c2e4f0a-1b63-4d8e-a5f1-0f1e7a120019', 'meta', 'redefine_db',
    'Грабли SQL-запросов к базе Redefine',
    'На чём ломаются запросы к redefine_db:
- Таблица аккаунтов называется "user" и пишется только в двойных кавычках: from "user" u. Без кавычек user — это имя роли Postgres, и запрос падает с «column u.id does not exist».
- read_stats.article_id — varchar, а не число: article_id = ''117753'', article_id in (''117753'', ''117754'') или article_id::int = 117753. Сравнение с числом даёт «operator does not exist: character varying = integer».
- read_stats.article_authors — json, а не jsonb: json_array_elements(article_authors), автор — elem->>''name''. jsonb_array_elements на этой колонке не работает.
- Статей в Redefine нет: искать статью по заголовку, тексту, автору, журналу или тегу нужно в republic_db (posts.id = read_stats.article_id::int). В read_stats есть только article_title и article_authors, записанные в момент чтения. Это разные базы, join между ними невозможен: сначала статьи из republic_db, потом прочтения из redefine_db по списку id (или наоборот).
- id — uuid: min(id) и max(id) не существуют (нужно id::text), uuid с текстом без приведения не сравнивается. audit_log.initiated_by — uuid: initiated_by = u.id, без ::text.
- Сутки и месяцы считаются по Москве: (created_at at time zone ''Europe/Moscow'')::date.
- Таблицы или колонки нет в этом описании — посмотри describe_schema, не угадывай имя.',
    'seed'
) ON CONFLICT (id) DO NOTHING;

-- The schema entry of 017, addressed by id; the LIKE keeps a reworded entry as it is.
UPDATE units_of_knowledge
SET content = replace(content, 'initiated_by (varchar, who', 'initiated_by (uuid, FK to "user", who'),
    embedding = NULL,
    updated_at = NOW()
WHERE id = 'd2e2bfc8-7e47-4198-a706-86f70c35aaea'
  AND content LIKE '%initiated_by (varchar, who%';
