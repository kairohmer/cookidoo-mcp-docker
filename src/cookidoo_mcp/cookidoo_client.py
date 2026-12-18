"""Cookidoo access layer.

Thin adapter over cookidoo-api plus raw HTTP calls to create, read and edit custom recipes.

Note on authentication: cookidoo-api 0.17.2 logs in via a browser-style
OAuth2 flow and stores session cookies in the shared aiohttp session, so the
raw requests here are authenticated by those cookies. Older library versions
exposed a bearer token as api.auth_data.access_token; when such a token is
available it is additionally sent as an Authorization header.
"""

import asyncio
import base64
import logging
import json
import re
import time
from typing import Any, NoReturn
from urllib.parse import urlparse

import aiohttp
import isodate
from cookidoo_api import (
    Cookidoo,
    CookidooAuthException,
    CookidooConfig,
    CookidooLocalizationConfig,
    get_localization_options,
)

logger = logging.getLogger(__name__)

PROPAGATION_DELAY_SECONDS = 3
FIELD_PATCH_DELAY_SECONDS = 8

# Image upload flow (reverse-engineered, see docs/plan-recipe-images.md).
# api_key and upload_preset are publicly visible in the Cookidoo browser
# widget; they are not secrets.
CLOUDINARY_UPLOAD_URL = "https://api-eu.cloudinary.com/v1_1/vorwerk-users-gc/image/upload"
CLOUDINARY_API_KEY = "993585863591145"
CLOUDINARY_UPLOAD_PRESET = "prod-customer-recipe-signed"
IMAGE_SOURCE = "uw"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# Cloudinary rejects smaller images ("minimum pixel resolution for aws_rek
# moderation", probed live 2026-07-20).
MIN_IMAGE_DIMENSION = 80
IMAGE_TRANSFORMATION = "t_web_rdp_recipe_584x480"
IMAGE_DISPLAY_BASE_URL = "https://ugc.assets.tmecosys.com/image/upload"
FULL_VIEW_ACCEPT = "application/vnd.vorwerk.customer-recipe.full+json"


# Only fixed vocabulary derived from the recipe schema may leave the client.
# Never forward arbitrary response text, even if it looks like a validation
# message: it may contain account details, cookies or the submitted recipe.
_ERROR_FIELDS = (
    "recipeName", "recipeMetadata", "workStatus", "name", "tools", "yield",
    "unitText", "prepTime", "cookTime", "totalTime", "ingredients",
    "instructions", "hints", "annotations", "missedUsages", "position",
    "offset", "length", "description", "speed", "temperature", "time",
)
_ERROR_HINTS = (
    "validation", "invalid", "required", "unsupported", "maximum", "minimum",
    "too long", "too many", "not found", "conflict", "forbidden",
    "unauthorized", "rate limit", "quota", "subscription", "server error",
    "bad request", "malformed", "constraint", "schema", "unprocessable",
)


class CookidooHTTPError(RuntimeError):
    """An HTTP failure with a deliberately sanitized diagnostic message."""

    def __init__(self, action: str, status: int, body: str) -> None:
        self.status = status
        snippet = body[:8192].strip()
        if not snippet:
            body_format = "empty"
        elif snippet.startswith("<"):
            body_format = "markup"
        else:
            try:
                json.loads(snippet)
                body_format = "json"
            except (ValueError, RecursionError):
                body_format = "text"
        # These are keyword hints, not confirmed error paths or reasons.
        def matches(words: tuple[str, ...]) -> str:
            return ",".join(
                word for word in words
                if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", snippet, re.IGNORECASE)
            ) or "none"

        super().__init__(
            f"{action} failed with status {status}; body={body_format}; "
            f"field_hints={matches(_ERROR_FIELDS)}; reason_hints={matches(_ERROR_HINTS)}"
        )


def _detect_image_format(data: bytes) -> tuple[str, str]:
    """Return (file extension, content type) from magic bytes.

    Format detection relies on magic bytes only; declared content types and
    file names from foreign sources are not trusted.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "png", "image/png"
    raise ValueError("Unsupported image data: only JPEG and PNG are accepted")


def _image_dimensions(data: bytes) -> tuple[int, int] | None:
    """Best-effort (width, height) from PNG or JPEG headers.

    Returns None when the header cannot be parsed; the upload then proceeds
    and Cloudinary stays the authority on whether the image is acceptable.
    """
    if data.startswith(b"\x89PNG"):
        if len(data) < 24 or data[12:16] != b"IHDR":
            return None
        return (
            int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"),
        )
    offset = 2
    while offset + 9 < len(data):
        if data[offset] != 0xFF:
            return None
        marker = data[offset + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[offset + 5 : offset + 7], "big")
            width = int.from_bytes(data[offset + 7 : offset + 9], "big")
            return (width, height)
        offset += 2 + int.from_bytes(data[offset + 2 : offset + 4], "big")
    return None


def _decode_base64_image(value: str) -> bytes:
    """Decode base64 image data, tolerating a data:image/...;base64, prefix."""
    payload = value.strip()
    if payload.startswith("data:"):
        _, _, payload = payload.partition(",")
    # DoS guard: refuse oversized payloads before the whitespace join and
    # the decode below each allocate a full copy. The bound is generous
    # (encoded size is 4/3 of the decoded size plus line-wrap whitespace);
    # the exact limit is enforced on the decoded bytes further down.
    if len(payload) > MAX_IMAGE_BYTES * 3 // 2:
        raise ValueError(
            f"image_base64 has {len(payload)} characters, exceeding the "
            f"maximum image size of {MAX_IMAGE_BYTES} bytes"
        )
    # LLM clients tend to wrap long base64 strings; whitespace is harmless.
    payload = "".join(payload.split())
    try:
        data = base64.b64decode(payload, validate=True)
    except ValueError as exc:  # binascii.Error is a ValueError subclass
        raise ValueError(f"image_base64 is not valid base64: {exc}") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Decoded image has {len(data)} bytes, "
            f"exceeding the maximum of {MAX_IMAGE_BYTES} bytes"
        )
    return data


def _fill_transformation(value: Any) -> Any:
    """Replace the literal {transformation} placeholder in CDN image URLs.

    The full-view read model returns image URLs like
    https://ugc.assets.tmecosys.com/image/upload/{transformation}/... where
    the client is expected to pick a transformation itself.
    """
    if isinstance(value, str):
        return value.replace("{transformation}", IMAGE_TRANSFORMATION)
    if isinstance(value, list):
        return [_fill_transformation(item) for item in value]
    if isinstance(value, dict):
        return {key: _fill_transformation(item) for key, item in value.items()}
    return value


async def _read_error_snippet(resp: aiohttp.ClientResponse) -> str:
    """Read at most 4 KiB of an error body.

    Used for responses from the photo upload service (Cloudinary),
    whose error bodies are untrusted and must not be buffered in full or
    embedded verbatim into exception messages.
    """
    raw = await resp.content.read(4096)
    return raw.decode(errors="replace")


def _parse_total_time(value: Any) -> int | None:
    """Parse a total time value (seconds or ISO-8601 duration) to seconds."""
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            if value.startswith("P"):
                return int(isodate.parse_duration(value).total_seconds())
            return int(float(value))
        except (ValueError, TypeError):
            return None
    return None


class CookidooClient:
    """Adapter around cookidoo-api with raw HTTP for custom recipe create/list."""

    def __init__(
        self,
        email: str,
        password: str,
        country: str = "de",
        language: str = "de-DE",
    ) -> None:
        self._email = email
        self._password = password
        self._country = country
        self._language = language
        self._session: aiohttp.ClientSession | None = None
        self._api: Cookidoo | None = None
        self.localization: CookidooLocalizationConfig | None = None
        self._login_lock = asyncio.Lock()

    async def login(self) -> None:
        """Log in to Cookidoo, creating the shared aiohttp session."""
        session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
        try:
            options = await get_localization_options(
                country=self._country, language=self._language
            )
            if not options:
                raise ValueError(
                    f"No Cookidoo localization found for country={self._country!r}, "
                    f"language={self._language!r}"
                )
            localization = options[0]
            api = Cookidoo(
                session=session,
                cfg=CookidooConfig(
                    email=self._email,
                    password=self._password,
                    localization=localization,
                ),
            )
            await api.login()
        except BaseException:
            await session.close()
            raise
        self._session = session
        self.localization = localization
        self._api = api

    async def ensure_login(self) -> None:
        """Log in exactly once; safe under concurrent calls."""
        async with self._login_lock:
            if self._api is None:
                await self.login()

    async def invalidate(self) -> None:
        """Drop the session and login state so the next ensure_login is fresh.

        Called when the session cookies have expired; cookidoo-api 0.17.2 has
        no refresh mechanism, a new login is the only way to re-authenticate.
        """
        async with self._login_lock:
            await self.close()
            self._api = None

    @property
    def api(self) -> Cookidoo:
        """The logged-in Cookidoo instance."""
        if self._api is None:
            raise RuntimeError("Not logged in, call ensure_login() first")
        return self._api

    async def close(self) -> None:
        """Close the aiohttp session."""
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def _base_url(self) -> str:
        """Scheme and host of the Cookidoo web API, e.g. https://cookidoo.de."""
        parsed = urlparse(self.localization.url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _headers(self) -> dict[str, str]:
        """Headers for raw requests; adds a bearer token when the lib exposes one."""
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        auth_data = getattr(self.api, "auth_data", None)
        token = getattr(auth_data, "access_token", None)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def create_custom_recipe(self, name: str, payload: dict) -> dict:
        """Create a custom recipe: POST an empty recipe, then PATCH the content."""
        if "ingredients" not in payload or "instructions" not in payload:
            raise ValueError("Recipe payload needs ingredients and instructions")
        create_url = f"{self._base_url}/created-recipes/{self.localization.language}"
        async with self._session.post(
            create_url, json={"recipeName": name}, headers=self._headers()
        ) as resp:
            if not 200 <= resp.status < 300:
                self._raise_for_status(
                    "Creating custom recipe (POST)", resp.status, await resp.text()
                )
            body = await resp.json()
        recipe_id = body["recipeId"]

        self._validate_recipe_id(recipe_id)

        # Live tests on cookidoo.de accepted each content field separately
        # while rejecting a combined PATCH with HTTP 400. The name is already
        # set by POST; image, visibility and metadata remain server defaults.
        # Write ingredients before instructions so ingredient annotations can
        # reference them. Keep the three interdependent time values together.
        groups = (
            ("ingredients",),
            ("instructions",),
            ("tools",),
            ("yield",),
            ("prepTime", "totalTime", "cookTime"),
            ("hints",),
        )
        patch_url = f"{create_url}/{recipe_id}"
        try:
            for keys in groups:
                patch = {key: payload[key] for key in keys if key in payload}
                if not patch:
                    continue
                await asyncio.sleep(FIELD_PATCH_DELAY_SECONDS)
                action = f"Writing new recipe (PATCH) [{','.join(keys)}]"
                status, text = await self._patch(patch_url, patch)
                if status in (404, 409) or 500 <= status < 600:
                    logger.warning(
                        "New recipe field PATCH failed: %s; retrying once",
                        CookidooHTTPError(action, status, text),
                    )
                    await asyncio.sleep(FIELD_PATCH_DELAY_SECONDS)
                    status, text = await self._patch(patch_url, patch)
                if status not in (200, 204):
                    self._raise_for_status(action, status, text)
        except BaseException as exc:
            cleaned_up = await self._delete_orphan(recipe_id)
            logger.warning(
                "New recipe PATCH failed; cleanup=%s",
                "completed" if cleaned_up else "failed",
            )
            # Do not let the outer auth retry create a duplicate if cleanup
            # failed. The user can inspect the unfinished recipe manually.
            if isinstance(exc, CookidooAuthException) and not cleaned_up:
                raise RuntimeError("New recipe cleanup failed after auth error") from None
            raise
        return {"recipe_id": recipe_id, "url": self._recipe_url(recipe_id)}

    async def update_custom_recipe(self, recipe_id: str, payload: dict) -> dict:
        """Replace recipe content in place without touching its photo or status."""
        self._validate_recipe_id(recipe_id)
        # Reuse the same write contract as creation, but omit fields that must
        # stay untouched on existing recipes (photo, visibility and metadata).
        writable = {
            "name", "tools", "yield", "prepTime", "cookTime", "totalTime",
            "ingredients", "instructions", "hints",
        }
        patch = {key: value for key, value in payload.items() if key in writable}
        url = f"{self._base_url}/created-recipes/{self.localization.language}/{recipe_id}"
        status, body = await self._patch(url, patch)
        if status not in (200, 204):
            self._raise_for_status("Updating existing recipe (PATCH)", status, body)
        return {"recipe_id": recipe_id, "url": self._recipe_url(recipe_id)}

    @staticmethod
    def _validate_recipe_id(recipe_id: str) -> None:
        # The ID is an opaque path segment, never an arbitrary URL or path.
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", recipe_id):
            raise ValueError("Invalid custom recipe ID")

    def _raise_for_status(self, action: str, status: int, text: str) -> NoReturn:
        """Raise for a failed raw request against an authenticated Cookidoo
        endpoint; there a 401 means the session has expired. Never use this
        for the photo upload service (Cloudinary), whose 401 says
        nothing about the Cookidoo session."""
        failure = CookidooHTTPError(action, status, text)
        if status == 401:
            logger.warning("%s", failure)
            raise CookidooAuthException(str(failure))
        raise failure

    async def _delete_orphan(self, recipe_id: str) -> bool:
        """Best-effort removal of the empty recipe left over by a failed PATCH."""
        try:
            await self.api.remove_custom_recipe(recipe_id)
        except Exception:
            logger.warning("Could not delete newly created recipe after failed PATCH")
            return False
        return True

    async def _patch(self, url: str, payload: dict) -> tuple[int, str]:
        async with self._session.patch(
            url, json=payload, headers=self._headers()
        ) as resp:
            return resp.status, await resp.text()

    async def list_custom_recipes(self) -> list[dict]:
        """List custom recipes, normalized to id, name, total_time and url."""
        url = f"{self._base_url}/created-recipes/{self.localization.language}"
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status != 200:
                self._raise_for_status(
                    "Listing custom recipes", resp.status, await resp.text()
                )
            body = await resp.json()
        items = body.get("items") if isinstance(body, dict) else body
        if not isinstance(items, list):
            items = []
        return [self._normalize_custom_recipe(item) for item in items]

    async def get_custom_recipe(self, recipe_id: str) -> dict:
        """Read a custom recipe in the full view, including annotations.

        The plain GET only returns a simplified schema.org view; the vendor
        Accept header switches to the complete document.
        """
        self._validate_recipe_id(recipe_id)
        url = f"{self._base_url}/created-recipes/{self.localization.language}/{recipe_id}"
        headers = self._headers()
        headers["Accept"] = FULL_VIEW_ACCEPT
        async with self._session.get(url, headers=headers) as resp:
            if resp.status != 200:
                self._raise_for_status(
                    "Reading custom recipe (GET)", resp.status, await resp.text()
                )
            # The response content type is the vendor type, not application/json.
            body = await resp.json(content_type=None)
        return _fill_transformation(body)

    async def get_device_recipe(self, recipe_id: str) -> dict:
        """Read the device view of a custom recipe, as the TM7 receives it.

        Used by e2e tests as the oracle that TTS annotations survived the
        upload (Type CustomerAnnotations vs degraded CustomerText).
        """
        self._validate_recipe_id(recipe_id)
        url = (
            f"{self._base_url}/created-recipes/{self.localization.language}"
            f"/device/recipes/{recipe_id}"
        )
        async with self._session.get(url, headers=self._headers()) as resp:
            if resp.status != 200:
                self._raise_for_status(
                    "Reading device recipe (GET)", resp.status, await resp.text()
                )
            return await resp.json(content_type=None)

    async def set_recipe_image(
        self,
        recipe_id: str,
        *,
        image_url: str | None = None,
        image_base64: str | None = None,
    ) -> dict:
        """Set the photo of a custom recipe via the Cloudinary upload flow.

        Three steps: fetch an upload signature from Cookidoo, upload the
        binary to the Vorwerk Cloudinary account, then PATCH the image
        reference onto the recipe. The image-only partial PATCH is verified
        live on cookidoo.de (test_image_roundtrip): the remaining fields
        survive untouched.
        """
        self._validate_recipe_id(recipe_id)
        if image_url is not None:
            raise ValueError("Remote image URLs are disabled; use image_base64")
        if image_base64 is None:
            raise ValueError("Provide image_base64")
        data = _decode_base64_image(image_base64)
        extension, content_type = _detect_image_format(data)
        dimensions = _image_dimensions(data)
        if dimensions and min(dimensions) < MIN_IMAGE_DIMENSION:
            raise ValueError(
                f"Image is {dimensions[0]}x{dimensions[1]} pixels; Cookidoo "
                f"requires at least {MIN_IMAGE_DIMENSION}x{MIN_IMAGE_DIMENSION}"
            )

        timestamp = int(time.time())
        signature = await self._fetch_image_signature(timestamp)
        public_id, image_format = await self._upload_image_to_cloudinary(
            data, extension, content_type, timestamp, signature
        )
        image = f"{public_id}.{image_format}"

        patch_url = (
            f"{self._base_url}/created-recipes/{self.localization.language}/{recipe_id}"
        )
        status, text = await self._patch(
            patch_url, {"image": image, "isImageOwnedByUser": False}
        )
        if status not in (200, 204):
            self._raise_for_status(
                "Setting image on custom recipe (PATCH)", status, text
            )
        return {
            "recipe_id": recipe_id,
            "image": image,
            "image_display_url": (
                f"{IMAGE_DISPLAY_BASE_URL}/{IMAGE_TRANSFORMATION}/{image}"
            ),
        }

    async def _fetch_image_signature(self, timestamp: int) -> str:
        """Fetch the Cloudinary upload signature from Cookidoo."""
        url = (
            f"{self._base_url}/created-recipes/{self.localization.language}"
            f"/image/signature"
        )
        async with self._session.post(
            url,
            json={"source": IMAGE_SOURCE, "timestamp": timestamp},
            headers=self._headers(),
        ) as resp:
            if not 200 <= resp.status < 300:
                self._raise_for_status(
                    "Requesting image upload signature", resp.status, await resp.text()
                )
            body = await resp.json(content_type=None)
        signature = body.get("signature") if isinstance(body, dict) else None
        if not signature:
            raise RuntimeError(
                f"Image signature response contains no signature: {body!r}"
            )
        return signature

    async def _upload_image_to_cloudinary(
        self,
        data: bytes,
        extension: str,
        content_type: str,
        timestamp: int,
        signature: str,
    ) -> tuple[str, str]:
        """Upload the image binary to the Vorwerk Cloudinary account."""
        form = aiohttp.FormData()
        form.add_field(
            "file",
            data,
            filename=f"recipe-image.{extension}",
            content_type=content_type,
        )
        form.add_field("api_key", CLOUDINARY_API_KEY)
        form.add_field("timestamp", str(timestamp))
        form.add_field("source", IMAGE_SOURCE)
        form.add_field("upload_preset", CLOUDINARY_UPLOAD_PRESET)
        form.add_field("signature", signature)
        async with self._session.post(CLOUDINARY_UPLOAD_URL, data=form) as resp:
            if not 200 <= resp.status < 300:
                # Not a Cookidoo endpoint: a 401 from Cloudinary is no
                # Cookidoo session expiry and must not trigger a re-login.
                snippet = await _read_error_snippet(resp)
                raise RuntimeError(
                    f"Uploading image to Cloudinary failed "
                    f"with status {resp.status}: {snippet}"
                )
            body = await resp.json(content_type=None)
        public_id = body.get("public_id")
        image_format = body.get("format")
        if not public_id or not image_format:
            raise RuntimeError(
                f"Cloudinary response misses public_id or format: {body!r}"
            )
        return public_id, image_format

    def _normalize_custom_recipe(self, item: dict) -> dict:
        recipe_id = item.get("recipeId") or item.get("id")
        content = item.get("recipeContent") or {}
        return {
            "id": recipe_id,
            "name": content.get("name") or item.get("name"),
            "total_time": _parse_total_time(content.get("totalTime")),
            "url": self._recipe_url(recipe_id) if recipe_id else None,
        }

    def _recipe_url(self, recipe_id: str) -> str:
        """Web URL of a custom recipe, e.g. https://cookidoo.de/created-recipes/de-DE/{id}."""
        return f"{self._base_url}/created-recipes/{self.localization.language}/{recipe_id}"
