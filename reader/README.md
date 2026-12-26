# Novel Translate Reader

Ридер использует PostgreSQL со схемой из `backend/database/schema.sql`. Для перенесённой базы задайте в окружении ридера или в `reader/.env` для Docker Compose:

```dotenv
DATABASE_URL=postgresql://postgres@192.168.1.201:5432/novel_current
```

Добавьте пароль в строку подключения с URL-кодированием спецсимволов. Для локального запуска можно использовать файл паролей PostgreSQL. После перехода войдите заново.

Локальный запуск из каталога `reader`:

```bash
pip install "psycopg[binary]>=3.2,<4"
python server.py --host 0.0.0.0 --port 8080
```

Для Docker используйте `docker compose up -d --build`. Ридер показывает опубликованные главы. Для внешних клиентов API можно создать токен командой `python server.py --create-api-token NAME`.

Ридер имеет прикладную авторизацию, но самостоятельно не обеспечивает HTTPS, защиту от перебора паролей или администрирование пользователей. Не публикуйте порт напрямую в интернете. Для удалённого доступа используйте Tailscale, WireGuard либо reverse proxy с TLS и ограничением частоты запросов.
