"""Bounded HTTP calls for provider clients."""

import json

import requests

USER_AGENT = "WaitWise/0.2 (course project data collector)"
TIMEOUT_SECONDS = (5, 25)
MAX_RESPONSE_BYTES = 1_000_000
_READ_CHUNK_BYTES = 64 * 1024


class ProviderError(Exception):
    """A provider request failed or returned something this app will not store."""

    def __init__(self, provider: str, message: str, *, status_code: int | None = None):
        self.provider = provider
        self.status_code = status_code
        super().__init__(f"{provider}: {message}")


def request_json(method: str, url: str, *, provider: str, params=None, data=None) -> dict:
    """Send one request and return a JSON object.

    Timeouts, rate limits, network errors, and invalid bodies become ProviderError.
    The body is counted as it arrives and rejected before JSON parsing once it
    passes MAX_RESPONSE_BYTES.
    """
    response = None
    try:
        response = requests.request(
            method,
            url,
            params=params,
            data=data,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=True,
            stream=True,
        )
        if response.status_code == 429:
            raise ProviderError(provider, "rate limited the request", status_code=429)
        if response.status_code >= 400:
            raise ProviderError(
                provider,
                f"HTTP {response.status_code}",
                status_code=response.status_code,
            )

        body = _read_bounded_body(response, provider)
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise ProviderError(provider, "response was not valid JSON") from exc
        if not isinstance(payload, dict):
            raise ProviderError(provider, "response was not a JSON object")
        return payload
    except requests.Timeout as exc:
        raise ProviderError(provider, "request timed out") from exc
    except requests.ConnectionError as exc:
        raise ProviderError(provider, "network error") from exc
    except requests.RequestException as exc:
        raise ProviderError(provider, "request failed") from exc
    finally:
        if response is not None:
            response.close()


def _read_bounded_body(response: requests.Response, provider: str) -> bytes:
    """Read the response in chunks and stop as soon as the cap is exceeded."""
    chunks = []
    total = 0
    for chunk in response.iter_content(chunk_size=_READ_CHUNK_BYTES):
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ProviderError(provider, "response was larger than the collector allows")
        chunks.append(chunk)
    return b"".join(chunks)
