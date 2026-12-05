"""Bounded HTTP calls for provider clients."""

import json

import requests

USER_AGENT = "WaitWise/1.0 (course project; https://github.com/timothy-choi/waitwise)"
TIMEOUT_SECONDS = (5, 25)
MAX_RESPONSE_BYTES = 1_000_000
_READ_CHUNK_BYTES = 64 * 1024


class ProviderError(Exception):
    """A provider request failed or returned something this app will not store."""

    def __init__(self, provider: str, message: str, *, status_code: int | None = None):
        self.provider = provider
        self.status_code = status_code
        super().__init__(f"{provider}: {message}")


def request_json(
    method: str,
    url: str,
    *,
    provider: str,
    params=None,
    data=None,
    allow_list: bool = False,
    empty_status_codes=(),
    redact=(),
):
    """Send one request and return a JSON object, or a JSON array when allowed.

    Timeouts, rate limits, network errors, and invalid bodies become ProviderError.
    The body is counted as it arrives and rejected before JSON parsing once it
    passes MAX_RESPONSE_BYTES. Nominatim and LocationIQ search return an array,
    so those callers set allow_list. Overpass and Open-Meteo stay on the
    object-only default. empty_status_codes returns an empty list for a status
    the caller treats as no matches. redact values are kept out of the error
    text, and those requests do not chain the underlying HTTP exception.
    """
    secrets = tuple(value for value in redact if value)

    def fail(message: str, status_code: int | None = None, cause: Exception | None = None):
        error = ProviderError(provider, _redact_text(message, secrets), status_code=status_code)
        if cause is not None and not secrets:
            raise error from cause
        raise error from None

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
        if response.status_code in empty_status_codes:
            return []
        if response.status_code == 429:
            fail("rate limited the request", status_code=429)
        if response.status_code >= 400:
            fail(f"HTTP {response.status_code}", status_code=response.status_code)

        body = _read_bounded_body(response, provider)
        try:
            payload = json.loads(body)
        except ValueError as exc:
            fail("response was not valid JSON", cause=exc)
        if isinstance(payload, dict):
            return payload
        if allow_list and isinstance(payload, list):
            return payload
        fail("response was not a JSON object")
    except ProviderError:
        raise
    except requests.Timeout as exc:
        fail("request timed out", cause=exc)
    except requests.ConnectionError as exc:
        fail("network error", cause=exc)
    except requests.RequestException as exc:
        fail("request failed", cause=exc)
    finally:
        if response is not None:
            response.close()


def _redact_text(message: str, secrets: tuple[str, ...]) -> str:
    cleaned = message
    for secret in secrets:
        cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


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
