"""Optional HTTP or authenticated SOCKS5 proxy for EA browser traffic only."""

import argparse
from contextlib import contextmanager, ExitStack
import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def configured_proxy_country() -> str | None:
    if not os.getenv("EA_PROXY_SERVER", "").strip():
        return None
    match = re.search(r"(?:^|-)country-([a-z]{2})(?:-|$)",
                      os.getenv("EA_PROXY_USERNAME", ""), re.I)
    return match.group(1).upper() if match else None


def detect_exit_location(context) -> dict:
    page = context.new_page()
    try:
        response = page.goto("https://ipinfo.io/json", wait_until="domcontentloaded", timeout=30000)
        if response is None or response.status != 200:
            raise ValueError("Не удалось определить страну выходного IP.")
        data = response.json()
        address = str(ipaddress.ip_address(data.get("ip")))
        country = str(data.get("country", "")).upper()
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("Сервис геолокации не вернул код страны.")
        return {"ip": address, "country": country}
    finally:
        page.close()


def browser_options(channel: str | None, *, headless: bool = False) -> dict:
    options = {"headless": headless, "channel": channel or None}
    server = os.getenv("EA_PROXY_SERVER", "").strip()
    username = os.getenv("EA_PROXY_USERNAME", "")
    password = os.getenv("EA_PROXY_PASSWORD", "")
    if not server:
        if username or password:
            raise ValueError("Для учётных данных прокси нужен EA_PROXY_SERVER.")
        return options
    try:
        parsed = urlsplit(server)
        valid = (parsed.scheme in {"http", "https", "socks5", "socks5h"} and parsed.hostname and parsed.port
                 and parsed.username is None and parsed.password is None
                 and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("EA_PROXY_SERVER должен иметь формат http://host:port или socks5://host:port без логина и пароля.")
    if bool(username) != bool(password):
        raise ValueError("Укажите вместе EA_PROXY_USERNAME и EA_PROXY_PASSWORD.")
    proxy = {"server": server}
    if username:
        proxy.update(username=username, password=password)
    options["proxy"] = proxy
    return options


@contextmanager
def browser_transport_options(channel: str | None, *, headless: bool = False):
    options = browser_options(channel, headless=headless)
    proxy = options.get("proxy")
    if proxy and urlsplit(proxy["server"]).scheme in {"socks5", "socks5h"}:
        from socks_bridge import SOCKSBridge
        with SOCKSBridge(proxy) as local_proxy:
            yield {**options, "proxy": local_proxy}
    else:
        yield options


def check_proxy(checks: int = 1) -> list[str]:
    from playwright.sync_api import sync_playwright
    channel = os.getenv("EA_BROWSER_CHANNEL", "msedge" if os.name == "nt" else "")
    if "proxy" not in browser_options(channel, headless=True):
        raise ValueError("Прокси не настроен: проверка напрямую не выполняется.")
    addresses = []
    with ExitStack() as resources, sync_playwright() as p:
        options = resources.enter_context(browser_transport_options(channel, headless=True))
        browser = p.chromium.launch(**options)
        try:
            for number in range(checks):
                context = browser.new_context()
                try:
                    page = context.new_page()
                    response = page.goto(f"https://api.ipify.org/?format=json&probe={number}",
                                         wait_until="domcontentloaded", timeout=30000)
                    if response is None or response.status != 200:
                        raise ValueError("Проверочный сервис не вернул HTTP 200.")
                    value = response.json().get("ip")
                    addresses.append(str(ipaddress.ip_address(value)))
                finally:
                    context.close()
        finally:
            browser.close()
    return addresses


if __name__ == "__main__":
    from dotenv import load_dotenv
    from playwright.sync_api import Error as BrowserError
    load_dotenv(Path(__file__).parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checks", type=int, choices=range(1, 4), default=1)
    args = parser.parse_args()
    try:
        for number, ip in enumerate(check_proxy(args.checks), 1):
            print(f"Proxy check {number}: OK, IP {ip}")
    except ValueError as exc:
        print(str(exc))
        raise SystemExit(1)
    except BrowserError as exc:
        markers = ("ERR_PROXY_CONNECTION_FAILED", "ERR_PROXY_AUTH_REQUESTED",
                   "ERR_INVALID_AUTH_CREDENTIALS", "ERR_TUNNEL_CONNECTION_FAILED",
                   "ERR_TIMED_OUT", "ERR_CONNECTION_CLOSED")
        kind = next((marker for marker in markers if marker in str(exc)), "browser/proxy error")
        print(f"Proxy check failed: {kind}. No direct connection was attempted.")
        raise SystemExit(1)
