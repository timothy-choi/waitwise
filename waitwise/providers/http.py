"""Bounded HTTP calls for provider clients."""

import requests

USER_AGENT = "WaitWise/0.2 (course project data collector)"
TIMEOUT_SECONDS = (5, 25)
MAX_RESPONSE_BYTES = 1_000_000


class ProviderError(Exception):
    """A provider request failed or returned something this app will not store."""

    def __init__(self, provider: str, message: str, *, status_code: int | None = None):
        self.provider = provider
        self.status_code = status_code
        super().__init__(f"{provider}: {message}")


def request_json(method: str, url: str, *, provider: str, params=None, data=None) -> dict:
    """Send one request and return a JSON object.

    Timeouts, rate limits, network errors, and invalid bodies become ProviderError.
    """
    try:
        response = requests.request(
            method,
            url,
            params=params,
            data=data,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=True,
        )
    except requests.Timeout as exc:
        raise ProviderError(provider, "request timed out") from exc
    except requests.ConnectionError as exc:
        raise ProviderError(provider, "network error") from exc
    except requests.RequestException as exc:
        raise ProviderError(provider, "request failed") from exc

    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ProviderError(provider, "response was larger than the collector allows")

    if response.status_code == 429:
        raise ProviderError(provider, "rate limited the request", status_code=429)
    if response.status_code >= 400:
        raise ProviderError(provider, f"HTTP {response.status_code}", status_code=response.status_code)

    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderError(provider, "response was not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ProviderError(provider, "response was not a JSON object")
    return payload
