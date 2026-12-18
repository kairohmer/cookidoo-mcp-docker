"""Tests for the Cookidoo access layer (CookidooClient).

The real login flow is not tested here (covered by e2e tests). The client is
constructed with stub objects for api, session and localization, and the raw
HTTP calls are intercepted with aioresponses.
"""

import asyncio
import base64
import struct
import textwrap
from types import SimpleNamespace

import aiohttp
import pytest
from aioresponses import aioresponses
from cookidoo_api import CookidooAuthException
from yarl import URL

from cookidoo_mcp.cookidoo_client import CookidooClient, CookidooHTTPError

BASE = "https://cookidoo.de"
LANG = "de-DE"
LOCALIZATION_URL = f"{BASE}/foundation/{LANG}"
CREATED_RECIPES_URL = f"{BASE}/created-recipes/{LANG}"
SIGNATURE_URL = f"{CREATED_RECIPES_URL}/image/signature"
CLOUDINARY_URL = "https://api-eu.cloudinary.com/v1_1/vorwerk-users-gc/image/upload"

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"fake-jpeg-body"
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def png_with_size(width: int, height: int) -> bytes:
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"rest"


def jpeg_with_size(width: int, height: int) -> bytes:
    sof0 = b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", height, width)
    return b"\xff\xd8" + sof0 + b"\x00" * 32


class _CompatClientResponse(aiohttp.ClientResponse):
    """Shim: aioresponses 0.7.9 omits stream_writer required by aiohttp >= 3.14."""

    def __init__(self, method, url, **kwargs):
        kwargs.setdefault("stream_writer", SimpleNamespace(output_size=0))
        super().__init__(method, url, **kwargs)


COMPAT = {"response_class": _CompatClientResponse}


@pytest.fixture
def no_sleep(monkeypatch):
    """Replace asyncio.sleep in the client module with an instant no-op."""

    async def instant_sleep(_seconds):
        return None

    monkeypatch.setattr("cookidoo_mcp.cookidoo_client.asyncio.sleep", instant_sleep)


class _StubApi:
    """Minimal stub of the cookidoo-api surface used by the raw HTTP layer."""

    def __init__(self) -> None:
        self.auth_data = SimpleNamespace(access_token="token-123")
        self.removed: list[str] = []

    async def remove_custom_recipe(self, recipe_id: str) -> None:
        self.removed.append(recipe_id)


@pytest.fixture
async def client():
    """A CookidooClient with injected stubs, no real login."""
    c = CookidooClient("user@example.com", "secret")
    c.localization = SimpleNamespace(
        country_code="de", language=LANG, url=LOCALIZATION_URL
    )
    c._session = aiohttp.ClientSession()
    c._api = _StubApi()
    yield c
    await c.close()


def _request_kwargs(mock, method, url):
    """Return the list of kwargs of all recorded calls for method and url."""
    return [call.kwargs for call in mock.requests[(method, URL(url))]]


def _form_fields(form: aiohttp.FormData) -> dict:
    """Flatten aiohttp.FormData to name -> (type_options, headers, value)."""
    return {
        options["name"]: (options, headers, value)
        for options, headers, value in form._fields
    }


@pytest.fixture
def frozen_time(monkeypatch):
    """Pin time.time inside the client module to a known value."""
    monkeypatch.setattr(
        "cookidoo_mcp.cookidoo_client.time", SimpleNamespace(time=lambda: 1700000000)
    )
    return 1700000000


async def test_create_custom_recipe_happy_path(client, no_sleep):
    payload = {
        "name": "Testrezept", "ingredients": [{"type": "INGREDIENT", "text": "500 g Wasser"}],
        "instructions": [{"type": "STEP", "text": "Wasser rühren. 5 Sek./Stufe 2",
                          "annotations": [{"type": "TTS", "position": {"offset": 14, "length": 14},
                                           "data": {"time": 5, "speed": "2"}}]}],
        "tools": ["TM7"], "yield": {"value": 2, "unitText": "portion"},
        "prepTime": 300, "totalTime": 600, "cookTime": 300,
        "hints": "Test", "image": None, "workStatus": "PRIVATE",
        "recipeMetadata": {"requiresAnnotationsCheck": False},
    }
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-1"}, **COMPAT)
        for _ in range(6):
            m.patch(f"{CREATED_RECIPES_URL}/r-1", status=204, **COMPAT)

        result = await client.create_custom_recipe("Testrezept", payload)

        post_kwargs = _request_kwargs(m, "POST", CREATED_RECIPES_URL)[0]
        assert post_kwargs["json"] == {"recipeName": "Testrezept"}
        assert post_kwargs["headers"]["Authorization"] == "Bearer token-123"
        assert post_kwargs["headers"]["Accept"] == "application/json"

        requests = _request_kwargs(m, "PATCH", f"{CREATED_RECIPES_URL}/r-1")
        assert [r["json"] for r in requests] == [
            {"ingredients": payload["ingredients"]},
            {"instructions": payload["instructions"]},
            {"tools": payload["tools"]},
            {"yield": payload["yield"]},
            {"prepTime": 300, "totalTime": 600, "cookTime": 300},
            {"hints": "Test"},
        ]
        assert all(r["headers"]["Authorization"] == "Bearer token-123" for r in requests)
        assert client._api.removed == []

    assert result == {
        "recipe_id": "r-1",
        "url": f"{CREATED_RECIPES_URL}/r-1",
    }


async def test_create_accepts_201_created(client, no_sleep):
    with aioresponses() as m:
        m.post(
            CREATED_RECIPES_URL, status=201, payload={"recipeId": "r-4"}, **COMPAT
        )
        m.patch(f"{CREATED_RECIPES_URL}/r-4", status=204, **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-4", status=204, **COMPAT)

        result = await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})

    assert result["recipe_id"] == "r-4"


async def test_create_raises_auth_exception_on_401(client, no_sleep):
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, status=401, body="expired", **COMPAT)

        with pytest.raises(CookidooAuthException):
            await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})


async def test_create_retries_patch_once_then_succeeds(client, no_sleep):
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-2"}, **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-2", status=500, **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-2", status=200, **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-2", status=200, **COMPAT)

        result = await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})

        assert len(_request_kwargs(m, "PATCH", f"{CREATED_RECIPES_URL}/r-2")) == 3
    assert result["recipe_id"] == "r-2"


async def test_create_raises_when_retry_exhausted(client, no_sleep):
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-3"}, **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-3", status=500, body="server error", **COMPAT)
        m.patch(f"{CREATED_RECIPES_URL}/r-3", status=500, body="server error", **COMPAT)

        with pytest.raises(RuntimeError) as excinfo:
            await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})

    assert "500" in str(excinfo.value)
    assert "server error" in str(excinfo.value)
    # The empty recipe created by the POST must not be left orphaned.
    assert client._api.removed == ["r-3"]


async def test_create_reports_post_failure_without_exposing_body(client, no_sleep):
    with aioresponses() as m:
        m.post(
            CREATED_RECIPES_URL, status=403,
            payload={"message": "forbidden user@example.com secret-cookie"},
            **COMPAT,
        )
        with pytest.raises(CookidooHTTPError) as exc:
            await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})
    message = str(exc.value)
    assert "Creating custom recipe (POST)" in message
    assert "403" in message and "forbidden" in message
    assert "user@example.com" not in message and "secret-cookie" not in message
    assert client._api.removed == []


async def test_create_reports_patch_validation_and_cleans_up_without_retry(
    client, no_sleep, caplog,
):
    url = f"{CREATED_RECIPES_URL}/private-recipe-id"
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "private-recipe-id"}, **COMPAT)
        m.patch(url, status=204, **COMPAT)
        m.patch(
            url, status=422,
            payload={"message": "invalid instructions[0].annotations secret-recipe-text"},
            **COMPAT,
        )
        with pytest.raises(CookidooHTTPError) as exc:
            await client.create_custom_recipe("X", {"ingredients": [], "instructions": []})
        assert len(_request_kwargs(m, "PATCH", url)) == 2
    message = str(exc.value)
    assert "Writing new recipe (PATCH) [instructions]" in message
    assert "422" in message and "instructions,annotations" in message
    assert "invalid" in message and "body=json" in message
    assert "cleanup=completed" in caplog.text
    for secret in ("secret-recipe-text", "private-recipe-id"):
        assert secret not in message and secret not in caplog.text
    assert client._api.removed == ["private-recipe-id"]


async def test_diagnostic_probe_stops_at_first_success_and_cleans_up(client, no_sleep):
    from cookidoo_mcp.diagnose_upload import probe

    url = f"{CREATED_RECIPES_URL}/r-probe"
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-probe"}, **COMPAT)
        m.patch(url, status=400, payload={"message": "private text"}, **COMPAT)
        m.patch(url, status=204, **COMPAT)
        report = await probe(client, "TM7")
        requests = _request_kwargs(m, "PATCH", url)
        assert len(requests) == 2
        assert requests[0]["json"]["cookTime"] == 300
        assert "missedUsages" not in requests[0]["json"]["instructions"][0]
        assert "cookTime" not in requests[1]["json"]
    assert report["PATCH_full"] == 400
    assert report["PATCH_minimal"] == 204
    assert report["cleanup"] == "completed"
    assert "private text" not in str(report)
    assert client._api.removed == ["r-probe"]


async def test_diagnostic_probe_stops_on_non_validation_error(client, no_sleep):
    from cookidoo_mcp.diagnose_upload import probe

    url = f"{CREATED_RECIPES_URL}/r-probe"
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-probe"}, **COMPAT)
        m.patch(url, status=429, **COMPAT)
        report = await probe(client, "TM7")
        assert len(_request_kwargs(m, "PATCH", url)) == 1
    assert report["PATCH_full"] == 429
    assert report["cleanup"] == "completed"
    assert client._api.removed == ["r-probe"]


async def test_split_probe_verifies_stored_content_and_tts(client, no_sleep):
    from cookidoo_mcp.diagnose_upload import probe_split

    url = f"{CREATED_RECIPES_URL}/r-probe"
    with aioresponses() as m:
        m.post(CREATED_RECIPES_URL, payload={"recipeId": "r-probe"}, **COMPAT)
        for _ in range(6):
            m.patch(url, status=200, **COMPAT)
        m.get(url, payload={"recipeContent": {
            "ingredients": [{"text": "500 g Wasser"}],
            "instructions": [
                {"text": "Das Wasser in den Mixtopf geben.", "annotations": [{
                    "type": "INGREDIENT", "data": {"description": {
                        "text": "500 g Wasser", "annotations": [{
                            "type": "VOLUME",
                            "data": {"amount": 500, "unit": "gram", "unitText": "g"},
                            "position": {"offset": 0, "length": 5},
                        }],
                    }},
                }]},
                {"text": "Das Wasser verrühren. 5 Sek./Stufe 2", "annotations": [
                    {"type": "TTS", "data": {"time": 5, "speed": "2"}},
                ]},
            ],
            "hints": "Diagnosehinweis",
        }}, **COMPAT)
        report = await probe_split(client, "TM7")
    assert report["upload"] == "completed"
    assert report["readback_ingredient"] == "found"
    assert report["readback_manual_step"] == "found"
    assert report["readback_hint"] == "found"
    assert report["readback_TTS"] == "found"
    assert report["readback_VOLUME"] == "found"
    assert report["cleanup"] == "completed"
    assert client._api.removed == ["r-probe"]


async def test_list_custom_recipes_normalizes_entries(client):
    body = {
        "items": [
            {
                "recipeId": "r-9",
                "recipeContent": {"name": "Gulasch", "totalTime": 5400},
            },
            {"recipeContent": {"totalTime": "PT30M"}},
            {},
        ]
    }
    with aioresponses() as m:
        m.get(CREATED_RECIPES_URL, payload=body, **COMPAT)

        recipes = await client.list_custom_recipes()

        get_kwargs = _request_kwargs(m, "GET", CREATED_RECIPES_URL)[0]
        assert get_kwargs["headers"]["Authorization"] == "Bearer token-123"

    assert recipes == [
        {
            "id": "r-9",
            "name": "Gulasch",
            "total_time": 5400,
            "url": f"{CREATED_RECIPES_URL}/r-9",
        },
        {"id": None, "name": None, "total_time": 1800, "url": None},
        {"id": None, "name": None, "total_time": None, "url": None},
    ]


async def test_api_property_requires_login():
    c = CookidooClient("user@example.com", "secret")
    with pytest.raises(RuntimeError):
        _ = c.api


async def test_ensure_login_logs_in_only_once(monkeypatch):
    c = CookidooClient("user@example.com", "secret")
    calls = 0

    async def fake_login():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        c._api = SimpleNamespace()

    monkeypatch.setattr(c, "login", fake_login)
    await asyncio.gather(c.ensure_login(), c.ensure_login(), c.ensure_login())
    assert calls == 1


async def test_invalidate_forces_fresh_login(monkeypatch):
    c = CookidooClient("user@example.com", "secret")
    calls = 0

    async def fake_login():
        nonlocal calls
        calls += 1
        c._api = SimpleNamespace()

    monkeypatch.setattr(c, "login", fake_login)
    await c.ensure_login()
    await c.invalidate()
    await c.ensure_login()
    assert calls == 2


async def test_set_recipe_image_base64_happy_path(client, frozen_time):
    image_base64 = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()
    with aioresponses() as m:
        m.post(SIGNATURE_URL, payload={"signature": "sig-1"}, **COMPAT)
        m.post(
            CLOUDINARY_URL,
            payload={"public_id": "prod/img/customer-recipe/abc", "format": "png"},
            **COMPAT,
        )
        m.patch(f"{CREATED_RECIPES_URL}/r-1", status=200, **COMPAT)

        result = await client.set_recipe_image("r-1", image_base64=image_base64)

        sig_kwargs = _request_kwargs(m, "POST", SIGNATURE_URL)[0]
        assert sig_kwargs["json"] == {"source": "uw", "timestamp": frozen_time}
        assert sig_kwargs["headers"]["Authorization"] == "Bearer token-123"

        fields = _form_fields(_request_kwargs(m, "POST", CLOUDINARY_URL)[0]["data"])
        file_options, file_headers, file_value = fields["file"]
        assert file_value == PNG_BYTES
        assert file_options["filename"] == "recipe-image.png"
        assert file_headers["Content-Type"] == "image/png"
        assert fields["api_key"][2] == "993585863591145"
        assert fields["timestamp"][2] == str(frozen_time)
        assert fields["source"][2] == "uw"
        assert fields["upload_preset"][2] == "prod-customer-recipe-signed"
        assert fields["signature"][2] == "sig-1"

        patch_kwargs = _request_kwargs(m, "PATCH", f"{CREATED_RECIPES_URL}/r-1")[0]
        assert patch_kwargs["json"] == {
            "image": "prod/img/customer-recipe/abc.png",
            "isImageOwnedByUser": False,
        }
        assert patch_kwargs["headers"]["Authorization"] == "Bearer token-123"

    assert result == {
        "recipe_id": "r-1",
        "image": "prod/img/customer-recipe/abc.png",
        "image_display_url": (
            "https://ugc.assets.tmecosys.com/image/upload/"
            "t_web_rdp_recipe_584x480/prod/img/customer-recipe/abc.png"
        ),
    }


async def test_cloudinary_401_is_not_a_cookidoo_auth_error(client, frozen_time):
    image_base64 = base64.b64encode(PNG_BYTES).decode()
    with aioresponses() as m:
        m.post(SIGNATURE_URL, payload={"signature": "sig-4"}, **COMPAT)
        m.post(CLOUDINARY_URL, status=401, body="bad api key", **COMPAT)
        with pytest.raises(RuntimeError) as excinfo:
            await client.set_recipe_image("r-1", image_base64=image_base64)
    assert "401" in str(excinfo.value)
    assert not isinstance(excinfo.value, CookidooAuthException)


async def test_set_recipe_image_rejects_too_small_png(client):
    # Cloudinary rejects anything below 80x80 (aws_rek moderation); fail
    # fast with a clear message before any network request is made.
    image_base64 = base64.b64encode(png_with_size(79, 200)).decode()
    with pytest.raises(ValueError, match="80x80"):
        await client.set_recipe_image("r-1", image_base64=image_base64)


async def test_set_recipe_image_rejects_too_small_jpeg(client):
    image_base64 = base64.b64encode(jpeg_with_size(60, 60)).decode()
    with pytest.raises(ValueError, match="80x80"):
        await client.set_recipe_image("r-1", image_base64=image_base64)


def test_image_dimensions_parses_headers_best_effort():
    from cookidoo_mcp.cookidoo_client import _image_dimensions

    assert _image_dimensions(png_with_size(100, 50)) == (100, 50)
    assert _image_dimensions(jpeg_with_size(200, 120)) == (200, 120)
    # Unparseable headers must not block the upload; Cloudinary decides.
    assert _image_dimensions(PNG_BYTES) is None
    assert _image_dimensions(JPEG_BYTES) is None


async def test_set_recipe_image_rejects_oversized_base64(client):
    big = base64.b64encode(b"\x89PNG" + b"\x00" * MAX_IMAGE_BYTES).decode()
    with pytest.raises(ValueError, match="maximum"):
        await client.set_recipe_image("r-1", image_base64=big)


async def test_oversized_base64_is_rejected_before_decoding(client, monkeypatch):
    # The size guard must fire before the payload is copied and decoded,
    # otherwise an oversized request still allocates hundreds of megabytes.
    def fail_decode(*_args, **_kwargs):
        raise AssertionError("b64decode must not run for oversized payloads")

    monkeypatch.setattr(base64, "b64decode", fail_decode)
    payload = "A" * (MAX_IMAGE_BYTES * 3 // 2 + 1)
    with pytest.raises(ValueError, match="maximum"):
        await client.set_recipe_image("r-1", image_base64=payload)


async def test_set_recipe_image_accepts_wrapped_base64(client, frozen_time):
    # LLM clients tend to wrap long base64 strings in newlines; the decoder
    # must tolerate embedded whitespace.
    wrapped = "\n".join(textwrap.wrap(base64.b64encode(PNG_BYTES).decode(), 8))
    with aioresponses() as m:
        m.post(SIGNATURE_URL, payload={"signature": "sig-6"}, **COMPAT)
        m.post(
            CLOUDINARY_URL,
            payload={"public_id": "prod/img/customer-recipe/wrap", "format": "png"},
            **COMPAT,
        )
        m.patch(f"{CREATED_RECIPES_URL}/r-1", status=200, **COMPAT)

        result = await client.set_recipe_image("r-1", image_base64=wrapped)

        fields = _form_fields(_request_kwargs(m, "POST", CLOUDINARY_URL)[0]["data"])
        assert fields["file"][2] == PNG_BYTES
    assert result["image"] == "prod/img/customer-recipe/wrap.png"


async def test_set_recipe_image_rejects_invalid_base64(client):
    with pytest.raises(ValueError, match="base64"):
        await client.set_recipe_image("r-1", image_base64="definitely!!not$$base64")


async def test_set_recipe_image_rejects_unknown_format(client):
    gif = base64.b64encode(b"GIF89a" + b"\x00" * 16).decode()
    with pytest.raises(ValueError, match="JPEG"):
        await client.set_recipe_image("r-1", image_base64=gif)


async def test_set_recipe_image_fails_without_signature(client, frozen_time):
    image_base64 = base64.b64encode(PNG_BYTES).decode()
    with aioresponses() as m:
        m.post(SIGNATURE_URL, payload={"unexpected": True}, **COMPAT)
        with pytest.raises(RuntimeError, match="signature"):
            await client.set_recipe_image("r-1", image_base64=image_base64)


async def test_set_recipe_image_cloudinary_error(client, frozen_time):
    image_base64 = base64.b64encode(PNG_BYTES).decode()
    with aioresponses() as m:
        m.post(SIGNATURE_URL, payload={"signature": "sig-3"}, **COMPAT)
        m.post(CLOUDINARY_URL, status=400, body="Invalid Signature", **COMPAT)
        with pytest.raises(RuntimeError, match="Invalid Signature"):
            await client.set_recipe_image("r-1", image_base64=image_base64)


async def test_get_custom_recipe_uses_full_view_and_fills_transformation(client):
    body = {
        "recipeId": "r-7",
        "recipeContent": {
            "name": "Gulasch",
            "instructions": [
                {"text": "Ruehren.", "annotations": [{"type": "TTS", "data": {}}]}
            ],
        },
        "image": (
            "https://ugc.assets.tmecosys.com/image/upload/{transformation}"
            "/prod/img/customer-recipe/x.jpg"
        ),
        "descriptiveAssets": [
            {
                "square": (
                    "https://ugc.assets.tmecosys.com/image/upload/{transformation}"
                    "/prod/img/customer-recipe/x.jpg"
                )
            }
        ],
    }
    with aioresponses() as m:
        m.get(f"{CREATED_RECIPES_URL}/r-7", payload=body, **COMPAT)

        result = await client.get_custom_recipe("r-7")

        get_kwargs = _request_kwargs(m, "GET", f"{CREATED_RECIPES_URL}/r-7")[0]
        assert (
            get_kwargs["headers"]["Accept"]
            == "application/vnd.vorwerk.customer-recipe.full+json"
        )
        assert get_kwargs["headers"]["Authorization"] == "Bearer token-123"

    expected_url = (
        "https://ugc.assets.tmecosys.com/image/upload/t_web_rdp_recipe_584x480"
        "/prod/img/customer-recipe/x.jpg"
    )
    assert result["image"] == expected_url
    assert result["descriptiveAssets"][0]["square"] == expected_url
    # Annotations from the full view stay untouched.
    assert result["recipeContent"]["instructions"][0]["annotations"][0]["type"] == "TTS"


async def test_get_device_recipe_returns_raw_dict(client):
    body = {"PromptDetails": {"Prompts": [{"Type": "CustomerAnnotations"}]}}
    device_url = f"{CREATED_RECIPES_URL}/device/recipes/r-8"
    with aioresponses() as m:
        m.get(device_url, payload=body, **COMPAT)

        result = await client.get_device_recipe("r-8")

        get_kwargs = _request_kwargs(m, "GET", device_url)[0]
        assert get_kwargs["headers"]["Authorization"] == "Bearer token-123"

    assert result == body


async def test_image_url_blocked_without_network(client):
    with aioresponses() as m:
        with pytest.raises(ValueError, match="disabled"):
            await client.set_recipe_image("r-1", image_url="https://example.com/a.jpg")
        assert not m.requests


async def test_image_base64_required(client):
    with pytest.raises(ValueError, match="image_base64"):
        await client.set_recipe_image("r-1")


async def test_update_recipe_omits_image_visibility_and_metadata(client):
    url = f"{CREATED_RECIPES_URL}/r-1"
    with aioresponses() as m:
        m.patch(url, status=204, **COMPAT)
        result = await client.update_custom_recipe("r-1", {
            "name": "New", "ingredients": [], "instructions": [],
            "prepTime": 300, "cookTime": 300, "totalTime": 600,
            "image": None, "isImageOwnedByUser": False,
            "workStatus": "PRIVATE", "recipeMetadata": {},
        })
        assert _request_kwargs(m, "PATCH", url)[0]["json"] == {
            "name": "New", "ingredients": [], "instructions": [],
            "prepTime": 300, "cookTime": 300, "totalTime": 600,
        }
    assert result["recipe_id"] == "r-1"


async def test_update_recipe_error_does_not_create_or_delete(client):
    url = f"{CREATED_RECIPES_URL}/r-1"
    with aioresponses() as m:
        m.patch(url, status=400, body="invalid", **COMPAT)
        with pytest.raises(RuntimeError, match="400"):
            await client.update_custom_recipe("r-1", {"name": "New"})
        assert len(m.requests) == 1


@pytest.mark.parametrize("recipe_id", ["", "../bad", "a/b", "a?b", "a#b"])
async def test_invalid_recipe_id_rejected(client, recipe_id):
    with aioresponses() as m:
        with pytest.raises(ValueError, match="Invalid"):
            await client.update_custom_recipe(recipe_id, {"name": "New"})
        assert not m.requests
