"""Check the private runtime repository through credential-free GitHub requests."""

import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

UNAVAILABLE = {0, 401, 403, 408, 429, 500, 502, 503, 504}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_status(method, url):
    request = Request(url, method=method, headers={"Cache-Control": "no-cache", "User-Agent": "WikiTechMa-V10"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            return response.status
    except HTTPError as error:
        error.close()
        return error.code
    except (URLError, OSError):
        return 0


def verify_anonymous_access(repository, branch, probe=http_status):
    api = f"https://api.github.com/repos/{repository}"
    metadata = probe("GET", api)
    if metadata != 404 and metadata not in UNAVAILABLE:
        raise ValueError(f"Anonymous GitHub metadata returned unexpected HTTP {metadata}.")

    state = probe("HEAD", f"{api}/contents/seen.json?{urlencode({'ref': branch})}")
    if metadata == state == 404:
        return "Anonymous metadata and state returned HTTP 404."
    if state != 404 and state not in UNAVAILABLE:
        raise ValueError(f"Anonymous GitHub state returned unexpected HTTP {state}.")

    git = f"https://github.com/{repository}.git/info/refs?service=git-upload-pack"
    denied = probe("GET", git)
    if denied not in {401, 404}:
        raise ValueError(f"Anonymous GitHub access remains unverified (API {metadata}/{state}, Git {denied}).")
    return f"Anonymous Git access denied (HTTP {denied}) after API responses {metadata}/{state}."


if __name__ == "__main__":
    try:
        print(verify_anonymous_access(os.environ["STATE_REPOSITORY"], os.environ["STATE_BRANCH"]))
    except (KeyError, ValueError) as exc:
        raise SystemExit(f"::error::{exc}") from None
