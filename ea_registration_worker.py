"""Visible EA form automation. CAPTCHA is left to the user in the browser."""

from datetime import date
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

from dotenv import load_dotenv
import httpx
from playwright.sync_api import sync_playwright, Error as BrowserError

import registration_store as jobs
import storage
from ea_mail import latest_ea_letter, extract_ea_code
from steam_mail import timestamp

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
ENTRY_URL = "https://myaccount.ea.com/cp-ui/aboutme/index"


def visible(page, selector):
    for locator in page.locator(selector).all():
        if locator.is_visible():
            return locator
    return None


def fill(page, selector, value):
    element = visible(page, selector)
    if element is None:
        return False
    if element.input_value() != value:
        element.fill(value)
    return True


def click(page, selector):
    element = visible(page, selector)
    if element is None or not element.is_enabled() or element.get_attribute("aria-disabled") == "true":
        return False
    element.click(timeout=10000)
    return True


def captcha_visible(page):
    return visible(page, 'iframe[src*="arkoselabs"],iframe[src*="recaptcha"],iframe[src*="hcaptcha"],iframe[src*="funcaptcha"],iframe[title*="challenge" i]') is not None


def fresh_ea_code(letters, baseline_ids, started_at):
    latest = latest_ea_letter(letters)
    if not latest or timestamp(latest) < started_at - 5:
        return None
    letter_id = latest.get("id")
    # Missing IDs are not safe to auto-submit: never guess using an old message.
    if not letter_id or letter_id in baseline_ids:
        return None
    code = extract_ea_code(latest)
    return (letter_id, code) if code else None


def fetch_letters(client, mailbox):
    response = client.post("/v1/letters", json={"email": mailbox["email"], "password": mailbox["password"]})
    response.raise_for_status()
    return response.json().get("data", {}).get("letters", [])


def accept_terms(page):
    accepted = False
    # Only known legal-consent controls, never every checkbox on the page.
    for selector in ("#readAccept", "#userAgreement", 'input[name="termsAccepted"]'):
        locator = page.locator(selector)
        if locator.count():
            element = locator.first
            if not element.is_checked():
                if element.is_visible():
                    element.check()
                elif element.get_attribute("id"):
                    label = visible(page, 'label[for="' + element.get_attribute("id") + '"]')
                    if label:
                        label.click()
                accepted = accepted or element.is_checked()
    marketing = visible(page, "#contactMe")
    if marketing is not None and marketing.is_checked():
        marketing.uncheck()
    return accepted


def code_fields(page):
    single = visible(page, '#emailVerifyCode,#emailVerificationCode,#verificationCode,#code,input[name="code"],input[name="emailVerifyCode"],input[autocomplete="one-time-code"],input[maxlength="6"]')
    if single is not None:
        return [single]
    fields = [x for x in page.locator('input[maxlength="1"]').all() if x.is_visible()]
    return fields if len(fields) == 6 else []


def run(job_id: str, timeout_seconds: int):
    job = jobs.get_job(job_id)
    if not job or job["state"] in jobs.TERMINAL:
        return
    mailbox = storage.get_account(job["mailbox_id"])
    account = storage.get_account_credentials(job["mailbox_id"], "ea")
    profile = jobs.profile(job["mailbox_id"])
    birthday = date.fromisoformat(profile["birth_date"])
    api_token = os.environ.get("NOTLETTERS_TOKEN", "")
    with httpx.Client(base_url=os.environ.get("NOTLETTERS_BASE_URL", "https://api.notletters.com"),
                      headers={"Authorization": f"Bearer {api_token}"}, timeout=30) as client:
        baseline_ids = {x.get("id") for x in fetch_letters(client, mailbox)}
        started = int(time.time())
        used_letter_ids = set(baseline_ids)
        next_mail_check = 0
        with sync_playwright() as p:
            channel = os.environ.get("EA_BROWSER_CHANNEL", "msedge" if os.name == "nt" else "")
            browser = p.chromium.launch(headless=False, channel=channel or None)
            try:
                context = browser.new_context(locale="en-US")
                page = context.new_page()
                page.set_default_timeout(3000)
                page.goto(ENTRY_URL, wait_until="domcontentloaded", timeout=45000)
                deadline = time.monotonic() + timeout_seconds
                last_action = None
                manual_code_confirmation = False
                while time.monotonic() < deadline:
                    job = jobs.get_job(job_id)
                    if not job or job["state"] in jobs.TERMINAL:
                        return
                    if page.is_closed():
                        jobs.update_job(job_id, "failed", "Окно регистрации закрыто до подтверждения успеха.")
                        return
                    host = urlsplit(page.url).hostname or ""
                    if host not in {"signin.ea.com", "myaccount.ea.com", "accounts.ea.com"}:
                        jobs.update_job(job_id, "waiting_for_user", "EA открыла другую страницу. Продолжите в браузере.")
                        page.wait_for_timeout(1500)
                        continue
                    text = page.locator("body").inner_text()
                    if (host == "myaccount.ea.com" and mailbox["email"].lower() in text.lower()
                            and re.search(r"account information|about me", text, re.I)):
                        jobs.update_job(job_id, "completed", "EA открыла страницу аккаунта с адресом этой почты.")
                        return
                    if re.search(r"your (?:ea )?account (?:is ready|has been created)|account successfully created", text, re.I):
                        jobs.update_job(job_id, "completed", "EA подтвердила создание аккаунта.")
                        return
                    create = page.get_by_text(re.compile("^create account$", re.I))
                    if last_action is None and create.count() and create.first.is_visible():
                        create.first.click(timeout=10000)
                        last_action = "open"
                        jobs.update_job(job_id, "running", "Открыта форма регистрации EA.")
                        page.wait_for_timeout(1000)
                        continue
                    if captcha_visible(page):
                        jobs.update_job(job_id, "waiting_for_user", "Пройдите CAPTCHA в открытом браузере. После проверки регистрация продолжится.")
                        page.wait_for_timeout(1500)
                        continue
                    error = visible(page, '.otkinput-errormsg:visible,[role="alert"]:visible,.error-msg:visible')
                    if error and error.inner_text().strip():
                        jobs.update_job(job_id, "waiting_for_user", "EA показала ошибку формы. Проверьте её в браузере; данные автоматически не заменяются.")
                        page.wait_for_timeout(1500)
                        continue
                    if accept_terms(page):
                        jobs.update_job(job_id, "running", "Подтверждены условия EA.", terms_accepted_at=int(time.time()))
                    fields = code_fields(page)
                    if fields:
                        if manual_code_confirmation:
                            jobs.update_job(job_id, "waiting_for_user", "Свежий код подставлен. Нажмите кнопку подтверждения в браузере.")
                            page.wait_for_timeout(1500)
                            continue
                        jobs.update_job(job_id, "waiting_for_email", "Ожидается новое письмо EA с кодом. Старые коды не используются.")
                        if time.monotonic() >= next_mail_check:
                            next_mail_check = time.monotonic() + 5
                            try:
                                code = fresh_ea_code(fetch_letters(client, mailbox), used_letter_ids, started)
                            except httpx.HTTPError:
                                code = None
                            if code:
                                letter_id, value = code
                                if len(fields) == 1:
                                    fields[0].fill(value)
                                else:
                                    for field, digit in zip(fields, value):
                                        field.fill(digit)
                                used_letter_ids.add(letter_id)
                                jobs.update_job(job_id, "running", "Подставлен свежий код из письма EA.", last_letter_id=letter_id)
                                manual_code_confirmation = not click(page, "#emailVerifyBtn,#emailVerificationNextBtn,#verifyEmailBtn,#verifyCodeBtn,button[type=submit]")
                        page.wait_for_timeout(1000)
                        continue
                    manual_code_confirmation = False
                    if visible(page, "select[name=dobYear]"):
                        page.locator("select[name=country]").select_option(profile["country"])
                        page.locator("select[name=dobYear]").select_option(str(birthday.year))
                        page.locator("select[name=dobMonth]").select_option(str(birthday.month))
                        page.locator("select[name=dobDay]").select_option(str(birthday.day))
                        action = "country"
                        button = "#countryDobNextBtn"
                    elif visible(page, "#originId,#publicId,input[name=publicId],input[name=originId]"):
                        action = "credentials"
                        if action != last_action:
                            fill(page, "#originId,#publicId,input[name=publicId],input[name=originId]", account["username"])
                            fill(page, "#password,input[name=password]", account["password"])
                        button = "#submitBtn,#createAccountBtn,#originIdNextBtn,#registerBtn,button[type=submit]"
                    elif visible(page, "#email") and not visible(page, 'input[type=password]'):
                        fill(page, "#email", mailbox["email"])
                        action = "email"
                        button = "#basicInfoNextBtn"
                    else:
                        create = page.get_by_text(re.compile("^create account$", re.I))
                        if create.count() and create.first.is_visible() and last_action != "open":
                            create.first.click()
                            last_action = "open"
                            jobs.update_job(job_id, "running", "Открыта форма регистрации EA.")
                        else:
                            jobs.update_job(job_id, "waiting_for_user", "Продолжите в браузере: текущий шаг EA не распознан. После перехода помощник продолжит автоматически.")
                        page.wait_for_timeout(1500)
                        continue
                    if action != last_action:
                        jobs.update_job(job_id, "running", f"Заполняется шаг: {action}.")
                        if click(page, button):
                            last_action = action
                    else:
                        jobs.update_job(job_id, "waiting_for_user", "Шаг не изменился после отправки. Проверьте сообщение EA в браузере и продолжите вручную.")
                    page.wait_for_timeout(1500)
                jobs.update_job(job_id, "failed", "Время ожидания регистрации истекло. Успех не подтверждён.")
            finally:
                browser.close()


if __name__ == "__main__":
    job_id = sys.argv[1]
    try:
        run(job_id, int(sys.argv[2]))
    except BrowserError:
        jobs.update_job(job_id, "failed", "Браузер недоступен или закрыт. Нужен Microsoft Edge; для Chromium выполните python -m playwright install chromium и задайте EA_BROWSER_CHANNEL пустым.")
    except httpx.HTTPError:
        jobs.update_job(job_id, "failed", "Не удалось получить письма NotLetters. Проверьте токен и доступность API.")
    except Exception:
        # Avoid recording Playwright call logs, which can include passwords.
        jobs.update_job(job_id, "failed", "Ошибка помощника регистрации. Аккаунт не помечен созданным.")
