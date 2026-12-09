
import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timezone
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

UTC = timezone.utc


def iso_datetime(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return result if result.tzinfo is not None else result.replace(tzinfo=UTC)


def date_value(value):
    """Keep calendar dates distinct from instants with a verified time zone."""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        result = iso_datetime(value)
        return result if result and re.search(r"(?:Z|[+-]\d{2}:\d{2})$", str(value)) else None


def instant(value, zone, end=False):
    parsed = date_value(value)
    if isinstance(parsed, datetime):
        return parsed
    return datetime.combine(parsed, time.max if end else time.min, zone) if parsed else None


def clean(value):
    return " ".join(str(value or "").split())


def normalized(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.findall(r"\w+", value, re.UNICODE))


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_url(value, *, fragment=False):
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
    except (ValueError, UnicodeError):
        return ""
    if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
        return ""
    host = {"wikimedia.statuspage.io": "www.wikimediastatus.net"}.get(host, host)
    path = parsed.path.rstrip("/") or "/"
    if path.startswith("/wiki/"):
        path = quote(unquote(path).replace(" ", "_"), safe="/:(),!@")
    ignored = {"fbclid", "gclid", "mc_cid", "mc_eid"}
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                             if not k.lower().startswith("utm_") and k.lower() not in ignored))
    return urlunsplit(("https", host, path, query, parsed.fragment if fragment else ""))


@dataclass
class Candidate:
    source: str
    uid: str
    title: str
    url: str
    category: str = "update"
    published: str = ""
    text: str = ""
    project: str = ""
    language: str = ""
    official: bool = True
    fields: dict = field(default_factory=dict)
    legacy_ids: list[str] = field(default_factory=list)
    score: int = 0

    @property
    def base_id(self):
        return f"{self.source}:{self.uid}"

    def serialize(self):
        return asdict(self)
