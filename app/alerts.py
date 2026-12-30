"""E-mail alerts through a Healthchecks.io style ping URL.

The monitor e-mails when it receives a /fail ping, and also when no ping arrives at all, so
it notices a scheduler or host that stopped working. The URL is a secret: never log it.
"""
import logging

import httpx

log = logging.getLogger(__name__)


def ping(url: str, problem: str | None = None, http: httpx.Client | None = None) -> bool:
    if not url:
        return False
    target = f"{url}/fail" if problem else url
    try:
        response = (http or httpx).post(target, content=(problem or "ok").encode(), timeout=10)
        ok = response.status_code < 300
    except httpx.HTTPError:
        ok = False
    if not ok:
        log.error("The alert service could not be reached")
    return ok
