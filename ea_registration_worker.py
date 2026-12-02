"""Visible EA form automation. CAPTCHA is left to the user in the browser."""

from datetime import date
from contextlib import ExitStack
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
import browser_sessions
from ea_mail import latest_ea_letter, extract_ea_code
from steam_mail import timestamp
from registration_proxy import browser_transport_options, configured_proxy_country, detect_exit_location

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
ENTRY_URL = "https://myaccount.ea.com/cp-ui/aboutme/index"


def visible(page, selector):
    for locator in page.locator(selector).all():
        if locator.is_visible():
            return locator
    return None


def enter_value(element, value):
    element.fill("")
    element.press_sequentially(value)
    # OTP forms may navigate automatically when the final digit is entered.
    try:
        if element.is_visible():
            element.press("Tab")
    except BrowserError:
        if element.is_visible():
            raise


def fill(page, selector, value):
    element = visible(page, selector)
    if element is None:
        return False
    if element.input_value() != value:
        enter_value(element, value)
    return True


NEXT_BUTTON = re.compile(r"^\s*(?:next|continue|verify|confirm|submit|create account|create your account|register|sign up|далее|продолжить|подтвердить|создать аккаунт)\s*$", re.I)
SERVICE_LIMIT = re.compile(r"service limitations apply|too many (?:requests|attempts)|превышен[а-я]*\s+лимит", re.I)


def click(page, selector):
    candidates = page.locator(selector).all()
    # EA changes element IDs between steps. "Next" is also rendered as a link.
    candidates += page.get_by_role("button", name=NEXT_BUTTON).all()
    candidates += page.get_by_role("link", name=NEXT_BUTTON).all()
    candidates += page.locator("a,button,[role=button]").filter(has_text=NEXT_BUTTON).all()
    for element in candidates:
        if (not element.is_visible() or not element.is_enabled()
                or element.get_attribute("aria-disabled") == "true"
                or re.search(r"(?:^|\s)(?:disabled|is-disabled)(?:\s|$)", element.get_attribute("class") or "")):
            continue
        element.click(timeout=10000)
        return True
    return False


def diagnostics(page, job_id):
    # No field values, passwords, codes, cookies or URL query parameters are stored.
    try:
        inputs = page.locator("input").evaluate_all("""xs => xs.filter(x => x.getClientRects().length).map(x => ({
            id:x.id, name:x.name, type:x.type, maxLength:x.maxLength,
            filledLength:x.value.length, disabled:x.disabled, checked:x.checked, valid:x.validity.valid
        }))""")
        buttons = page.locator("button,a,[role=button],input[type=submit]").evaluate_all("""xs =>
            xs.filter(x => x.getClientRects().length).map(x => ({
                id:x.id, role:x.getAttribute('role'), text:(x.innerText || x.value || '').trim().slice(0,80),
                disabled:!!x.disabled || x.getAttribute('aria-disabled') === 'true'
            })).filter(x=>x.text).slice(0,30)""")
        parsed = urlsplit(page.url)
        messages = re.sub(r"https?://\S+|\S+@\S+|[0-9]{5,}", "[redacted]", page.locator("body").inner_text())
        jobs.save_diagnostics(job_id, {"host": parsed.hostname, "path": parsed.path,
                                      "inputs": inputs, "buttons": buttons, "messages": messages[:3000]})
    except BrowserError:
        pass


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


def set_checkbox(page, element, checked):
    if element.is_checked() == checked or not element.is_enabled():
        return False
    element_id = element.get_attribute("id")
    label = visible(page, f'label[for="{element_id}"]') if element_id else None
    if label is not None:
        # Left edge avoids the agreement hyperlinks within a long legal label.
        label.click(position={"x": 5, "y": 5})
    elif element.is_visible():
        element.set_checked(checked, force=True)
    return element.is_checked() == checked


def accept_terms(page):
    accepted = False
    # Only known legal-consent controls, never every checkbox on the page.
    for selector in ("#readAccept", "#userAgreement", 'input[name="termsAccepted"]'):
        locator = page.locator(selector)
        if locator.count():
            element = locator.first
            accepted = set_checkbox(page, element, True) or accepted
    marketing = visible(page, "#contactMe")
    if marketing is not None and marketing.is_checked():
        set_checkbox(page, marketing, False)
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
        with ExitStack() as resources, sync_playwright() as p:
            channel = os.environ.get("EA_BROWSER_CHANNEL", "msedge" if os.name == "nt" else "")
            options = resources.enter_context(browser_transport_options(channel))
            browser = p.chromium.launch(**options)
            context = None
            page = None
            try:
                context = browser_sessions.create_context(browser, job["mailbox_id"])
                jobs.update_job(job_id, "running", "Проверяется страна выходного IP перед заполнением анкеты.")
                try:
                    location = detect_exit_location(context)
                except (ValueError, BrowserError):
                    jobs.update_job(job_id, "failed", "Не удалось определить страну выходного IP. Анкета EA не отправлялась.")
                    return
                expected_country = configured_proxy_country()
                jobs.save_network(job_id, expected_country, location)
                if expected_country and location["country"] != expected_country:
                    jobs.update_job(job_id, "failed", f"Страна выхода {location['country']} не совпадает с настройкой прокси {expected_country}. Анкета EA не отправлялась.")
                    return
                profile = jobs.profile(job["mailbox_id"], country=location["country"])
                jobs.update_job(job_id, "running", f"Страна анкеты определена по выходному IP: {location['country']}.")
                page = context.new_page()
                page.set_default_timeout(3000)
                page.goto(ENTRY_URL, wait_until="domcontentloaded", timeout=45000)
                deadline = time.monotonic() + timeout_seconds
                last_action = None
                manual_code_confirmation = False
                next_diagnostics = 0
                while time.monotonic() < deadline:
                    job = jobs.get_job(job_id)
                    if not job or job["state"] in jobs.TERMINAL:
                        return
                    if page.is_closed():
                        jobs.update_job(job_id, "failed", "Окно регистрации закрыто до подтверждения успеха.")
                        return
                    if time.monotonic() >= next_diagnostics:
                        diagnostics(page, job_id)
                        browser_sessions.save_state(context, job["mailbox_id"])
                        next_diagnostics = time.monotonic() + 5
                    host = urlsplit(page.url).hostname or ""
                    if host not in {"signin.ea.com", "myaccount.ea.com", "accounts.ea.com"}:
                        jobs.update_job(job_id, "waiting_for_user", "EA открыла другую страницу. Продолжите в браузере.")
                        page.wait_for_timeout(1500)
                        continue
                    text = page.locator("body").inner_text()
                    if SERVICE_LIMIT.search(text):
                        diagnostics(page, job_id)
                        jobs.update_job(job_id, "failed", "EA отклонила регистрацию: Service limitations apply. Текущая задача остановлена; причина ограничения, в том числе связь с IP, сайтом не уточняется.")
                        return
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
                                    enter_value(fields[0], value)
                                else:
                                    for field, digit in zip(fields, value):
                                        enter_value(field, digit)
                                used_letter_ids.add(letter_id)
                                jobs.update_job(job_id, "running", "Подставлен свежий код из письма EA.", last_letter_id=letter_id)
                                page.wait_for_timeout(400)
                                diagnostics(page, job_id)
                                if code_fields(page):
                                    manual_code_confirmation = not click(page, "#btnSendCode,#emailVerifyBtn,#emailVerificationNextBtn,#verifyEmailBtn,#verifyCodeBtn,button[type=submit]")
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
                    if accept_terms(page):
                        jobs.update_job(job_id, "running", "Подтверждены условия EA.", terms_accepted_at=int(time.time()))
                    if action != last_action:
                        jobs.update_job(job_id, "running", f"Заполняется шаг: {action}.")
                        if click(page, button):
                            last_action = action
                        else:
                            jobs.update_job(job_id, "waiting_for_user", "Кнопка продолжения не найдена или неактивна. Проверьте незаполненные поля в браузере.")
                    else:
                        jobs.update_job(job_id, "waiting_for_user", "Шаг не изменился после отправки. Проверьте сообщение EA в браузере и продолжите вручную.")
                    page.wait_for_timeout(1500)
                jobs.update_job(job_id, "failed", "Время ожидания регистрации истекло. Успех не подтверждён.")
            except BrowserError as exc:
                if page is not None:
                    diagnostics(page, job_id)
                proxy_error = re.search(r"ERR_(?:PROXY_[A-Z_]+|TUNNEL_[A-Z_]+|INVALID_AUTH_CREDENTIALS)", str(exc))
                if proxy_error:
                    jobs.update_job(job_id, "failed", f"Не удалось подключиться через EA-прокси ({proxy_error.group(0)}). Проверьте активность доступа, логин и пароль у провайдера.")
                    return
                api_name = str(exc).split(":", 1)[0]
                if not re.fullmatch(r"[A-Za-z_.]+", api_name):
                    api_name = "browser"
                jobs.update_job(job_id, "failed", f"Ошибка действия браузера ({api_name}). Шаг сохранён для диагностики; создание аккаунта не подтверждено.")
            finally:
                try:
                    if context is not None:
                        browser_sessions.save_state(context, job["mailbox_id"])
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
    except ValueError:
        jobs.update_job(job_id, "failed", "Некорректная настройка EA-прокси. Проверьте EA_PROXY_SERVER, EA_PROXY_USERNAME и EA_PROXY_PASSWORD в .env.")
    except browser_sessions.SessionStateError:
        jobs.update_job(job_id, "failed", "Не удалось восстановить или сохранить собственную сессию браузера. Проверьте локальный файл сессии и доступ к диску.")
    except Exception:
        # Avoid recording Playwright call logs, which can include passwords.
        jobs.update_job(job_id, "failed", "Ошибка помощника регистрации. Аккаунт не помечен созданным.")
