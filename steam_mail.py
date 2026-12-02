"""Extract Steam authentication details without following email links."""

from email.utils import parseaddr
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit


STEAM_DOMAINS = ("steampowered.com", "steamcommunity.com")
CODE_LABEL = re.compile(
    r"(?:steam\s*guard\s*(?:code)?|(?:your\s+)?(?:access|security|verification|login|confirmation|authentication)\s+code|"
    r"(?:your\s+)?code\s*(?:is|:)|"
    r"(?:ваш\s+)?код\s*(?:(?:доступа|безопасности|подтверждения|авторизации|для\s+входа)|:))",
    re.IGNORECASE,
)
CODE = re.compile(r"(?<![A-Za-z0-9])([A-Z0-9]{5})(?![A-Za-z0-9])")
NOT_CODES = {"STEAM", "GUARD", "EMAIL", "LOGIN", "VALVE", "HTTPS"}


class EmailHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.links = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "style", "script"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {"p", "div", "td", "tr", "br", "h1", "h2", "h3"}:
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in {"head", "style", "script"}:
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and tag in {"p", "div", "td", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def is_steam_sender(sender: str) -> bool:
    address = parseaddr(sender)[1].lower()
    domain = address.rpartition("@")[2]
    return any(domain == allowed or domain.endswith("." + allowed) for allowed in STEAM_DOMAINS)


def timestamp(letter: dict) -> int:
    try:
        return int(letter.get("date") or 0)
    except (TypeError, ValueError):
        return 0


def extract_code(text: str) -> str | None:
    # Do not mistake URL parameters or email addresses for short codes.
    text = re.sub(r"https?://\S+|\S+@\S+", " ", text)
    # Mail templates contain hundreds of formatting spaces before the actual code.
    # Normalize first so the search window measures meaningful text, not indentation.
    text = re.sub(r"\s+", " ", text.replace("\u200b", "").replace("\ufeff", ""))
    for label in CODE_LABEL.finditer(text):
        following = text[label.end():label.end() + 160]
        for candidate in CODE.finditer(following):
            if re.search(r"©|\bPO\s+Box\b|\bBellevue\b|\bValve\s+Corporation\b",
                         following[:candidate.start()], re.I):
                break
            value = candidate.group(1)
            if value not in NOT_CODES:
                return value
    return None


def verification_link(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in {"store.steampowered.com", "steamcommunity.com", "help.steampowered.com"}
            and parsed.username is None
            and parsed.password is None
            and parsed.port in {None, 443}
            and parsed.path.rstrip("/") in {"/account/newaccountverification", "/account/verifyemail"}
        )
    except ValueError:
        return False


def extract_steam_details(letter: dict) -> dict:
    body = letter.get("letter") or {}
    html = EmailHTML()
    html.feed(body.get("html") or "")
    text = body.get("text") or ""
    code = extract_code(text) or extract_code("".join(html.parts))
    urls = html.links + re.findall(r"https?://[^\s<>\"']+", text)
    url = next((value for value in urls if verification_link(value)), None)
    return {
        "type": "code" if code else "verification_link" if url else "not_found",
        "code": code,
        "verification_url": url,
    }


def latest_steam_letter(letters: list[dict]) -> dict | None:
    steam = [letter for letter in letters if is_steam_sender(letter.get("sender") or "")]
    return max(steam, key=timestamp) if steam else None
