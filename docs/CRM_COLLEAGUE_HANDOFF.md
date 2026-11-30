# CRM СНГ для продолжения разработки

Актуальный проект находится в ветке `crm-pilot` репозитория
`josephsteuerjr/hardbot`. Она содержит Windows-программы, PWA, сервер,
офисный обмен, инструменты развёртывания, тесты и документацию.

```powershell
git clone --branch crm-pilot --single-branch https://github.com/josephsteuerjr/hardbot.git
cd hardbot
```

Начальная точка — [PROJECT_MEMORY.md](../PROJECT_MEMORY.md).
Исходники Windows находятся в `hard-desk/`, сервер и CRM в `server/`,
офисные компоненты в `pult/`, `pult_ruk/` и `registry_cycle/`.
Зависимости описаны в `requirements-dev.txt`, `requirements-registry-cycle.txt`,
`server/requirements.txt` и `hard-desk/package-lock.json`.
Порядок развёртывания находится в [deploy/crm/README.md](../deploy/crm/README.md).
Готовые установщики опубликованы в
[hard-desktop-releases](https://github.com/josephsteuerjr/hard-desktop-releases/releases).

Прежние версии доступны через `git log`. Для работы с действующей
инфраструктурой используются отдельно предоставленные доступы.
