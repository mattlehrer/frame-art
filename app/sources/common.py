"""Shared by the sources that are crawled one work at a time."""
import logging
import time

import requests

log = logging.getLogger("sources")
RETRY_WAITS = (30, 120, 300)  # seconds


class Unavailable(Exception):
    """The museum refused or failed. Wait and try again later."""


def get(session, url, **kwargs):
    """Returns None when the thing does not exist."""
    try:
        r = session.get(url, timeout=60, **kwargs)
    except requests.RequestException as e:
        raise Unavailable(str(e)) from e
    if r.status_code == 404:
        r.close()
        return None
    if r.status_code >= 300:
        r.close()
        raise Unavailable(f"HTTP {r.status_code}")
    return r


def retry(fn):
    """For listing requests: one slow answer must not abandon the whole crawl."""
    for wait in (*RETRY_WAITS, None):
        try:
            return fn()
        except Unavailable as e:
            if wait is None:
                raise
            log.warning("listing unavailable (%s), retrying in %ds", e, wait)
            time.sleep(wait)
