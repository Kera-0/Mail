import os
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
BASE_URL = os.getenv("NOTLETTERS_BASE_URL", "https://api.notletters.com").rstrip("/")
TOKEN = os.getenv("NOTLETTERS_TOKEN", "")

app = FastAPI(
    title="NotLetters Mailbox API",
    description="Безопасная прокси-обёртка для получения и управления почтами NotLetters.",
    version="1.0.0",
)


class LettersRequest(BaseModel):
    email: str = Field(..., examples=["test@notletters.com"])
    password: str = Field(..., min_length=1, examples=["12345678"])
    filters: dict[str, Any] | None = Field(default=None, examples=[{"search": "Пример", "star": False}])


class ChangePasswordRequest(BaseModel):
    email: str
    new_password: str = Field(..., min_length=1)
    old_password: str = Field(..., min_length=1)


class BuyEmailsRequest(BaseModel):
    count: int = Field(..., ge=1, examples=[1])
    type_email: int = Field(..., ge=0, le=3, examples=[0])


def headers() -> dict[str, str]:
    if not TOKEN:
        raise HTTPException(500, "Не задан NOTLETTERS_TOKEN в файле .env")
    return {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}


async def upstream(method: str, path: str, payload: dict | None = None) -> Any:
    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
            response = await client.request(method, path, headers=headers(), json=payload)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"NotLetters недоступен: {exc}") from exc
    if response.status_code >= 400:
        detail = response.text[:1000]
        raise HTTPException(response.status_code, detail or "Ошибка NotLetters")
    return response.json()


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/me", summary="Получить баланс")
async def me() -> Any:
    return await upstream("GET", "/v1/me")


@app.post("/api/letters", summary="Получить письма")
async def letters(request: LettersRequest) -> Any:
    return await upstream("POST", "/v1/letters", request.model_dump(exclude_none=True))


@app.post("/api/change-password", summary="Изменить пароль почты")
async def change_password(request: ChangePasswordRequest) -> Any:
    return await upstream("POST", "/v1/change-password", request.model_dump())


@app.post("/api/buy-emails", summary="Купить почты")
async def buy_emails(request: BuyEmailsRequest) -> Any:
    return await upstream("POST", "/v1/buy-emails", request.model_dump())

