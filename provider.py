"""A small, synchronous client for chat completions that return JSON objects."""

import http.client as http
import ipaddress
import json
import math
from urllib.parse import urlsplit


MAX_RESPONSE = 4 * 1024 * 1024


class ProviderError(Exception):
    """Safe to display without exposing the request or the provider's reply."""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _object(text):
    obj = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected an object")
    # Reject non-finite numbers and lone surrogates accepted by json.loads.
    json.dumps(obj, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return obj


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


class Client:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 120):
        try:
            url = urlsplit(base_url)
            host, port = url.hostname, url.port
            if (not host or url.scheme not in ("http", "https") or url.username is not None
                    or port == 0 or any(c in base_url for c in "?#\\")
                    or not base_url.isascii() or not base_url.isprintable() or " " in base_url):
                raise ValueError
        except ValueError:
            raise ProviderError("Use an HTTP(S) API base URL without credentials, query or fragment.") from None
        if url.scheme == "http" and not _loopback(host):
            raise ProviderError("Use HTTPS for remote models. HTTP is for loopback only.")
        if not model.strip():
            raise ProviderError("Choose a model first.")
        if not api_key.isascii() or not api_key.isprintable() or " " in api_key:
            raise ProviderError("Check the API key for spaces or invalid characters.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ProviderError("Choose a positive timeout in seconds.")
        self._connection = http.HTTPSConnection if url.scheme == "https" else http.HTTPConnection
        self._host, self._port, self._timeout = host, port, timeout
        self._path = url.path.rstrip("/") + "/chat/completions"
        self._model, self._key = model.strip(), api_key

    def ask(self, system: str, context: dict) -> dict:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        try:
            body = json.dumps({
                "model": self._model,
                "stream": False,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False)},
                ],
            }, ensure_ascii=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ProviderError("The request must contain valid JSON text.") from None

        # A direct connection never forwards credentials to a redirect target.
        conn = self._connection(self._host, self._port, timeout=self._timeout)
        try:
            conn.request("POST", self._path, body=body, headers=headers)
            response = conn.getresponse()
            if 300 <= response.status < 400:
                raise ProviderError("The provider redirected the request. Use the final API base URL.")
            if not 200 <= response.status < 300:
                hint = {
                    401: "Check your API key.",
                    403: "Check access to the model.",
                    404: "Check the API base URL and model name.",
                    429: "Check your quota or try again later.",
                }.get(response.status, "Check the provider and model settings.")
                raise ProviderError(f"Provider returned HTTP {response.status}. {hint}")
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise ProviderError("Provider reply exceeds 4 MiB. Try a smaller task.")
        except TimeoutError:
            raise ProviderError("The model timed out. Try a smaller task or a longer timeout.") from None
        except (OSError, http.HTTPException, ValueError, OverflowError):
            raise ProviderError("Can't reach the model. Check the API base URL and connection.") from None
        finally:
            conn.close()

        try:
            choice = _object(data.decode("utf-8"))["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise ProviderError("The model stopped early. Try a smaller task.")
            text = choice["message"]["content"].strip()
            if text.startswith("```"):
                fence, _, rest = text.partition("\n")
                if fence.strip().lower() not in ("```", "```json") or not rest.endswith("```"):
                    raise ValueError
                text = rest[:-3].strip()
            return _object(text)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
            raise ProviderError("Expected a complete JSON object from the model. Try again.") from None
