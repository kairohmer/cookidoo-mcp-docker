"""Opt-in local-only probe; never invoked by MCP tools or CI with live credentials.

Creates one uniquely named disposable recipe. Tests progressively smaller
PATCH payloads on that ID only and always attempts to delete it afterward.
Does not read or modify existing recipes or trigger a device.
"""
import argparse
import asyncio
import copy
import uuid

from cookidoo_mcp.config import load_settings
from cookidoo_mcp.cookidoo_client import (
    PROPAGATION_DELAY_SECONDS,
    CookidooClient,
    CookidooHTTPError,
)
from cookidoo_mcp.models import Ingredient, Recipe, RecipeStep


async def probe(client: CookidooClient, model: str) -> dict[str, int | str]:
    await client.ensure_login()
    name = f"MCP PATCH Diagnose {uuid.uuid4().hex[:8]}"
    recipe = Recipe(
        name=name,
        ingredients=[Ingredient(name="Wasser", quantity="500", unit="g")],
        steps=[
            RecipeStep(text="Das Wasser in den Mixtopf geben."),
            RecipeStep(text="Das Wasser verrühren.", time_seconds=5, speed=2),
        ],
        servings=2,
        prep_time_minutes=5,
        total_time_minutes=10,
    )
    full = recipe.to_payload(model)
    minimal = {
        key: full[key] for key in
        ("ingredients", "instructions", "tools", "totalTime", "prepTime", "yield")
    }
    plain = copy.deepcopy(minimal)
    plain["instructions"] = [
        {"type": "STEP", "text": "Das Wasser in den Mixtopf geben."}
    ]
    url = f"{client._base_url}/created-recipes/{client.localization.language}"
    report: dict[str, int | str] = {"test_recipe": name}
    async with client._session.post(
        url, json={"recipeName": name}, headers=client._headers()
    ) as response:
        report["POST"] = response.status
        if not 200 <= response.status < 300:
            return report
        body = await response.json()
        recipe_id = body["recipeId"]
    try:
        # Never construct a PATCH/DELETE from an unvalidated path segment.
        client._validate_recipe_id(recipe_id)
        await asyncio.sleep(PROPAGATION_DELAY_SECONDS)
        for label, payload in (
            ("full", full), ("minimal", minimal), ("plain", plain), ("name_only", {"name": name})
        ):
            status, body = await client._patch(f"{url}/{recipe_id}", payload)
            report[f"PATCH_{label}"] = status
            if status in (200, 204):
                break
            report[f"diagnostic_{label}"] = str(
                CookidooHTTPError("Probe (PATCH)", status, body)
            )
            if status != 400:
                break
            await asyncio.sleep(PROPAGATION_DELAY_SECONDS)
    finally:
        # Only the ID returned by our own POST is ever cleaned up.
        client._validate_recipe_id(recipe_id)
        report["cleanup"] = "completed" if await client._delete_orphan(recipe_id) else "failed"
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", action="store_true", help="Allow a disposable live test recipe")
    if not parser.parse_args().confirm:
        parser.error("Use --confirm to create and remove one temporary recipe")
    settings = load_settings()
    client = CookidooClient(settings.email, settings.password, settings.country, settings.language)
    try:
        report = await probe(client, settings.thermomix_model)
        for key, value in report.items():
            print(f"{key}={value}")
    except Exception as exc:
        # Avoid accidentally printing response details or credentials.
        print(f"Probe failed ({type(exc).__name__}). Check for an MCP PATCH Diagnose recipe.")
        raise SystemExit(1) from None
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
