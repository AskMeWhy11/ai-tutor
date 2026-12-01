# Перенос промптов в PostgreSQL

До переключения приложение работает с `PROMPTS_BACKEND=file` и читает `var/prompts/templates.json`. PostgreSQL 16 уже объявлен в Compose. Alembic создаёт `prompt_documents` с отдельными записями для общих настроек и каждого кейса. Содержание хранится в JSONB, так что перенос сохраняет поля документа, текст и плейсхолдеры.

## Переход с существующего приложения

Команды выполняются из каталога проекта на сервере. Для Compose `DATABASE_URL` собирается из `POSTGRES_*`, если URL явно не указан. Если у рабочего приложения задан другой `PROMPTS_PATH`, подставьте соответствующий путь вместо указанного ниже.

1. Подготовьте новый образ и схему до остановки приложения.

   ```sh
   docker compose up -d --wait postgres
   docker compose build app
   docker compose run --rm --no-deps app python -m infrastructure.persistence.prompt_migration check --file /app/var/prompts/templates.json
   docker compose run --rm --no-deps app alembic upgrade head
   ```

2. Остановите приложение на время переноса. Сохраните исходные промпты и материалы кейсов. Материалы и реестр продуктов могут содержать правки, сделанные в админке в старом контейнере.

   ```sh
   umask 077
   backup_dir=$(mktemp -d "$PWD/var/prompt-migration.XXXXXXXX")
   docker compose stop app
   mkdir "$backup_dir/cases"
   docker cp -a ai-tutor-app:/app/src/infrastructure/content/cases/. "$backup_dir/cases/"
   cp -p var/prompts/templates.json "$backup_dir/templates.json"
   docker compose run --rm --no-deps app python -m infrastructure.persistence.prompt_migration import --file /app/var/prompts/templates.json
   docker compose run --rm --no-deps app python -m infrastructure.persistence.prompt_migration verify --file /app/var/prompts/templates.json
   ```

   Импорт сравнивает содержимое БД с JSON до коммита. Повтор с тем же документом проходит без изменений. Если содержимое базы отличается, импорт завершится ошибкой и сохранит данные базы.

3. Задайте `PROMPTS_BACKEND=postgres` в `.env`. В том же терминале подготовьте новый контейнер, верните материалы и запустите его.

   ```sh
   docker compose up --no-start --no-deps --no-build --force-recreate app
   docker cp -a "$backup_dir/cases/." ai-tutor-app:/app/src/infrastructure/content/cases/
   docker compose start app
   docker compose exec nginx nginx -s reload
   ```

4. Откройте админку, проверьте общие промпты, несколько настроенных кейсов и экспорт YAML. Если в админке уже внесены новые правки, для дальнейшей проверки используйте свежий экспорт из PostgreSQL.

## Возврат к файлу

Остановите `app` и снимите свежую копию материалов кейсов по шагу 2. Экспортируйте PostgreSQL в новый файл. Экспорт откажется переиспользовать существующий путь.

```sh
docker compose run --rm --no-deps app python -m infrastructure.persistence.prompt_migration export --file /app/var/prompts/templates.from-postgres.json
docker compose run --rm --no-deps app python -m infrastructure.persistence.prompt_migration verify --file /app/var/prompts/templates.from-postgres.json
```

Задайте в `.env` `PROMPTS_BACKEND=file` и `PROMPTS_PATH=var/prompts/templates.from-postgres.json`. Пересоздайте контейнер, восстановите свежую копию материалов и запустите приложение по шагу 3. Данные в PostgreSQL и исходный JSON пригодятся для сверки и восстановления.
