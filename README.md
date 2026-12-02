# Letterbox — интерфейс NotLetters

## Запуск

```powershell
cd Mail
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# откройте .env и вставьте NOTLETTERS_TOKEN
uvicorn main:app --reload
```

Открыть: http://127.0.0.1:8000  
Swagger: http://127.0.0.1:8000/docs

После настройки достаточно выполнить:

```powershell
make run
```

Токен хранится только в `.env` и не отправляется в браузер.
