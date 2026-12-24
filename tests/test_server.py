"""Integration tests for the Cookidoo MCP server via the in-memory client."""

from copy import deepcopy

import pytest
from cookidoo_api import CookidooAuthException, CookidooException
from fastmcp import Client
from fastmcp.exceptions import ToolError

from cookidoo_mcp import server
from cookidoo_mcp.cookidoo_client import CookidooHTTPError
from cookidoo_mcp.guidance import RECIPE_GUIDE
from cookidoo_mcp.models import Recipe
from cookidoo_mcp.recipe_update import comparable
from cookidoo_mcp.server import mcp, set_client


class FakeApi:
    """Stub of the cookidoo-api surface used by the server, recording calls."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.fail = False
        self.fail_auth_once = False

    async def remove_custom_recipe(self, custom_recipe_id: str) -> None:
        if self.fail:
            raise CookidooException("backend unavailable")
        if self.fail_auth_once:
            self.fail_auth_once = False
            raise CookidooAuthException("session expired")
        self.calls.append(("remove_custom_recipe", custom_recipe_id))

    async def add_additional_items(
        self, additional_item_names: list[str]
    ) -> list[dict]:
        self.calls.append(("add_additional_items", additional_item_names))
        return [
            {"id": f"item-{index}", "name": name, "is_owned": False}
            for index, name in enumerate(additional_item_names)
        ]


class FakeCookidooClient:
    """Server-side fake replacing CookidooClient in the tools."""

    def __init__(self) -> None:
        self.api = FakeApi()
        self.created: list[tuple[str, dict]] = []
        self.updated: list[tuple[str, dict]] = []
        self.closed = False
        self.invalidated = False
        self.image_calls: list[tuple] = []
        self.image_fail: Exception | None = None
        self.full_view_calls: list[str] = []
        self.recipe_content = {"name": "Tomatensuppe"}
        self.revision = 0

    def recipe_url(self, recipe_id: str) -> str:
        return f"https://cookidoo.de/{recipe_id}"

    async def ensure_login(self) -> None:
        pass

    async def close(self) -> None:
        self.closed = True

    async def invalidate(self) -> None:
        self.invalidated = True

    async def create_custom_recipe(self, name: str, payload: dict) -> dict:
        self.created.append((name, payload))
        return {
            "recipe_id": "r-1",
            "url": "https://cookidoo.de/created-recipes/de-DE/r-1",
        }

    async def update_custom_recipe(self, recipe_id: str, payload: dict) -> dict:
        self.updated.append((recipe_id, deepcopy(payload)))
        self.recipe_content.update(
            {key: deepcopy(comparable(key, value)) for key, value in payload.items()}
        )
        self.revision += 1
        return {"recipe_id": recipe_id, "url": self.recipe_url(recipe_id)}

    async def list_custom_recipes(self) -> list[dict]:
        if self.api.fail_auth_once:
            self.api.fail_auth_once = False
            raise CookidooAuthException("session expired")
        if self.api.fail:
            raise CookidooException("sensitive backend details")
        return [
            {
                "id": "r-1",
                "name": "Tomatensuppe",
                "total_time": 3600,
                "url": "https://cookidoo.de/created-recipes/de-DE/r-1",
            }
        ]

    async def get_custom_recipe(self, recipe_id: str) -> dict:
        self.full_view_calls.append(recipe_id)
        return {
            "recipeId": recipe_id, "workStatus": "PRIVATE", "modifiedAt": str(self.revision),
            "recipeContent": deepcopy(self.recipe_content),
        }

    async def set_recipe_image(
        self,
        recipe_id: str,
        *,
        image_url: str | None = None,
        image_base64: str | None = None,
    ) -> dict:
        if self.image_fail is not None:
            raise self.image_fail
        self.image_calls.append((recipe_id, image_url, image_base64))
        return {
            "recipe_id": recipe_id,
            "image": "prod/img/customer-recipe/abc.jpg",
            "image_display_url": (
                "https://ugc.assets.tmecosys.com/image/upload/"
                "t_web_rdp_recipe_584x480/prod/img/customer-recipe/abc.jpg"
            ),
        }


def install_fake() -> FakeCookidooClient:
    fake = FakeCookidooClient()
    set_client(fake)
    return fake


@pytest.fixture(autouse=True)
def _reset_client():
    """Never leak the fake client into other test modules."""
    yield
    set_client(None)


async def test_upload_recipe_builds_patch_payload(monkeypatch):
    monkeypatch.setenv("THERMOMIX_MODEL", "TM7")
    fake = install_fake()
    async with Client(mcp) as client:
        result = await client.call_tool(
            "upload_recipe",
            {
                "name": "Tomatensuppe",
                "ingredients": [{"name": "Tomaten", "quantity": "500", "unit": "g"}],
                "steps": [
                    {"text": "Die Tomaten zerkleinern.", "time_seconds": 5, "speed": 5}
                ],
            },
        )
    assert result.data == {
        "recipe_id": "r-1",
        "url": "https://cookidoo.de/created-recipes/de-DE/r-1",
    }
    name, payload = fake.created[0]
    assert name == "Tomatensuppe"
    assert payload["tools"] == ["TM7"]
    instruction = payload["instructions"][0]
    assert instruction["text"] == "Die Tomaten zerkleinern. 5 Sek./Stufe 5"
    tts = [a for a in instruction["annotations"] if a["type"] == "TTS"]
    assert tts
    assert tts[0]["data"] == {"speed": "5", "time": 5}


async def test_list_custom_recipes():
    install_fake()
    async with Client(mcp) as client:
        result = await client.call_tool("list_custom_recipes", {})
    assert result.data[0]["id"] == "r-1"
    assert result.data[0]["name"] == "Tomatensuppe"


async def test_lifespan_closes_client_on_shutdown():
    fake = install_fake()
    async with Client(mcp) as client:
        await client.call_tool("list_custom_recipes", {})
    assert fake.closed is True
    assert server._client is None


async def test_set_recipe_image_tool_listed():
    install_fake()
    async with Client(mcp) as client:
        tools = await client.list_tools()
    assert "set_recipe_image" in [tool.name for tool in tools]


async def test_set_recipe_image_requires_exactly_one_source():
    fake = install_fake()
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Bildquelle"):
            await client.call_tool("set_recipe_image", {"recipe_id": "r-1"})
        with pytest.raises(ToolError, match="Bildquelle"):
            await client.call_tool(
                "set_recipe_image",
                {
                    "recipe_id": "r-1",
                    "image_url": "https://example.com/a.jpg",
                    "image_base64": "aGk=",
                },
            )
    assert fake.image_calls == []


async def test_set_recipe_image_delegates_to_client():
    fake = install_fake()
    async with Client(mcp) as client:
        result = await client.call_tool(
            "set_recipe_image",
            {"recipe_id": "r-1", "image_base64": "aGk="},
        )
    assert fake.image_calls == [("r-1", None, "aGk=")]
    assert result.data["image"] == "prod/img/customer-recipe/abc.jpg"
    assert "t_web_rdp_recipe_584x480" in result.data["image_display_url"]


async def test_get_custom_recipe_uses_full_view_client_method():
    fake = install_fake()
    async with Client(mcp) as client:
        result = await client.call_tool("get_custom_recipe", {"recipe_id": "r-1"})
    assert fake.full_view_calls == ["r-1"]
    assert result.data["recipeId"] == "r-1"


async def test_upload_recipe_with_image_sets_image_after_create(monkeypatch):
    monkeypatch.setenv("THERMOMIX_MODEL", "TM7")
    fake = install_fake()
    async with Client(mcp) as client:
        result = await client.call_tool(
            "upload_recipe",
            {
                "name": "Tomatensuppe",
                "ingredients": [{"name": "Tomaten", "quantity": "500", "unit": "g"}],
                "steps": [{"text": "Die Tomaten zerkleinern."}],
                "image_base64": "aGk=",
            },
        )
    assert fake.created[0][0] == "Tomatensuppe"
    assert fake.image_calls == [("r-1", None, "aGk=")]
    assert result.data["recipe_id"] == "r-1"
    assert result.data["image"] == "prod/img/customer-recipe/abc.jpg"
    assert "t_web_rdp_recipe_584x480" in result.data["image_display_url"]
    assert "image_warning" not in result.data


async def test_upload_recipe_with_both_image_sources_fails_before_create():
    fake = install_fake()
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Bildquelle"):
            await client.call_tool(
                "upload_recipe",
                {
                    "name": "Tomatensuppe",
                    "ingredients": [
                        {"name": "Tomaten", "quantity": "500", "unit": "g"}
                    ],
                    "steps": [{"text": "Die Tomaten zerkleinern."}],
                    "image_url": "https://example.com/a.jpg",
                    "image_base64": "aGk=",
                },
            )
    assert fake.created == []
    assert fake.image_calls == []


async def test_upload_recipe_image_error_becomes_warning():
    fake = install_fake()
    fake.image_fail = ValueError("Bild kaputt")
    async with Client(mcp) as client:
        result = await client.call_tool(
            "upload_recipe",
            {
                "name": "Tomatensuppe",
                "ingredients": [{"name": "Tomaten", "quantity": "500", "unit": "g"}],
                "steps": [{"text": "Die Tomaten zerkleinern."}],
                "image_base64": "aGk=",
            },
        )
    # The recipe upload itself must survive a failing image step.
    assert len(fake.created) == 1
    assert result.data["recipe_id"] == "r-1"
    assert "ValueError" in result.data["image_warning"]
    assert "Bild kaputt" not in result.data["image_warning"]
    assert "image" not in result.data or result.data.get("image") is None


async def test_prompt_contains_guide_and_dish():
    install_fake()
    async with Client(mcp) as client:
        result = await client.get_prompt(
            "thermomix-rezept-erstellen", {"gericht": "Gulasch"}
        )
    text = result.messages[0].content.text
    assert "Mixtopf" in text
    assert "Gulasch" in text


async def test_resource_returns_recipe_guide():
    install_fake()
    async with Client(mcp) as client:
        contents = await client.read_resource("cookidoo://rezept-anleitung")
    assert contents[0].text == RECIPE_GUIDE


async def test_exact_tool_allowlist():
    install_fake()
    async with Client(mcp) as client:
        names = {tool.name for tool in await client.list_tools()}
    assert names == {
        "upload_recipe", "update_recipe", "list_custom_recipes",
        "get_custom_recipe", "get_recipe_details", "set_recipe_image",
        "update_recipe_hints", "update_recipe_steps",
    }


def update_fixture(fake):
    recipe = Recipe(
        name="Gemüseeintopf",
        ingredients=[
            {"name": "Gemüsebrühe", "quantity": "100", "unit": "g"},
            {"name": "Salz", "quantity": "1", "unit": "TL"},
            {"name": "Pfeffer", "quantity": "1", "unit": "Prise"},
        ],
        steps=[
            {"text": "Gemüsebrühe und Salz zugeben.", "time_seconds": 25, "speed": 1},
            {"text": "Abschmecken und servieren."},
        ],
        servings=3,
        prep_time_minutes=20,
        total_time_minutes=35,
        hints=["Tipp"],
    )
    content = recipe.to_payload()
    content["instructions"] = comparable("instructions", content["instructions"])
    content["instructions"][1]["extra"] = "preserve"
    content["yield"]["unitText"] = "bowl"
    content["tools"] = ["TM6"]
    content["image"] = "custom photo"
    fake.recipe_content = content
    return recipe.model_dump(exclude_none=True)


async def test_update_recipe_preserves_id_and_builds_annotations():
    fake = install_fake()
    args = update_fixture(fake)
    before = deepcopy(fake.recipe_content)
    args["ingredients"][0]["quantity"] = "80"
    args["ingredients"][2]["quantity"] = "2"
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert result.data["recipe_id"] == "r-1"
    assert result.data["verified"] == ["ingredients", "instructions"]
    assert [set(payload) for _, payload in fake.updated] == [{"ingredients"}, {"instructions"}]
    expected = deepcopy(before)
    expected["ingredients"][0]["text"] = "80 g Gemüsebrühe"
    expected["ingredients"][2]["text"] = "2 Prise Pfeffer"
    annotation = expected["instructions"][0]["annotations"][1]
    description = annotation["data"]["description"]
    description["text"] = "80 g Gemüsebrühe"
    description["annotations"][0]["data"]["amount"] = 80
    description["annotations"][0]["position"]["length"] = 4
    assert fake.recipe_content == expected
    assert not fake.created


async def test_update_recipe_noop_preserves_existing_content():
    fake = install_fake()
    args = update_fixture(fake)
    before = deepcopy(fake.recipe_content)
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert result.data["verified"] == []
    assert not fake.updated
    assert fake.recipe_content == before


async def test_update_recipe_resumes_stale_link_without_rewriting_ingredients():
    fake = install_fake()
    args = update_fixture(fake)
    fake.recipe_content["ingredients"][0]["text"] = "80 g Gemüsebrühe"
    args["ingredients"][0]["quantity"] = "80"
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert [set(payload) for _, payload in fake.updated] == [{"instructions"}]
    assert fake.recipe_content["instructions"][0]["annotations"][1]["data"]["description"][
        "annotations"
    ][0]["data"]["amount"] == 80


async def test_update_recipe_stops_on_partial_failure(monkeypatch):
    fake = install_fake()
    args = update_fixture(fake)
    args["ingredients"][0]["quantity"] = "80"
    args["hints"] = ["Neuer Tipp"]
    original = fake.update_custom_recipe

    async def fail_instructions(recipe_id, payload):
        if "instructions" in payload:
            raise CookidooHTTPError("Writing instructions", 400, "bad request")
        return await original(recipe_id, payload)

    monkeypatch.setattr(fake, "update_custom_recipe", fail_instructions)
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "partial"
    assert result.data["http_status"] == 400
    assert result.data["verified"] == ["ingredients"]
    assert result.data["pending"] == ["instructions", "hints"]
    assert result.data["readback_verified"]
    assert [set(payload) for _, payload in fake.updated] == [{"ingredients"}]
    assert not fake.created


async def test_update_recipe_accepts_auto_updated_dependency(monkeypatch):
    fake = install_fake()
    args = update_fixture(fake)
    args["ingredients"][0]["quantity"] = "80"
    update = fake.update_custom_recipe

    async def auto_update(recipe_id, payload):
        result = await update(recipe_id, payload)
        if "ingredients" in payload:
            d = fake.recipe_content["instructions"][0]["annotations"][1]["data"]["description"]
            d["text"] = "80 g Gemüsebrühe"
            d["annotations"][0]["data"]["amount"] = 80
            d["annotations"][0]["position"]["length"] = 4
        return result

    monkeypatch.setattr(fake, "update_custom_recipe", auto_update)
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert result.data["verified"] == ["ingredients", "instructions"]
    assert [set(payload) for _, payload in fake.updated] == [{"ingredients"}]


async def test_update_recipe_stops_on_first_patch_error(monkeypatch):
    fake = install_fake()
    args = update_fixture(fake)
    args["ingredients"][0]["quantity"] = "80"
    calls = []

    async def reject(recipe_id, payload):
        calls.append(payload)
        raise CookidooHTTPError("Writing ingredients", 400, "bad request")

    monkeypatch.setattr(fake, "update_custom_recipe", reject)
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "error"
    assert result.data["http_status"] == 400
    assert result.data["readback_verified"]
    assert len(calls) == 1 and set(calls[0]) == {"ingredients"}
    assert result.data["pending"] == ["ingredients", "instructions"]
    assert not fake.created


async def test_update_recipe_keeps_time_fields_together():
    fake = install_fake()
    args = update_fixture(fake)
    args["total_time_minutes"] = 45
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert len(fake.updated) == 1
    assert fake.updated[0][1] == {"prepTime": 1200, "totalTime": 2700, "cookTime": 1500}


async def test_update_recipe_changes_steps_and_tips_separately():
    fake = install_fake()
    args = update_fixture(fake)
    before = deepcopy(fake.recipe_content)
    args["steps"][0]["text"] = "Salz und Gemüsebrühe in den Mixtopf geben."
    args["hints"] = ["Neuer Tipp"]
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["status"] == "success"
    assert [set(payload) for _, payload in fake.updated] == [{"instructions"}, {"hints"}]
    assert fake.recipe_content["instructions"][1] == before["instructions"][1]
    assert fake.recipe_content["ingredients"] == before["ingredients"]
    assert fake.recipe_content["tools"] == before["tools"]
    assert fake.recipe_content["yield"] == before["yield"]


async def test_update_recipe_detects_concurrent_changes(monkeypatch):
    fake = install_fake()
    args = update_fixture(fake)
    args["ingredients"][0]["quantity"] = "80"
    original = fake.get_custom_recipe

    async def change_on_preflight(recipe_id):
        if len(fake.full_view_calls) == 1:
            fake.recipe_content["hints"] = "Fremder Tipp"
            fake.revision += 1
        return await original(recipe_id)

    monkeypatch.setattr(fake, "get_custom_recipe", change_on_preflight)
    async with Client(mcp) as client:
        result = await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert result.data["reason"] == "concurrent_change"
    assert not fake.updated
    assert fake.recipe_content["hints"] == "Fremder Tipp"


async def test_update_recipe_rejects_reordered_ingredients():
    fake = install_fake()
    args = update_fixture(fake)
    args["ingredients"].reverse()
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Umgeordnete Zutaten"):
            await client.call_tool("update_recipe", {"recipe_id": "r-1", **args})
    assert not fake.updated


async def test_update_recipe_hints_writes_only_hints():
    fake = install_fake()
    async with Client(mcp) as client:
        await client.call_tool(
            "update_recipe_hints", {"recipe_id": "r-1", "hints": ["Erster Tipp", "Zweiter Tipp"]}
        )
    assert fake.updated == [("r-1", {"hints": "Erster Tipp\nZweiter Tipp"})]


@pytest.mark.parametrize("quantity, has_volume", [("150", True), ("150", False), ("100", False)])
async def test_update_recipe_steps_uses_current_ingredients_without_writing_them(quantity, has_volume):
    fake = install_fake()
    fake.recipe_content["ingredients"] = [{"type": "INGREDIENT", "text": "150 g Mehl"}]
    volume_annotations = [{"type": "VOLUME", "data": {"amount": 150}}] if has_volume else []
    fake.recipe_content["instructions"] = [{
        "annotations": [{
            "type": "INGREDIENT",
            "data": {"description": {"text": "150 g Mehl", "annotations": volume_annotations}},
        }],
    }]
    async with Client(mcp) as client:
        args = {
            "recipe_id": "r-1",
            "ingredients": [{"name": "Mehl", "quantity": quantity, "unit": "g"}],
            "steps": [{"text": "Das Mehl vermengen.", "time_seconds": 25, "speed": 4}],
        }
        if quantity == "100":
            with pytest.raises(ToolError, match="stimmen nicht"):
                await client.call_tool("update_recipe_steps", args)
            assert not fake.updated
            return
        await client.call_tool("update_recipe_steps", args)

    assert fake.full_view_calls == ["r-1"]
    [(recipe_id, payload)] = fake.updated
    assert recipe_id == "r-1"
    assert set(payload) == {"instructions"}
    [step] = payload["instructions"]
    assert step["text"] == "Das Mehl vermengen. 25 Sek./Stufe 4"
    tts, ingredient = step["annotations"]
    assert tts["data"] == {"time": 25, "speed": "4"}
    description = ingredient["data"]["description"]
    if has_volume:
        assert description["text"] == "150 g Mehl"
        assert description["annotations"][0]["data"]["amount"] == 150
    else:
        assert description == "150 g Mehl"


async def test_auth_error_invalidates_client_and_retries():
    fake = install_fake()
    fake.api.fail_auth_once = True
    async with Client(mcp) as client:
        result = await client.call_tool("list_custom_recipes", {})
    assert fake.invalidated is True
    assert result.data[0]["id"] == "r-1"


async def test_error_does_not_expose_backend_details():
    fake = install_fake()
    fake.api.fail = True
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Cookidoo") as exc:
            await client.call_tool("list_custom_recipes", {})
    assert "sensitive backend details" not in str(exc.value)


async def test_upload_error_returns_safe_http_diagnostics(monkeypatch, caplog):
    fake = install_fake()

    async def fail_upload(*args):
        raise CookidooHTTPError(
            "Writing new recipe (PATCH)", 400,
            '{"message":"invalid annotations; private-recipe-content secret-token"}',
        )

    monkeypatch.setattr(fake, "create_custom_recipe", fail_upload)
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="400") as exc:
            await client.call_tool("upload_recipe", {
                "name": "Test", "ingredients": [{"name": "Mehl"}],
                "steps": [{"text": "Mehl zugeben."}],
            })
    assert "PATCH" in str(exc.value) and "annotations" in str(exc.value)
    assert "PATCH" in caplog.text and "400" in caplog.text
    for secret in ("private-recipe-content", "secret-token"):
        assert secret not in str(exc.value) and secret not in caplog.text


async def test_url_image_rejected_before_create():
    fake = install_fake()
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Bildquellen"):
            await client.call_tool("upload_recipe", {
                "name": "Test", "ingredients": [{"name": "Mehl"}],
                "steps": [{"text": "Mehl zugeben."}],
                "image_url": "https://example.com/image.jpg",
            })
    assert not fake.created


class TestBindSocket:
    def test_dual_stack_for_ipv6_wildcard(self):
        import socket

        sock = server._bind_socket("::", 0)
        try:
            assert sock.family == socket.AF_INET6
            # 0 means dual-stack: IPv4-mapped connections are accepted too.
            # asyncio would force this option to 1, silently dropping IPv4.
            assert sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 0
        finally:
            sock.close()

    def test_plain_ipv4(self):
        import socket

        sock = server._bind_socket("127.0.0.1", 0)
        try:
            assert sock.family == socket.AF_INET
        finally:
            sock.close()
