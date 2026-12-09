
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import requests
from langdetect import DetectorFactory, LangDetectException, detect

from models import clean, digest

DetectorFactory.seed = 0
TEXT_FIELDS = ("action", "affected", "audience", "benefits", "eligibility", "fees", "funding",
               "impact", "location", "purpose", "requirements", "risk", "scholarship", "supported",
               "instructions", "why", "severity")
NUMBERS = re.compile(r"(?<!\w)(?:CVE-\d{4}-\d+|\d+(?:[.,:/-]\d+)*)(?!\w)", re.I)
ARABIC = re.compile(r"[\u0600-\u06ff]")


def detect_language(item):
    value = clean(f"{item.title}. {item.text[:1500]}")
    if len(ARABIC.findall(value)) >= max(12, len(value) // 6):
        return "ar" if item.language in {"", "en", "ary", "arz"} else item.language
    if item.language:
        return item.language
    try:
        return detect(value) if len(value) >= 25 else ""
    except LangDetectException:
        return ""


def translation_key(item):
    values = [item.title, item.text] + [str(item.fields.get(k, "")) for k in TEXT_FIELDS]
    return digest("\n".join(values))


class Translator:
    def __init__(self, config):
        self.url = config.translation_url
        self.api_key = config.translation_key
        self.manual = {}
        self.calls = 0
        if config.translation_file:
            data = json.loads(Path(config.translation_file).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Translation file must be a JSON object")
            self.manual = data
        if self.url:
            parsed = urlsplit(self.url)
            if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}):
                raise ValueError("Use HTTPS or loopback HTTP for the configured translation service")

    @staticmethod
    def preserves_evidence(raw, translated):
        return (isinstance(translated, str) and bool(translated.strip()) and not ARABIC.search(translated)
                and all(token.casefold() in translated.casefold() for token in NUMBERS.findall(raw)))

    def translate(self, item):
        language = detect_language(item)
        if language == "en":
            return True
        # Fingerprints tie operator-approved English to the exact current source text.
        key = translation_key(item)
        item.fields["translation_key"] = key
        originals = {"title": item.title, "text": item.text}
        originals.update({k: str(item.fields[k]) for k in TEXT_FIELDS if item.fields.get(k)})
        translations = self.manual.get(key, {})
        if not translations and self.url and self.calls < 8 and language:
            self.calls += 1
            try:
                request = {"q": list(originals.values()), "source": language, "target": "en", "format": "text"}
                if self.api_key:
                    request["api_key"] = self.api_key
                response = requests.post(self.url, json=request, timeout=(4, 12), allow_redirects=False)
                if response.status_code == 200:
                    translated = response.json().get("translatedText")
                    if isinstance(translated, list) and len(translated) == len(originals):
                        translations = dict(zip(originals, translated))
            except (requests.RequestException, ValueError, AttributeError):
                return False
        if not isinstance(translations, dict) or any(
            not self.preserves_evidence(raw, translations.get(field))
            for field, raw in originals.items() if raw
        ):
            return False
        item.fields["original_language"] = language or "undetermined"
        item.fields["original_title"] = item.title
        item.title, item.text = translations["title"], translations.get("text", "")
        item.fields.update({key: translations[key] for key in TEXT_FIELDS if key in translations})
        item.language = "en"
        return True
