from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from mixfont.errors import (
    MixfontAPIError,
    MixfontError,
    MixfontGenerationCancelledError,
    MixfontGenerationError,
    MixfontTimeoutError,
)

__version__ = "0.3.0"
DEFAULT_BASE_URL = "https://api.mixfont.com/v1"
DEFAULT_WAIT_INTERVAL_SECONDS = 5.0
DEFAULT_WAIT_TIMEOUT_SECONDS = 10 * 60.0

JsonObject = Dict[str, Any]


class Mixfont:
    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = 30.0,
    ) -> None:
        api_key = api_key.strip()

        if not api_key:
            raise MixfontError("A Mixfont API key is required.")

        self._api_key = api_key
        self._base_url = DEFAULT_BASE_URL
        self._timeout = timeout
        self.generations = GenerationsClient(self)
        self.svg = SvgClient(self)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[JsonObject] = None,
        svg: bool = False,
    ) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {
            "Accept": "image/svg+xml" if svg else "application/json",
            "User-Agent": f"mixfont-python/{__version__}",
        }

        if data is not None:
            headers["Content-Type"] = "application/json"

        request = Request(
            f"{self._base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )

        request.add_unredirected_header("x-api-key", self._api_key)

        try:
            with urlopen(request, timeout=self._timeout) as response:
                return response.read() if svg else _read_json_body(response)
        except HTTPError as error:
            body_data = _read_json_body(error)
            raise MixfontAPIError(
                _read_error_message(body_data)
                or f"Mixfont request failed with status {error.code}.",
                status_code=error.code,
                body=body_data,
            ) from None
        except URLError as error:
            raise MixfontError(f"Mixfont request failed: {error.reason}") from error


class _GenerationPoller:
    _failure_message: str
    _path: str

    def __init__(self, client: Mixfont) -> None:
        self._client = client

    def get(self, generation_id: str) -> JsonObject:
        identifier = quote(_normalize_generation_id(generation_id), safe="")
        return self._client._request("GET", f"{self._path}/{identifier}")

    def wait(
        self,
        generation_id: str,
        *,
        interval_seconds: float = DEFAULT_WAIT_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
    ) -> JsonObject:
        _validate_positive_number(interval_seconds, "interval_seconds")
        _validate_positive_number(timeout_seconds, "timeout_seconds")

        started_at = time.monotonic()
        last_generation: Optional[JsonObject] = None

        while time.monotonic() - started_at <= timeout_seconds:
            last_generation = self.get(generation_id)
            status = last_generation.get("status")

            if status == "succeeded":
                return last_generation

            if status == "failed":
                raise MixfontGenerationError(
                    last_generation.get("error") or self._failure_message,
                    generation=last_generation,
                )

            if status == "cancelled":
                raise MixfontGenerationCancelledError(
                    "Font generation was cancelled.",
                    generation=last_generation,
                )

            elapsed_seconds = time.monotonic() - started_at
            remaining_seconds = timeout_seconds - elapsed_seconds

            if remaining_seconds <= 0:
                break

            time.sleep(min(interval_seconds, remaining_seconds))

        raise MixfontTimeoutError(
            f"Timed out waiting for Mixfont generation {generation_id}.",
            generation=last_generation,
        )


class GenerationsClient(_GenerationPoller):
    _path = "/font-generations"
    _failure_message = "Font generation failed."

    def create(
        self,
        *,
        prompt: Optional[str] = None,
        image_url: Optional[str] = None,
        glyph_set: Optional[str] = None,
        font_type: Optional[str] = None,
        quality: Optional[str] = None,
    ) -> JsonObject:
        has_prompt = _has_text(prompt)
        has_image_url = _has_text(image_url)

        if has_prompt == has_image_url:
            raise MixfontError("Provide exactly one of prompt or image_url.")

        body: JsonObject = {}
        path = "/font-generations/text"

        if has_prompt:
            body["prompt"] = prompt
        else:
            body["image_url"] = image_url
            path = "/font-generations/image"

        if glyph_set is not None:
            body["glyph_set"] = glyph_set
        if font_type is not None:
            body["font_type"] = font_type
        if quality is not None:
            body["quality"] = quality

        return self._client._request("POST", path, body=body)


class SvgClient(_GenerationPoller):
    _path = "/svg"
    _failure_message = "SVG generation failed."

    def create(
        self,
        *,
        prompt: str,
        quality: Optional[str] = None,
        aspect_ratio: Optional[str] = None,
        reference_images: Optional[Sequence[str]] = None,
    ) -> JsonObject:
        if not _has_text(prompt):
            raise MixfontError("An SVG prompt is required.")

        body: JsonObject = {"prompt": prompt}
        if quality is not None:
            body["quality"] = quality
        if aspect_ratio is not None:
            body["aspect_ratio"] = aspect_ratio
        if reference_images is not None:
            body["reference_images"] = reference_images
        return self._client._request("POST", self._path, body=body)

    def download(self, generation_id: str) -> bytes:
        identifier = quote(_normalize_generation_id(generation_id), safe="")
        return self._client._request("GET", f"{self._path}/{identifier}/download", svg=True)


def _has_text(value: Optional[str]) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _normalize_generation_id(generation_id: str) -> str:
    generation_id = generation_id.strip()

    if not generation_id:
        raise MixfontError("A Mixfont generation id is required.")

    return generation_id


def _validate_positive_number(value: float, name: str) -> None:
    if not math.isfinite(value) or value <= 0:
        raise MixfontError(f"{name} must be a positive number.")


def _read_json_body(response: Any) -> JsonObject:
    raw_body = response.read()

    if not raw_body:
        return {}

    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}

    return body if isinstance(body, dict) else {}


def _read_error_message(body: JsonObject) -> Optional[str]:
    error = body.get("error")

    if isinstance(error, str) and error.strip():
        return error

    return None
