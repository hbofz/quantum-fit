"""A person's own Anthropic key: one call that lists the models tells us whether the key works and which organization
it belongs to. The key is never kept, logged or put in a sentence; only a hash of the organization is."""
import hashlib
import re

import requests

MODELS_URL = "https://api.anthropic.com/v1/models"
TIMEOUT_S = 15
KEY_FORMAT = re.compile(r"sk-ant-[A-Za-z0-9_-]+")  # also keeps spaces and line breaks out of the request header
BAD_FORMAT = "That doesn't look like an Anthropic key. It starts with sk-ant-."
REFUSED = "That key didn't work. Check that you copied all of it, from sk-ant to the last character."
UNREACHABLE = "Anthropic could not be reached to check the key. Try again in a minute."


class KeyRefused(Exception):
    """str(e) is the sentence to show; status is 401 for a key that will not do, 503 when Anthropic did not say."""

    def __init__(self, sentence: str, status: int = 401):
        super().__init__(sentence)
        self.status = status


def key_owner(api_key: str) -> str:
    """The owner the key belongs to: the first 24 hex characters of the SHA-256 of its organization id. Blocks for up
    to TIMEOUT_S, so callers run it in a thread."""
    key = api_key.strip()
    if not KEY_FORMAT.fullmatch(key):
        raise KeyRefused(BAD_FORMAT)
    try:
        # no redirects: requests would carry x-api-key along to whatever host a redirect names
        r = requests.get(MODELS_URL, headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=TIMEOUT_S,
                         allow_redirects=False)
    except requests.RequestException:
        raise KeyRefused(UNREACHABLE, 503) from None  # no chained error, so nothing about the request reaches a log
    if r.status_code in (401, 403):
        raise KeyRefused(REFUSED)
    org = r.headers.get("anthropic-organization-id")
    if r.status_code != 200 or not org:
        raise KeyRefused(UNREACHABLE, 503)
    return hashlib.sha256(org.encode()).hexdigest()[:24]
