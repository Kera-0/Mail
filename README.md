# Letterbox — интерфейс NotLetters

## Запуск

```bash
cd ~/project/Mail
cp .env.example .env
# откройте .env и вставьте NOTLETTERS_TOKEN
make run
```

Открыть: http://127.0.0.1:8000  
Swagger: http://127.0.0.1:8000/docs

`make run` сам создаёт `.venv` в папке Mail и устанавливает зависимости при первом запуске или изменении `requirements.txt`. Активация окружения не нужна: запуск использует Python из Mail, даже если активно окружение другого проекта. Требуется установленный Python 3.10+ и make; для первой установки нужен интернет.

В PowerShell вместо `cp .env.example .env` можно использовать `Copy-Item .env.example .env`. Существующий `.env` копировать заново не нужно.

`make dev` запускает сервер с автоперезагрузкой. Остановка: `Ctrl+C`.

Токен хранится только в `.env` и не отправляется в браузер.

## Сохранённые почты

SQLite создаётся автоматически в `data/mailboxes.sqlite3`. На главной странице выберите адрес слева: пароль подставляется сервером, показываются отправитель, получатель, дата, тема и текст письма.

Импортируйте список `email:password` через интерфейс или `POST /api/mailboxes/import` в Swagger:

```json
{"accounts": "one@example.com:password1\ntwo@example.com:password2"}
```

Для локального файла также доступна команда `.venv/Scripts/python.exe storage.py data/accounts.txt` (Windows). Повторный импорт обновляет пароли и сохраняет ID почт.

В Swagger:

1. Выполните `GET /api/mailboxes` и выберите ID нужного адреса.
2. Откройте `POST /api/mailboxes/{mailbox_id}/letters`, укажите ID и нажмите Execute. Тело можно оставить `{}`: вернутся все письма без фильтра.
3. Для поиска передайте `{"filters": {"search": "нужный текст"}}`.

Для чтения писем нужен API-токен из настроек https://notletters.com/user/settings — пароль ящика его не заменяет. Задайте `NOTLETTERS_TOKEN` в `.env` и перезапустите сервер либо нажмите **Authorize** в Swagger и вставьте токен без префикса Bearer. В интерфейсе есть временное поле «Токен NotLetters», его значение не сохраняется.

База содержит пароли в открытом виде и хранится только локально. Папка `data/` и `.env` исключены из Git; они не появятся на другом компьютере после `git pull`. Сервер предназначен для локального запуска на `127.0.0.1`.

Проверка API без обращений к NotLetters: `.venv/Scripts/python.exe -m unittest -v test_mailboxes`.
