# CRM СНГ для продолжения разработки

Актуальный проект находится в ветке `crm-pilot` репозитория
`josephsteuerjr/hardbot`. Она содержит Windows-программы, PWA, сервер,
офисный обмен, инструменты развёртывания, тесты и документацию.

## Как получить и обновлять исходники

Для новой копии клонируйте рабочую ветку.

```powershell
git clone --branch crm-pilot --single-branch https://github.com/josephsteuerjr/hardbot.git
cd hardbot
```

Если репозиторий уже клонирован и локальной ветки `crm-pilot` ещё нет, настройте её один раз.

```powershell
git remote set-branches --add origin crm-pilot
git fetch origin
git switch --track origin/crm-pilot
```

Для обновления перейдите в рабочую ветку.

```powershell
git switch crm-pilot
git pull --ff-only
```

Готовые коммиты CRM отправляйте из `crm-pilot` командой
`git push origin crm-pilot`. Репозиторий публичный. Для отправки коммитов
нужны права записи. Если Git сообщает о
расхождении истории, начните с `git fetch origin` и
`git log --left-right --oneline crm-pilot...origin/crm-pilot`.

## Последние изменения в ветке

| Изменение | Где смотреть | Коммит |
|---|---|---|
| Предпросмотр реестра Аналитика учитывает выбранное полномочие | [Окно реестра](../hard-desk/ui/analyst/registry.ts), [Windows-процесс](../hard-desk/src/main/crm-analyst-runtime.ts), [Python-служба](../pult/desk_backend.py) | [9b689e2](https://github.com/josephsteuerjr/hardbot/commit/9b689e2) |
| Windows-вход сохраняет поля при повторной попытке, результаты последовательных звонков и выездов обновляют карточку | [Вход Руководителя](../hard-desk/src/main/crm-manager-login.ts), [общий интерфейс CRM](../hard-desk/ui/crm-app.ts), [хранилище карточек](../server/crm/store.py) | [6130ba0](https://github.com/josephsteuerjr/hardbot/commit/6130ba0) |
| Выгрузка Аналитика выполняется в отдельном потоке, окно повторно запрашивает результат задачи после временного сбоя | [Первичный HTTP-сервер](../server/web.py), [логика задач Аналитика](../hard-desk/ui/analyst/lib.ts) | [2857a7d](https://github.com/josephsteuerjr/hardbot/commit/2857a7d) |
| Прежние пульты и замеры Excel перенесены в `legacy/`, датированные передачи сгруппированы в `docs/history/`, снимок прежнего `docs/archive/` доступен в истории Git | [Карта legacy](../legacy/README.md), [указатель архива](history/README.md) | [c28966d](https://github.com/josephsteuerjr/hardbot/commit/c28966d), [6400df3](https://github.com/josephsteuerjr/hardbot/commit/6400df3) |

После обновления выполните `git log -10 --oneline` для просмотра новых
коммитов и `git show <коммит>` для просмотра правок по файлам.

## Где продолжать разработку

[Карта каталогов](../README.md) показывает, где лежат исходники CRM и прежних
пультов. Версии и открытые задачи перечислены в [PROJECT_MEMORY.md](../PROJECT_MEMORY.md).
Зависимости описаны в `requirements-dev.txt`, `requirements-registry-cycle.txt`,
`server/requirements.txt` и `hard-desk/package-lock.json`.
Порядок развёртывания находится в [deploy/crm/README.md](../deploy/crm/README.md).
Готовые установщики опубликованы в
[hard-desktop-releases](https://github.com/josephsteuerjr/hard-desktop-releases/releases).

Для работы с действующей инфраструктурой используются отдельно
предоставленные доступы.
