# Рабочая ветка SQLite · 04.12.2026

Эта ветка фиксирует сервер, мобильную оболочку и Windows-клиенты после возврата на SQLite. Ветка разработки CRM с PostgreSQL называется `crm-pilot`.

| Компонент | Исходники |
| --- | --- |
| Сервер SQLite, правила входа, роли, обработка звонков и выездов | [server](../server), ревизия `df26125` на основе `85145a3` |
| Веб-вход и мобильная PWA | [server/miniapp](../server/miniapp), оболочка 117, сборка `4471d04d7bd0df1d` |
| Windows «Руководитель» и «Аналитик» 3.4.14 | [hard-desk](../hard-desk), ревизия `df26125` |
| Windows «Хард» и «Софт» 3.4.16 | [hard-desk](../hard-desk) и [двойной установщик](../hard-desk/transition-setup) в текущей ревизии |
| Опубликованные пакеты Windows | [Релизы на GitHub](https://github.com/josephsteuerjr/hard-desktop-releases/releases) |

## Сборка

Сервер собирается из [Dockerfile](../server/Dockerfile). Рабочий шлюз отдаёт PWA на `/` и `/mobile/`. Для корневой области нужен `/sw.js`, для `/mobile/` нужен `/mobile/sw-4471d04d7bd0df1d.js`. Скрипт идентификации устройства доступен с корня сайта. Настройки доверенных прокси, внутренних сетей и срока временного повторного входа задаются на сервере через `HARD_LOGIN_PROXY_PEERS`, `HARD_LOGIN_INTERNAL_NETWORKS` и `HARD_LOGIN_REPLACEMENT_UNTIL`.

Для Windows зависимости фиксируются в `hard-desk/package-lock.json`. Для Харда и Софта `node tools/build-transition-payloads.mjs` собирает оба NSIS-пакета из `hard-desk`. Переменная `HARD_ELECTRON_DIST` указывает на локальную распаковку версии Electron из `package.json`. Затем `build-wrapper.ps1` собирает двойной установщик с выбором ролей и сохранением старых очередей. Скрипт выпуска ожидает рабочую копию в `C:/htarget/crm-field-kept-queues-20261204/source` и NSIS из кэша electron-builder.

Для «Руководителя» и «Аналитика» используется ревизия 3.4.14 из таблицы. Для «Аналитика» при выпуске использовали SQLite-совместимый backend из подписанного пакета 3.2.28. `node tools/cutover-analyst-local.mjs analyst` ожидает его в `hard-desk/backend-dist/hard-backend` и настраивает канал `/updates/cis-collection-analyst/`. Готовые бинарники хранятся в релизах.

## Проверки

`python -m pytest -q tests/test_calls.py tests/test_pwa_shell_lock.py tests/test_sw_navigation_fallback.py` проверяет запись звонков, номера версий PWA и открытие оболочки с кэшем по обоим адресам. Публикация ветки не выполняет развёртывание или выпуск установщиков.
