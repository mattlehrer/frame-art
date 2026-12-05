import requests

from . import config


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": config.USER_AGENT, "AIC-User-Agent": config.USER_AGENT})
    return s
