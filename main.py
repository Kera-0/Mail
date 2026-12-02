import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Depends, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, SecretStr

import storage
from steam_mail import latest_steam_letter, extract_steam_details, timestamp
from ea_mail import latest_ea_letter, extract_ea_code
import registration_store
import ea_registration
import browser_sessions

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
BASE_URL = os.getenv("NOTLETTERS_BASE_URL", "https://api.notletters.com").rstrip("/")
bearer = HTTPBearer(auto_error=False, description="Токен из настроек NotLetters. Можно вместо этого задать NOTLETTERS_TOKEN в .env.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.ensure_account_credentials()
    storage.ensure_account_credentials("ea")
    yield


app = FastAPI(
    title="NotLetters Mailbox API",
    description="Безопасная прокси-обёртка для получения и управления почтами NotLetters.",
    version="1.0.0",
    lifespan=lifespan,
)


class Filters(BaseModel):
    search: str | None = None
    star: bool | None = None


class StoredLettersRequest(BaseModel):
    filters: Filters | None = None


class ImportRequest(BaseModel):
    accounts: SecretStr = Field(description="По одной записи email:password на строку (разделитель строк в JSON: \\n)")


class Mailbox(BaseModel):
    id: int
    email: str


class AccountCredentials(BaseModel):
    mailbox_id: int
    email: str
    username: str = Field(description="Сохранённый случайный логин аккаунта")
    password: str = Field(description="Сохранённый пароль аккаунта, не пароль почты")


class EAAccountCredentials(AccountCredentials):
    username: str = Field(min_length=4, max_length=16, pattern=r"^[a-zA-Z0-9]+$",
                          description="Идентификатор EA: 14 латинских букв и цифр")
    password: str = Field(min_length=8, max_length=64,
                          description="Сохранённый пароль EA: 24 символа, строчные и заглавные латинские буквы и цифры")
    birth_date: str = Field(description="Сохранённая случайная дата 2000 года")
    country: str = Field(description="Страна анкеты: перед регистрацией обновляется по геолокации выходного IP")


class EARegistrationRequest(BaseModel):
    timeout_seconds: int = Field(default=900, ge=60, le=1800)


class BrowserSessionMetadata(BaseModel):
    mailbox_id: int
    saved: bool
    cookies_count: int
    origins_count: int
    updated_at: int | None = None


class EARegistrationJob(BaseModel):
    job_id: str
    mailbox_id: int
    state: Literal["starting", "running", "waiting_for_user", "waiting_for_email",
                   "completed", "failed", "cancelled"]
    detail: str
    created_at: int
    updated_at: int
    terms_accepted_at: int | None = None
    last_letter_id: str | None = None
    expected_proxy_country: str | None = None
    observed_exit_ip: str | None = None
    observed_exit_country: str | None = None
    network_checked_at: int | None = None


class SteamCodeResponse(BaseModel):
    mailbox: Mailbox
    letter_id: str | None = None
    sender: str
    subject: str
    date: int
    type: Literal["code", "verification_link", "not_found"]
    code: str | None = None
    verification_url: str | None = None


class EACodeResponse(BaseModel):
    mailbox: Mailbox
    letter_id: str | None = None
    sender: str
    subject: str
    date: int
    type: Literal["code", "not_found"]
    code: str | None = Field(default=None, pattern=r"^[0-9]{6}$",
                            description="Шесть цифр строкой: ведущие нули сохраняются")


class LettersRequest(BaseModel):
    email: str = Field(..., examples=["test@notletters.com"])
    password: str = Field(..., min_length=1, examples=["12345678"])
    filters: Filters | None = None


class ChangePasswordRequest(BaseModel):
    email: str
    new_password: str = Field(..., min_length=1)
    old_password: str = Field(..., min_length=1)


class BuyEmailsRequest(BaseModel):
    count: int = Field(..., ge=1, examples=[1])
    type_email: int = Field(..., ge=0, le=3, examples=[0])


def token(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    value = credentials.credentials if credentials else os.getenv("NOTLETTERS_TOKEN", "")
    if not value or value == "вставьте_сюда_ваш_токен":
        raise HTTPException(401, "Нужен API-токен NotLetters: нажмите Authorize в Swagger или задайте NOTLETTERS_TOKEN в .env и перезапустите сервер.", headers={"WWW-Authenticate": "Bearer"})
    return value


async def upstream(method: str, path: str, payload: dict | None = None, *, api_token: str) -> Any:
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
            response = await client.request(method, path, headers={"Authorization": f"Bearer {api_token}"}, json=payload)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"NotLetters недоступен: {exc}") from exc
    if response.status_code >= 400:
        raise HTTPException(response.status_code, f"NotLetters вернул HTTP {response.status_code}. Проверьте токен и данные почты.")
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(502, "NotLetters вернул некорректный JSON") from exc


@app.get("/api/mailboxes", response_model=list[Mailbox], summary="Список сохранённых почт без паролей", tags=["Сохранённые почты"])
def mailboxes():
    return storage.list_accounts()


@app.get(
    "/api/mailboxes/{mailbox_id}/account",
    response_model=AccountCredentials,
    summary="Steam: получить сохранённые логин и пароль по ID почты",
    description="Логин и пароль генерируются один раз и сохраняются в локальной SQLite. Повторный запрос, импорт или перезапуск не меняют данные. Аккаунт на внешнем сервисе этот метод не регистрирует.",
    tags=["Steam"],
    responses={404: {"description": "Почта не найдена"}},
)
def account_credentials(mailbox_id: int, response: Response):
    response.headers["Cache-Control"] = "no-store"
    result = storage.get_account_credentials(mailbox_id)
    if result is None:
        raise HTTPException(404, "Почта не найдена")
    return result


@app.get(
    "/api/mailboxes/{mailbox_id}/ea-account",
    response_model=EAAccountCredentials,
    summary="EA: получить сохранённые идентификатор и пароль по ID почты",
    description="Отдельные данные EA: идентификатор 14 символов (4–16), пароль 24 символа (8–64), включает строчную букву, заглавную букву и цифру. Генерируются один раз и сохраняются в SQLite. Повторные запросы и перезапуски не меняют данные. Доступность идентификатора на EA не проверяется.",
    tags=["EA"],
    responses={404: {"description": "Почта не найдена"}},
)
def ea_account_credentials(mailbox_id: int, response: Response):
    response.headers["Cache-Control"] = "no-store"
    result = storage.get_account_credentials(mailbox_id, "ea")
    if result is None:
        raise HTTPException(404, "Почта не найдена")
    result.update(registration_store.profile(mailbox_id))
    return result


@app.post(
    "/api/mailboxes/{mailbox_id}/ea-register", status_code=202,
    response_model=EARegistrationJob, tags=["Регистрация EA"],
    summary="Запустить регистрацию EA по ID почты в локальном браузере",
    description="Открывает видимый браузер, проверяет страну выходного IP и использует её в анкете EA. При несовпадении со страной настройки прокси задача останавливается до отправки формы. Заполняет сохранённые данные EA, дату 2000 года, условия и свежий код. CAPTCHA проходит пользователь. 202 означает запуск задачи, а не успешное создание аккаунта.",
    responses={401: {"description": "Нет API-токена"}, 404: {"description": "Почта не найдена"},
               409: {"description": "Уже запущена задача или регистрация завершена"},
               503: {"description": "Не удалось запустить браузерный помощник"}},
)
def start_ea_registration(mailbox_id: int, response: Response,
                          request: EARegistrationRequest | None = None,
                          api_token: str = Depends(token)):
    response.headers["Cache-Control"] = "no-store"
    if storage.get_account_credentials(mailbox_id, "ea") is None:
        raise HTTPException(404, "Почта не найдена")
    registration_store.profile(mailbox_id)
    try:
        job = registration_store.create_job(mailbox_id)
    except registration_store.RegistrationConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    try:
        ea_registration.launch_worker(job["job_id"], api_token,
                                      request.timeout_seconds if request else 900)
    except (ImportError, OSError):
        registration_store.update_job(job["job_id"], "failed", "Не удалось запустить помощник. Выполните make install.")
        raise HTTPException(503, "Не удалось запустить помощник. Выполните make install.")
    return registration_store.get_job(job["job_id"])


@app.get("/api/mailboxes/{mailbox_id}/ea-session", response_model=BrowserSessionMetadata,
         tags=["EA"], summary="Статус собственной сохранённой сессии браузера",
         description="Показывает наличие сохранённой сессии для ID почты. Значения cookies и токены не возвращаются.",
         responses={404: {"description": "Почта не найдена"}, 409: {"description": "Файл сессии повреждён"}})
def ea_browser_session(mailbox_id: int, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if storage.get_account(mailbox_id) is None:
        raise HTTPException(404, "Почта не найдена")
    try:
        return browser_sessions.metadata(mailbox_id)
    except browser_sessions.SessionStateError:
        raise HTTPException(409, "Файл сессии повреждён или недоступен. Его содержимое не изменено.") from None


@app.get("/api/ea-registrations/{job_id}", response_model=EARegistrationJob,
         tags=["Регистрация EA"], summary="Получить статус регистрации",
         responses={404: {"description": "Задача не найдена"}})
def get_ea_registration(job_id: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    job = registration_store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Задача не найдена")
    return job


@app.get("/api/mailboxes/{mailbox_id}/ea-registration", response_model=EARegistrationJob | None,
         tags=["Регистрация EA"], summary="Последний статус регистрации по ID почты",
         description="Возвращает последнюю задачу для почты. Если регистрация ещё не запускалась — null.",
         responses={404: {"description": "Почта не найдена"}})
def latest_ea_registration(mailbox_id: int, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if storage.get_account(mailbox_id) is None:
        raise HTTPException(404, "Почта не найдена")
    return registration_store.latest_job(mailbox_id)


@app.delete("/api/ea-registrations/{job_id}", response_model=EARegistrationJob,
            tags=["Регистрация EA"], summary="Остановить регистрацию и закрыть её браузер",
            responses={404: {"description": "Задача не найдена"}})
def cancel_ea_registration(job_id: str):
    job = registration_store.cancel_job(job_id)
    if job is None:
        raise HTTPException(404, "Задача не найдена")
    return job


@app.post("/api/mailboxes/import", summary="Импортировать список email:password", tags=["Сохранённые почты"])
def import_mailboxes(request: ImportRequest):
    try:
        return storage.import_accounts(request.accounts.get_secret_value())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/mailboxes/{mailbox_id}/letters", summary="Получить письма сохранённой почты по ID", tags=["Сохранённые почты"], responses={401: {"description": "Не задан токен NotLetters"}, 404: {"description": "Почта не найдена"}})
async def mailbox_letters(mailbox_id: int, request: StoredLettersRequest | None = None, api_token: str = Depends(token)):
    account = storage.get_account(mailbox_id)
    if account is None:
        raise HTTPException(404, "Почта не найдена")
    payload = {"email": account["email"], "password": account["password"]}
    if request and request.filters:
        payload["filters"] = request.filters.model_dump(exclude_none=True)
    result = await upstream("POST", "/v1/letters", payload, api_token=api_token)
    result["mailbox"] = {"id": account["id"], "email": account["email"]}
    return result


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get(
    "/api/mailboxes/{mailbox_id}/steam-code",
    response_model=SteamCodeResponse,
    summary="Получить код или ссылку из последнего письма Steam",
    description="Выбирает письмо с максимальным date от домена steampowered.com или steamcommunity.com. Если в последнем письме кода нет, возвращает code=null, не ищет старые коды и не переходит по ссылкам.",
    tags=["Steam"],
    responses={401: {"description": "Не задан токен NotLetters"},
               404: {"description": "Почта или письмо Steam не найдены"}},
)
async def steam_code(mailbox_id: int, response: Response, api_token: str = Depends(token)):
    response.headers["Cache-Control"] = "no-store"
    account = storage.get_account(mailbox_id)
    if account is None:
        raise HTTPException(404, "Почта не найдена")
    result = await upstream("POST", "/v1/letters",
                            {"email": account["email"], "password": account["password"]},
                            api_token=api_token)
    letter = latest_steam_letter(result.get("data", {}).get("letters", []))
    if letter is None:
        raise HTTPException(404, "В этой почте нет писем от Steam")
    return {
        "mailbox": {"id": account["id"], "email": account["email"]},
        "letter_id": letter.get("id"),
        "sender": letter.get("sender") or "",
        "subject": letter.get("subject") or "",
        "date": timestamp(letter),
        **extract_steam_details(letter),
    }


@app.get("/api/me", summary="Получить баланс")
async def me(api_token: str = Depends(token)) -> Any:
    return await upstream("GET", "/v1/me", api_token=api_token)


@app.get(
    "/api/mailboxes/{mailbox_id}/ea-code",
    response_model=EACodeResponse,
    summary="Получить код из последнего письма EA",
    description="Выбирает самое новое по date письмо от ea.com или его поддоменов. Извлекает шестизначный код из текста или HTML, сохраняя ведущие нули. Если последнее письмо без кода — code=null, без подстановки старых кодов.",
    tags=["EA"],
    responses={401: {"description": "Не задан токен NotLetters"},
               404: {"description": "Почта или письмо EA не найдены"}},
)
async def ea_code(mailbox_id: int, response: Response, api_token: str = Depends(token)):
    response.headers["Cache-Control"] = "no-store"
    account = storage.get_account(mailbox_id)
    if account is None:
        raise HTTPException(404, "Почта не найдена")
    result = await upstream("POST", "/v1/letters",
                            {"email": account["email"], "password": account["password"]},
                            api_token=api_token)
    letter = latest_ea_letter(result.get("data", {}).get("letters", []))
    if letter is None:
        raise HTTPException(404, "В этой почте нет писем от EA")
    code = extract_ea_code(letter)
    return {
        "mailbox": {"id": account["id"], "email": account["email"]},
        "letter_id": letter.get("id"),
        "sender": letter.get("sender") or "",
        "subject": letter.get("subject") or "",
        "date": timestamp(letter),
        "type": "code" if code else "not_found",
        "code": code,
    }


@app.post("/api/letters", summary="Получить письма")
async def letters(request: LettersRequest, api_token: str = Depends(token)) -> Any:
    return await upstream("POST", "/v1/letters", request.model_dump(exclude_none=True), api_token=api_token)


@app.post("/api/change-password", summary="Изменить пароль почты")
async def change_password(request: ChangePasswordRequest, api_token: str = Depends(token)) -> Any:
    return await upstream("POST", "/v1/change-password", request.model_dump(), api_token=api_token)


@app.post("/api/buy-emails", summary="Купить почты")
async def buy_emails(request: BuyEmailsRequest, api_token: str = Depends(token)) -> Any:
    return await upstream("POST", "/v1/buy-emails", request.model_dump(), api_token=api_token)

