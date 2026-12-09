
"""Low-cost probes for the Wikidata Query Service transition."""

from datetime import timedelta
from time import monotonic

from collectors.http import SourceError, json_object
from models import iso_datetime

# Q42's instance-of-human statement is in the main graph. NOW() detects stale
# intermediary responses without generating a fresh query URL on every probe.
QUERY = ("SELECT (NOW() AS ?checked) WHERE { "
         "<http://www.wikidata.org/entity/Q42> "
         "<http://www.wikidata.org/prop/direct/P31> "
         "<http://www.wikidata.org/entity/Q5> } LIMIT 1")

ENDPOINTS = {
    "WDQS v2": ("https://query-next.wikidata.org", 10),
    "WDQS v1": ("https://query.wikidata.org", 30),
}


def validate_result(body, now):
    payload = json_object(body)
    try:
        variable = payload["head"]["vars"]
        rows = payload["results"]["bindings"]
        if variable != ["checked"] or len(rows) != 1:
            raise ValueError
        result = rows[0]["checked"]
        if result.get("type") not in {"literal", "typed-literal"}:
            raise ValueError
        stamp = iso_datetime(result["value"])
    except (KeyError, TypeError, AttributeError, ValueError):
        raise SourceError("wdqs_result", "SPARQL returned no expected graph result") from None
    if stamp is None or not now - timedelta(minutes=3) <= stamp <= now + timedelta(minutes=2):
        raise SourceError("wdqs_stale_result", "SPARQL result execution time is missing or stale")
    return stamp


def poll(http, now, observations, reachability):
    for label, (site, minutes) in ENDPOINTS.items():
        key = label + " SPARQL"
        previous = observations.get(key, {})
        last = iso_datetime(previous.get("checked"))
        if last and now - last < timedelta(minutes=minutes, seconds=-20):
            continue
        reachability(http, label + " web", site + "/", now, observations)
        endpoint = site + "/sparql"
        row = {"checked": now.isoformat(), "scope": "single-runner functional SPARQL probe",
               "url": endpoint, "last_success": previous.get("last_success", "")}
        start = monotonic()
        try:
            body = http.get(endpoint, params={"query": QUERY, "format": "json"},
                            permitted=lambda url: url == endpoint, cache=False,
                            accept="application/sparql-results+json", attempts=1, timeout=(4, 6))
            # Collection can take time after the run's scheduling timestamp.
            stamp = validate_result(body, http.clock())
        except SourceError as exc:
            status = ("rate_limited" if exc.code in {"429", "cooldown"}
                      else "endpoint_request_failed" if exc.code in {"connection", "request", "403"}
                      else "query_execution_unverified")
            failures = previous.get("consecutive_failures", 0)
            row.update(status=status, code=exc.code,
                       consecutive_failures=failures if status == "rate_limited" else failures + 1)
        else:
            row.update(status="query_executed", consecutive_failures=0, last_success=now.isoformat(),
                       executed_at=stamp.isoformat(), latency_seconds=round(monotonic() - start, 2))
        observations[key] = row
