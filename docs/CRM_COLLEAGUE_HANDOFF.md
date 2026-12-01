# CRM СНГ · передача разработчику

## Что работает на проде

Состав рабочего контура проверен 1 декабря 2026 года. Последняя подтверждённая выкладка кода была 28 ноября.

| Компонент | Выпуск | Пакет или исходники |
|---|---|---|
| Windows Хард | 3.4.12 | [Установщик (.exe)](https://github.com/josephsteuerjr/hard-desktop-releases/releases/download/v3.4.12/hard-3.4.12-setup.exe) |
| Windows Софт | 3.4.12 | [Установщик (.exe)](https://github.com/josephsteuerjr/hard-desktop-releases/releases/download/v3.4.12/soft-3.4.12-setup.exe) |
| Windows Руководитель | 3.4.12 | [Установщик (.exe)](https://github.com/josephsteuerjr/hard-desktop-releases/releases/download/v3.4.12/manager-3.4.12-setup.exe) |
| Windows Аналитик | 3.4.13 | [Установщик из канала Аналитика (.exe)](https://hard.rimborso.ru/updates/cis-collection-analyst/analyst-3.4.13-setup.exe) |
| CRM API, мобильный сервер и обмен | `release-3.4.12-073b4c72` | [Ревизия исходников `073b4c7`](https://github.com/josephsteuerjr/hardbot/commit/073b4c7) |
| Первичный HTTP-сервер | `crm-3.4.13-2857a7d6` | Образ собран из действовавшего первичного образа и точечной правки выгрузки. [Изменение в `2857a7d`](https://github.com/josephsteuerjr/hardbot/commit/2857a7d) |

30 ноября по данным CRM выгрузили и сверили трёхчасовую сводку Узбекистана и Таджикистана. В книге четыре листа с разделением звонков и SMS по странам. Изменения часового пояса и выбора исторических отсечек остались в локальном рабочем дереве. Для повторной выкладки первичного HTTP-сервера нужен пакет, привязанный к хешам его действующих файлов. [Инструкция выкладки](../deploy/crm/README.md)

## Как начать работу

Для новой копии выполните команды PowerShell.

```powershell
git clone --branch crm-pilot --single-branch https://github.com/josephsteuerjr/hardbot.git
cd hardbot
```

В существующей копии выполните `git fetch origin`. Если у клона ограничен список веток, сначала выполните `git remote set-branches --add origin crm-pilot`. Для первого перехода выполните `git switch --track origin/crm-pilot`. Для обычного обновления используйте `git switch crm-pilot`, затем `git pull --ff-only`.

Для быстрой проверки в чистой копии установите Python и Node.js и выполните команды из корня проекта.

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests/test_crm_manager_reports.py
Push-Location hard-desk
npm ci
npm run check
Pop-Location
```

После проверок отправьте нужные коммиты командой `git push origin crm-pilot`. Для записи в публичный репозиторий нужны выданные права. Доступы к серверу и рабочим данным выдаются отдельно. Храните их вместе с рабочими книгами и квитанциями в приватном `_local/`.

## Где менять код

| Задача | Точки входа |
|---|---|
| Карточка, портфель и очередь Windows | [Интерфейс CRM](../hard-desk/ui/crm-app.ts), [очередь Electron](../hard-desk/src/main/crm-queue.ts), [сервер карточек](../server/crm/store.py) |
| Трёхчасовая сводка и история отсечек | [Экран руководителя](../hard-desk/ui/crm-manager-reports.ts), [выбор и сохранение отсечек](../server/crm/manager_reports.py), [планировщик отчётов](../server/crm/report_presets.py) |
| Импорт и выгрузка Аналитика | [Экран реестра](../hard-desk/ui/analyst/registry.ts), [Python-служба Windows](../pult/desk_backend.py), [серверный HTTP](../server/web.py) |
| Вход, полномочия и мобильный API | [Права CRM](../server/crm/access.py), [общий HTTP-сервер](../server/crm/shared_server.py), [мобильный сервер](../server/crm/mobile_server.py) |

Порядок работ и критерии проверки описаны в двух документах. [План исправлений](CRM_FIX_PLAN_2026-11-28.md) · [Приёмка Пультов 2](CRM_V2_ACCEPTANCE.md)

Прежние пульты и материалы выпусков собраны в двух указателях. [Карта legacy](../legacy/README.md) · [Архив документации](history/README.md)
