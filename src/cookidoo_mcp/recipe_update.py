"""Plan existing recipe updates without discarding stored annotations."""

from collections import Counter
from copy import deepcopy
from decimal import Decimal
import re

from fastmcp.exceptions import ToolError

from cookidoo_mcp.cookidoo_client import CookidooHTTPError
from cookidoo_mcp.models import Ingredient, Recipe


def _description_text(description: str | dict) -> str:
    return description if isinstance(description, str) else description["text"]


def _contains_name(text: str, ingredient: Ingredient) -> bool:
    return text == ingredient.name or text.endswith(" " + ingredient.name)


def _mapping(stored: list[dict], desired: list[Ingredient]) -> dict[str, int]:
    old = [item["text"] for item in stored]
    new = [item.to_text() for item in desired]
    if old != new and (len(set(old)) != len(old) or len(set(new)) != len(new)):
        raise ToolError("Geänderte Zutatenliste mit doppelten Einträgen nicht eindeutig.")
    result = {text: new.index(text) for text in old if text in new}
    for index, text in enumerate(old):
        if text in result or index >= len(new) or index in result.values():
            continue
        ingredient = desired[index]
        if _contains_name(text, ingredient):
            if sum(_contains_name(other, ingredient) for other in old) != 1:
                raise ToolError("Mengenänderung kann nicht eindeutig einer Zutat zugeordnet werden.")
            result[text] = index
    if old != new:
        mapped = [result[text] for text in old if text in result]
        if mapped != sorted(mapped):
            raise ToolError("Umgeordnete Zutaten können nicht sicher verknüpft werden.")
    return result


def _updated_description(description: str | dict, ingredient: Ingredient) -> str | dict:
    text = ingredient.to_text()
    previous = _description_text(description)
    if previous == text:
        return deepcopy(description)
    if isinstance(description, str):
        return text
    result = deepcopy(description)
    result["text"] = text
    for annotation in result.get("annotations", []):
        if annotation.get("type") != "VOLUME":
            raise ToolError("Unbekannte Mengenannotation kann nicht sicher angepasst werden.")
        data = annotation["data"]
        position = annotation["position"]
        unit = data.get("unitText")
        quantity = ingredient.quantity or ""
        if (
            not isinstance(unit, str) or ingredient.unit != unit
            or not re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", quantity)
            or position.get("offset") != 0
            or not previous[:position["length"]].endswith(" " + unit)
        ):
            raise ToolError("Strukturierte Mengenänderung kann nicht sicher angepasst werden.")
        amount = Decimal(quantity.replace(",", "."))
        if amount <= 0:
            raise ToolError("Strukturierte Menge muss positiv sein.")
        data["amount"] = int(amount) if amount == amount.to_integral_value() else float(amount)
        position["length"] = len(f"{quantity} {unit}")
    return result


def _ingredient_index(description: str | dict, old: list[dict],
                      desired: list[Ingredient], mapping: dict[str, int]) -> int | None:
    text = _description_text(description)
    if text in mapping:
        return mapping[text]
    if any(item["text"] == text for item in old):
        return None
    # A previous ingredients-only write may have left an old step description.
    matches = [
        index for index, ingredient in enumerate(desired)
        if _contains_name(text, ingredient)
    ]
    if len(matches) != 1:
        raise ToolError("Gespeicherte Zutatenverknüpfung kann nicht eindeutig zugeordnet werden.")
    return matches[0]


def _instructions(recipe: Recipe, stored: list[dict], old: list[dict],
                  mapping: dict[str, int]) -> list[dict]:
    texts = [step["text"] for step in stored]
    desired_texts = [step.full_text() for step in recipe.steps]
    counts = Counter(texts)
    target_counts = Counter(desired_texts)
    reused: dict[int, dict] = {}
    reused_indices: set[int] = set()
    reserved: set[int] = set()
    descriptions: dict[int, str | dict] = {}

    for index, text in enumerate(desired_texts):
        if counts[text] == target_counts[text] == 1:
            old_index = texts.index(text)
            reused[index] = deepcopy(stored[old_index])
            reused_indices.add(old_index)
        elif index < len(stored) and texts[index] == text:
            reused[index] = deepcopy(stored[index])
            reused_indices.add(index)

    for index, step in enumerate(stored):
        if index not in reused_indices and (
            set(step) - {"type", "text", "annotations", "missedUsages"}
            or step.get("missedUsages")
            or any(a.get("type") not in {"INGREDIENT", "TTS"}
                   for a in step.get("annotations", []))
        ):
            raise ToolError("Zusätzliche Daten eines geänderten Schritts sind nicht rekonstruierbar.")
        for annotation in step.get("annotations", []):
            if annotation.get("type") != "INGREDIENT":
                continue
            description = annotation["data"]["description"]
            index = _ingredient_index(description, old, recipe.ingredients, mapping)
            if index is None:
                continue
            updated = _updated_description(description, recipe.ingredients[index])
            if index in descriptions and descriptions[index] != updated:
                raise ToolError("Mehrdeutige gespeicherte Mengenannotation.")
            descriptions[index] = updated

    for step in reused.values():
        for annotation in step.get("annotations", []):
            if annotation.get("type") != "INGREDIENT":
                continue
            description = annotation["data"]["description"]
            index = _ingredient_index(description, old, recipe.ingredients, mapping)
            if index is None:
                raise ToolError("Entfernte Zutat wird in einem unveränderten Schritt verwendet.")
            annotation["data"]["description"] = deepcopy(descriptions[index])
            reserved.add(index)

    new_indices = (set() if [item['text'] for item in old] ==
                   [ingredient.to_text() for ingredient in recipe.ingredients]
                   else set(range(len(recipe.ingredients))) - set(mapping.values()))
    volume_texts = {
        recipe.ingredients[index].to_text() for index, description in descriptions.items()
        if isinstance(description, dict)
        and any(a.get("type") == "VOLUME" for a in description.get("annotations", []))
    }
    volume_texts.update(recipe.ingredients[index].to_text() for index in new_indices)
    indices = {ingredient.to_text(): index for index, ingredient in enumerate(recipe.ingredients)}
    steps = []
    used = set(reserved)
    for position, step in enumerate(recipe.steps):
        if position in reused:
            existing = reused[position]
            # An added ingredient may already be named in an otherwise unchanged step.
            blocked = used | (set(range(len(recipe.ingredients))) - new_indices)
            candidate = step.to_instruction(
                recipe.ingredients, blocked, include_volume=volume_texts
            )
            for annotation in candidate["annotations"]:
                if annotation.get("type") != "INGREDIENT":
                    continue
                index = indices[_description_text(annotation["data"]["description"])]
                start = annotation["position"]["offset"]
                end = start + annotation["position"]["length"]
                for other in existing.get("annotations", []):
                    span = other["position"]
                    if start < span["offset"] + span["length"] and span["offset"] < end:
                        raise ToolError("Neue Zutat überschneidet eine gespeicherte Annotation.")
                existing.setdefault("annotations", []).append(annotation)
                used.add(index)
            steps.append(existing)
            continue
        rendered = step.to_instruction(recipe.ingredients, used, include_volume=volume_texts)
        for annotation in rendered["annotations"]:
            if annotation.get("type") == "INGREDIENT":
                index = indices[_description_text(annotation["data"]["description"])]
                if index in descriptions:
                    annotation["data"]["description"] = deepcopy(descriptions[index])
        steps.append(rendered)
    return steps


def comparable(key: str, value):
    """Normalize documented differences between the writable and full recipe views."""
    if key == "hints":
        return value or ""
    if key != "instructions":
        return value
    steps = deepcopy(value)
    for step in steps or []:
        step.setdefault("missedUsages", [])
        for annotation in step.get("annotations", []):
            if annotation.get("type") == "INGREDIENT":
                description = annotation["data"]["description"]
                if isinstance(description, str):
                    annotation["data"]["description"] = {"text": description, "annotations": []}
    return steps


UPDATE_GROUPS = (
    ("ingredients",),
    ("instructions",),
    ("name",),
    ("yield",),
    ("prepTime", "totalTime", "cookTime"),
    ("hints",),
)


def plan_recipe_update(recipe: Recipe, current: dict) -> list[dict]:
    old = current.get("ingredients")
    steps = current.get("instructions")
    if (
        not isinstance(old, list) or not isinstance(steps, list)
        or any(not isinstance(item, dict) or item.get("type") != "INGREDIENT"
               or not isinstance(item.get("text"), str) for item in old)
        or any(not isinstance(step, dict) or not isinstance(step.get("text"), str)
               for step in steps)
    ):
        raise ToolError("Gespeicherte Rezeptdaten können nicht sicher zugeordnet werden.")
    if (
        len({item["text"] for item in old}) != len(old)
        and [step["text"] for step in steps] != [step.full_text() for step in recipe.steps]
    ):
        raise ToolError("Schrittänderung mit doppelten Zutaten nicht eindeutig.")
    mapping = _mapping(old, recipe.ingredients)
    previous = {index: item for item in old if (index := mapping.get(item["text"])) is not None}
    ingredients = []
    for index, ingredient in enumerate(recipe.ingredients):
        item = deepcopy(previous.get(index, {"type": "INGREDIENT"}))
        item["text"] = ingredient.to_text()
        ingredients.append(item)

    payload = recipe.to_payload()
    payload["ingredients"] = old if [item["text"] for item in old] == [
        ingredient.to_text() for ingredient in recipe.ingredients
    ] else ingredients
    payload["instructions"] = _instructions(recipe, steps, old, mapping)
    # The input specifies a serving count, not the existing unit or tool list.
    payload["yield"] = {**(current.get("yield") or {"unitText": "portion"}), "value": recipe.servings}
    return [
        {key: payload[key] for key in group}
        for group in UPDATE_GROUPS
        if any(comparable(key, current.get(key)) != comparable(key, payload[key])
               for key in group)
    ]

def _same_identity(before: dict, after: dict) -> bool:
    return all(before.get(key) == after.get(key) for key in ("recipeId", "workStatus", "status"))


async def apply_recipe_update(client, recipe_id: str, recipe: Recipe) -> dict:
    """Apply planned field groups, verifying every write before continuing."""
    baseline = await client.get_custom_recipe(recipe_id)
    current = baseline
    groups = plan_recipe_update(recipe, baseline["recipeContent"])
    target = {key: value for group in groups for key, value in group.items()}
    result = {"recipe_id": recipe_id, "url": client.recipe_url(recipe_id)}
    stop = None
    readback_verified = True

    for group in groups:
        state = current["recipeContent"]
        if all(comparable(key, state.get(key)) == comparable(key, value)
               for key, value in group.items()):
            continue

        try:
            latest = await client.get_custom_recipe(recipe_id)
        except Exception as exc:
            stop = {"reason": "preflight_failed", "error_type": type(exc).__name__}
            readback_verified = False
            break
        if (
            latest.get("modifiedAt") != current.get("modifiedAt")
            or latest["recipeContent"] != state
            or not _same_identity(current, latest)
        ):
            current = latest
            stop = {"reason": "concurrent_change"}
            break

        try:
            await client.update_custom_recipe(recipe_id, group)
        except Exception as exc:
            # Never retry a write with an uncertain result or print raw backend data.
            stop = {"reason": "write_failed", "error_type": type(exc).__name__}
            if isinstance(exc, CookidooHTTPError):
                stop["http_status"] = exc.status
        try:
            current = await client.get_custom_recipe(recipe_id)
        except Exception as exc:
            stop = stop or {"reason": "readback_failed", "error_type": type(exc).__name__}
            readback_verified = False
            break
        observed = current["recipeContent"]
        allowed = set(group)
        if "ingredients" in group and "instructions" in target:
            # Some server versions may repair the dependent annotations automatically.
            if comparable("instructions", observed.get("instructions")) == comparable(
                "instructions", target["instructions"]
            ):
                allowed.add("instructions")
        unexpected = sorted(
            key for key in (state.keys() | observed.keys()) - allowed
            if comparable(key, state.get(key)) != comparable(key, observed.get(key))
        )
        if (
            not _same_identity(baseline, current)
            or unexpected
            or any(comparable(key, observed.get(key)) != comparable(key, value)
                   for key, value in group.items())
        ):
            stop = stop or {"reason": "unexpected_readback"}
            if unexpected:
                stop["unexpected_fields"] = unexpected
        if stop:
            break

    observed = current["recipeContent"]
    verified = [
        key for key, value in target.items()
        if comparable(key, observed.get(key)) == comparable(key, value)
    ]
    pending = [key for key in target if key not in verified]
    status = "success"
    if stop:
        status = "partial" if verified or observed != baseline["recipeContent"] else "error"
        result.update(stop, retryable_without_change=False)
    return {
        **result,
        "status": status,
        "verified": verified,
        "pending": pending,
        "readback_verified": readback_verified,
    }
