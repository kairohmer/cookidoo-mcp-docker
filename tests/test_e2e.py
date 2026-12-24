"""End-to-end tests against the real Cookidoo API.

These tests need real credentials in .env (COOKIDOO_EMAIL, COOKIDOO_PASSWORD)
and talk to the live Cookidoo backend. Without credentials the whole module
is skipped. Run with: uv run pytest tests/test_e2e.py -q
"""

import asyncio
import base64
import os
import struct
import uuid
import zlib

import pytest
from dotenv import load_dotenv


def _make_test_png(width: int = 100, height: int = 100) -> bytes:
    """Build a solid-color RGB PNG without extra dependencies.

    Cloudinary rejects uploads below 80x80 pixels ("The minimum pixel
    resolution for aws_rek moderation is 80 pixels in each dimension"),
    so a 1x1 fixture PNG is not enough for the live upload flow.
    """

    def chunk(chunk_type: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + chunk_type
            + data
            + struct.pack(">I", zlib.crc32(chunk_type + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    scanlines = b"".join(b"\x00" + b"\xc8\x50\x28" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )


TEST_PNG_BASE64 = base64.b64encode(_make_test_png()).decode()

load_dotenv()

HAS_CREDENTIALS = bool(os.getenv("COOKIDOO_EMAIL")) and bool(os.getenv("COOKIDOO_PASSWORD"))

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not HAS_CREDENTIALS,
        reason="COOKIDOO_EMAIL and COOKIDOO_PASSWORD must be set in .env",
    ),
]

@pytest.fixture(autouse=True)
async def pace_cookidoo_requests():
    """Pause after every e2e test to stay under the Cookidoo rate limit.

    Each test issues several live requests back to back; the backend was
    observed to allow roughly 10 requests per minute (see
    docs/plan-recipe-images.md), so the module must not run tests
    back to back.
    """
    yield
    await asyncio.sleep(30)


TEST_RECIPE = {
    "name": "",  # filled per test run with a unique suffix
    "ingredients": [
        {"name": "Zwiebel", "quantity": "1", "unit": "Stueck"},
        {"name": "Wasser", "quantity": "500", "unit": "g"},
    ],
    "steps": [
        {
            "text": "Die Zwiebel halbieren und in den Mixtopf geben.",
            "time_seconds": 5,
            "speed": 5,
        },
        {"text": "Das Wasser zugeben und alles verruehren."},
    ],
    "servings": 2,
    "prep_time_minutes": 5,
    "total_time_minutes": 10,
}


async def test_login_smoke():
    """Log in with the configured locale and print what Cookidoo resolves.

    Prints the resolved localization so the open DE-vs-AT locale question
    can be answered from the test output (run pytest with -s).
    """
    from cookidoo_mcp.config import load_settings
    from cookidoo_mcp.cookidoo_client import CookidooClient

    settings = load_settings()
    client = CookidooClient(
        email=settings.email,
        password=settings.password,
        country=settings.country,
        language=settings.language,
    )
    try:
        await asyncio.wait_for(client.ensure_login(), timeout=30)

        localization = client.localization
        print(
            f"Resolved localization: country={localization.country_code} "
            f"language={localization.language} url={localization.url}"
        )

        # cookidoo-api 0.17.2 authenticates via session cookies, not tokens.
        assert client.api._logged_in is True
        assert len(client._session.cookie_jar) > 0
    finally:
        await client.close()


async def test_upload_roundtrip():
    """Upload a test recipe via the MCP server, verify it, always delete it."""
    from fastmcp import Client

    # Imported here so collection works even before the server module lands.
    from cookidoo_mcp import server

    recipe = dict(TEST_RECIPE)
    recipe["name"] = f"MCP E2E Test {uuid.uuid4().hex[:8]}"

    async def roundtrip():
        async with Client(server.mcp) as client:
            upload = await client.call_tool("upload_recipe", recipe)
            recipe_id = upload.data["recipe_id"]
            try:
                listing = await client.call_tool("list_custom_recipes", {})
                assert any(
                    entry["id"] == recipe_id and entry["name"] == recipe["name"]
                    for entry in listing.data
                ), f"uploaded recipe {recipe_id} not found in list_custom_recipes"

                details = await client.call_tool(
                    "get_custom_recipe", {"recipe_id": recipe_id}
                )
                assert recipe["name"] in str(details.data)
                edited = dict(recipe)
                edited["name"] += " edited"
                edited.setdefault("hints", [])
                result = await client.call_tool(
                    "update_recipe", {"recipe_id": recipe_id, **edited}
                )
                assert result.data["recipe_id"] == recipe_id
                updated = await client.call_tool(
                    "get_custom_recipe", {"recipe_id": recipe_id}
                )
                assert edited["name"] in str(updated.data)
            finally:
                await (await server.get_client()).api.remove_custom_recipe(recipe_id)

    await asyncio.wait_for(roundtrip(), timeout=120)


async def test_image_roundtrip():
    """Set an image on a fresh test recipe and read it back via the full view.

    Also proves live that the partial PATCH (image only) works on cookidoo.de,
    see docs/plan-recipe-images.md.
    """
    from fastmcp import Client

    from cookidoo_mcp import server

    recipe = dict(TEST_RECIPE)
    recipe["name"] = f"MCP E2E Bild {uuid.uuid4().hex[:8]}"

    async def roundtrip():
        async with Client(server.mcp) as client:
            upload = await client.call_tool("upload_recipe", recipe)
            recipe_id = upload.data["recipe_id"]
            try:
                result = await client.call_tool(
                    "set_recipe_image",
                    {"recipe_id": recipe_id, "image_base64": TEST_PNG_BASE64},
                )
                image = result.data["image"]
                assert image.startswith("prod/img/customer-recipe/")
                # Cloudinary transcodes uploads server-side (the signed
                # preset turned a png upload into jpg live), so only a
                # known image extension can be required here.
                assert image.rsplit(".", 1)[-1] in ("jpg", "jpeg", "png")
                assert "t_web_rdp_recipe_584x480" in result.data["image_display_url"]

                # Give the backend a moment before reading the recipe back.
                await asyncio.sleep(3)
                details = await client.call_tool(
                    "get_custom_recipe", {"recipe_id": recipe_id}
                )
                # The random Cloudinary id must appear in the read-back document.
                cloudinary_id = image.rsplit("/", 1)[-1].split(".")[0]
                assert cloudinary_id in str(details.data), (
                    f"image {image} not found in full view of {recipe_id}"
                )
                # The partial PATCH must leave the rest of the document
                # untouched; a silent full-document replace would wipe
                # name, ingredients and steps while the image assert above
                # still passes (docs/plan-recipe-images.md, Nebenfund 3).
                assert recipe["name"] in str(details.data), (
                    f"name missing after image PATCH on {recipe_id}"
                )
                assert "Die Zwiebel halbieren" in str(details.data), (
                    f"step text missing after image PATCH on {recipe_id}"
                )
                assert "Wasser" in str(details.data), (
                    f"ingredient missing after image PATCH on {recipe_id}"
                )
            finally:
                await (await server.get_client()).api.remove_custom_recipe(recipe_id)

    await asyncio.wait_for(roundtrip(), timeout=180)


async def test_device_view_shows_customer_annotations():
    """The device view is the oracle that TTS annotations survive the upload.

    A step with time, temperature and speed must arrive at the TM7 as a
    guided step (Type CustomerAnnotations), not as degraded plain text
    (Type CustomerText).
    """
    from fastmcp import Client

    from cookidoo_mcp import server

    recipe = {
        "name": f"MCP E2E Annotation {uuid.uuid4().hex[:8]}",
        "ingredients": [{"name": "Wasser", "quantity": "500", "unit": "g"}],
        "steps": [
            {
                "text": "Das Wasser erhitzen.",
                "time_seconds": 180,
                "temperature": 100,
                "speed": 2,
            }
        ],
        "servings": 2,
        "prep_time_minutes": 5,
        "total_time_minutes": 10,
    }

    async def roundtrip():
        async with Client(server.mcp) as client:
            upload = await client.call_tool("upload_recipe", recipe)
            recipe_id = upload.data["recipe_id"]
            try:
                # Give the backend a moment before reading the device view.
                await asyncio.sleep(3)
                cookidoo = await server.get_client()
                device = await cookidoo.get_device_recipe(recipe_id)
                prompts = device.get("PromptDetails", {}).get("Prompts", [])
                types = [prompt.get("Type") for prompt in prompts]
                assert "CustomerAnnotations" in types, (
                    f"no guided step in device view of {recipe_id}, "
                    f"prompt types: {types}, keys: {sorted(device)}"
                )
            finally:
                await (await server.get_client()).api.remove_custom_recipe(recipe_id)

    await asyncio.wait_for(roundtrip(), timeout=180)
