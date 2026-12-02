# open-publisher

An AI agent with a Telegram interface that runs the back office of
republicmag.io. Live since February 2026; automates my own job.

## What it does
- Monthly accounting
- Document generation and signing, for and with contractors
- Tech support
- Lookups across several databases
- Interactive knowledge base

## How it works
- **Orchestration** — a router classifies each message: clear intent goes straight
  to a tool, everything else enters a ReAct loop (function calling → execute →
  feed results back, up to 10 steps). Tools are resolved per request from a
  permission table keyed by role and chat, so two people asking the same thing
  get different capabilities. Relevant knowledge is retrieved into the system
  prompt; every step is logged to Postgres.
- **Models** — Gemini in two tiers (fast for classification and extraction,
  smart for the loop); the Claude Code CLI runs as a subprocess for code tasks.
- **Approval gates** — nothing leaves the system unseen. Support replies and
  editorial forwards are drafted and held as `PENDING` decisions until I approve,
  edit, or skip them in Telegram; the verdict is written back with who decided.
  Invoices and contracts are generated as drafts and only dispatched on an
  explicit send command. Autonomous goal plans halt at checkpoint tasks and wait.
- Python · Docker · GitLab CI · tests

## Where it goes
Creative initiative, and ownership of its own implementation and use.

## Vision
Backoffice of a small media requires little to none human presense

## Как добавить команду, инструмент или кнопку
Возможность описывается один раз, там же, где регистрируется; `/menu`, `/help`, меню команд Telegram
и контекст агента собираются из этих описаний сами. `tests/test_capabilities.py` падает, пока описание неполное.
- **Slash-команда** — декоратор `@Command(имя, кому, что делает, returns=…, usage=…, example=…, group=…)` над
  обработчиком в `src/client/telegram_bot/handlers/` (реестр — `telegram_bot/commands.py`). Больше ничего:
  роутер вызывает то, что есть в реестре.
- **Инструмент ассистента** — фабрика `make_*_tool` в `src/backend/brain/tools/` с `description`, описаниями
  параметров и `examples`; экспорт в `tools/__init__.py`, `register_tool` в `wiring.py`, права — миграцией
  в `tool_permissions` (как `013_web_scrape_permission.sql`): без строки прав инструмент никому не виден.
- **Кнопка меню подрядчика** — запись в `MENU_ACTIONS` (`src/backend/interact/contractor.py`); сценарий
  без кнопки (файл, ссылка, текст) — строка в `SCENARIOS` там же.
