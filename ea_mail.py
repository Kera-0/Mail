"""Extract a verification code from the newest EA message."""

from email.utils import parseaddr
import re

from steam_mail import EmailHTML, timestamp


LABEL = re.compile(
    r"(?:\b(?:verification|security|confirmation|login|authentication|access)\s+code\b|"
    r"\b(?:your\s+)?code\s*(?:is|:)|"
    r"код\s*(?:подтверждения|безопасности|проверки|для\s+входа|доступа|:)|"
    r"\b(?:verificatiecode|beveiligingscode|aanmeldcode|sicherheitscode|bestätigungscode)\b|"
    r"\bcode\s+de\s+(?:vérification|verification|sécurité)|"
    r"\bc[oó]digo\s+de\s+(?:verificaci[oó]n|seguridad)|"
    r"\bcodice\s+di\s+(?:verifica|sicurezza))",
    re.IGNORECASE,
)
SIX_DIGITS = re.compile(r"(?<![A-Za-z0-9])([0-9](?:[ \t-]?[0-9]){5})(?![A-Za-z0-9])")


def latest_ea_letter(letters: list[dict]) -> dict | None:
    ea = []
    for letter in letters:
        address = parseaddr(letter.get("sender") or "")[1].lower()
        domain = address.rpartition("@")[2]
        if domain == "ea.com" or domain.endswith(".ea.com"):
            ea.append(letter)
    return max(ea, key=timestamp) if ea else None


def code_from_text(text: str) -> str | None:
    # Strip URLs and emails before inspecting visible text, not CSS or link tokens.
    text = re.sub(r"https?://\S+|\S+@\S+", " ", text)
    text = re.sub(r"\s+", " ", text.replace("\u200b", "").replace("\ufeff", ""))
    for label in LABEL.finditer(text):
        following = text[label.end():label.end() + 120]
        # Ignore a label if an unrelated number occurs before the potential code.
        first_number = re.search(r"[0-9]", following)
        if first_number:
            match = SIX_DIGITS.match(following, first_number.start())
            if match:
                # Do not extract six digits out of a longer, spaced numeric value.
                before, after = following[:match.start()], following[match.end():]
                if re.search(r"[0-9][ \t-]*$", before) or re.match(r"[ \t-]*[0-9]", after):
                    continue
                return re.sub(r"[^0-9]", "", match.group(1))
    return None


def extract_ea_code(letter: dict) -> str | None:
    body = letter.get("letter") or {}
    html = EmailHTML()
    html.feed(body.get("html") or "")
    return code_from_text(body.get("text") or "") or code_from_text("".join(html.parts))
