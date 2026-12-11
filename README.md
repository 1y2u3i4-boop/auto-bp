# Auto BP: конвейер коротких роликов в n8n

ИИ-агент ведёт выпуск вертикального ролика до 45 секунд для канала про AI security и провалы ИИ. Все решения принимает автор: в формах n8n или кнопками в Telegram-боте.

Процесс: тема → (проверка фактов с веб-поиском, включается настройкой `fact_check`) → сценарий из 6 сцен → озвучка, картинки, музыка и обложка → сборка по шаблону (ffmpeg) и ИИ-контроль качества → тексты для YouTube Shorts, TikTok и Instagram Reels → утверждение автором → загрузка на YouTube → статистика через 48 часов.

## Что в репозитории

- `n8n/docker-compose.yml` — n8n и сервис `media-tools`.
- `n8n/media-tools/` — HTTP-обёртка над ffmpeg: сборка ролика по шаблону, техпроверка, кадры и звук для ИИ-контроля.
- `n8n/workflows/` — экспорт workflow. Главный — `main__…` (форма автора), этапы пронумерованы ②–⑧, бот — `bot__…` и `tg__…`.
- `n8n/data-tables.json` — структура таблиц n8n и настройки канала по умолчанию (жанр, стиль, голос, модели).

## Запуск

1. `cp n8n/.env.example n8n/.env` и заполнить ключи.
2. `cd n8n && docker compose up -d`, открыть http://localhost:5678.
3. Создать в n8n таблицы из `data-tables.json` и заполнить `settings`.
4. Создать credentials:
   - **OpenRouter** — Header Auth, `Authorization: Bearer <ключ OpenRouter>`;
   - **YouTube** — YouTube OAuth2 API, redirect URI `http://localhost:5678/rest/oauth2-credential/callback`.
5. Импортировать workflow и в узлах выбрать свои таблицы и credentials: в экспорте остались ID исходного n8n.
6. Новый выпуск: http://localhost:5678/form/new-release, или в боте `/start`, затем `/new <тема>`.

Модели идут через OpenRouter: Gemini 3.8 Flash (агент, фактчекинг, ИИ-контроль), gpt-audio-mini (озвучка), Gemini Image (картинки сцен и обложка), Lyria (музыка). Модели задаются в таблице `settings`. Выпуск без фактчека стоит около $0.4.

## Метрики и дашборд (ДЗ3)

- Описание метрик: [docs/metrics.md](docs/metrics.md)
- Экономический эффект и ROI (для экзамена): [docs/roi.md](docs/roi.md), пересчёт `python3 metrics/roi.py`
- Дашборд: https://1y2u3i4-boop.github.io/auto-bp/
- Обновление данных: `python3 metrics/export.py` (читает n8n API, пишет `docs/data.js` и сырые CSV в `docs/data/`)
- Живой дашборд на Streamlit (`metrics/app.py`): `cd n8n && docker compose up -d metrics`, затем http://localhost:8501. Читает n8n API напрямую при каждом открытии, кэш 60 секунд. Есть фильтр по периоду и разбор любого выпуска по шагам. Расчёт метрик общий с `export.py`.

