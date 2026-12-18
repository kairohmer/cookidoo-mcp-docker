"""Pydantic models converting an LLM-authored recipe into the Cookidoo PATCH payload.

The LLM supplies structured semantics only (times, temperatures, speeds); these
models render the German Thermomix notation and compute all annotation offsets.
"""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator

Temperature = Annotated[int, Field(ge=37, le=120)] | Literal["varoma"]


def _validate_speed(value: float) -> float:
    if not 0.5 <= value <= 10 or not (value * 2).is_integer():
        raise ValueError("speed must be between 0.5 and 10 in half steps")
    return value


Speed = Annotated[float, AfterValidator(_validate_speed)] | Literal["turbo", "ruehrstufe"]


def _format_speed(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return str(value)


def _format_time(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    if minutes == 0:
        return f"{rest} Sek."
    if rest == 0:
        return f"{minutes} Min."
    return f"{minutes} Min. {rest} Sek."


def _core_name(name: str) -> str:
    """Ingredient name without parenthetical or comma qualifiers."""
    return re.sub(r"\s*\([^)]*\)", "", name).split(",")[0].strip()


def _name_candidates(name: str) -> list[str]:
    core = _core_name(name)
    candidates = [name, core]
    # "Margarine oder Butter" must link either alternative in the text.
    candidates.extend(part.strip() for part in core.split(" oder "))
    return [c for c in dict.fromkeys(candidates) if c]


def _overlaps(span: tuple[int, int], claimed: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(start < c_end and c_start < end for c_start, c_end in claimed)


class Ingredient(BaseModel):
    name: str = Field(min_length=1)
    quantity: str | None = None
    unit: str | None = None

    def to_text(self) -> str:
        parts = (self.quantity, self.unit, self.name)
        return " ".join(part for part in parts if part)

    def to_description(self) -> str | dict:
        """Add the live-verified nested VOLUME only for exact whole grams.

        Keep ranges, fractions, non-gram units, and uncertain amounts as text
        rather than guessing a weight. Cookidoo preserves this information in
        the recipe view, but currently flattens it in the TM7 device view.
        """
        text = self.to_text()
        if self.unit != "g" or not re.fullmatch(r"[1-9][0-9]{0,3}", self.quantity or ""):
            return text
        if re.search(r"\b(optional|nach Bedarf|nach Belieben)\b", self.name, re.IGNORECASE):
            return text
        amount = int(self.quantity)
        return {
            "text": text,
            "annotations": [{
                "type": "VOLUME",
                "data": {"amount": amount, "unit": "gram", "unitText": "g"},
                # Whole-gram prefix is ASCII, so this is also a UTF-16 length.
                "position": {"offset": 0, "length": len(f"{self.quantity} g")},
            }],
        }


class RecipeStep(BaseModel):
    text: str = Field(min_length=1, description="Step text without settings notation")
    time_seconds: int | None = Field(default=None, ge=1, le=86400)
    temperature: Temperature | None = None
    speed: Speed | None = None
    reverse: bool = False

    def settings_text(self) -> str | None:
        parts: list[str] = []
        if self.time_seconds is not None:
            parts.append(_format_time(self.time_seconds))
        if self.temperature is not None:
            parts.append("Varoma" if self.temperature == "varoma" else f"{self.temperature}°C")
        if self.reverse:
            parts.append("Linkslauf")
        if self.speed == "turbo":
            parts.append("Turbo")
        elif self.speed == "ruehrstufe":
            parts.append("Rührstufe")
        elif self.speed is not None:
            parts.append(f"Stufe {_format_speed(self.speed).replace('.', ',')}")
        return "/".join(parts) if parts else None

    def full_text(self) -> str:
        settings = self.settings_text()
        return f"{self.text} {settings}" if settings else self.text

    def to_instruction(
        self,
        ingredients: list[Ingredient],
        used_ingredients: set[int] | None = None,
        *,
        include_volume: bool | set[str] = True,
    ) -> dict:
        annotations = []
        settings = self.settings_text()
        tts_data = self._tts_data()
        # Reverse (Linkslauf) has no field in the TTS data schema; a step with
        # only such settings must not emit an annotation with empty data.
        if settings is not None and tts_data:
            annotations.append(
                {
                    "type": "TTS",
                    "position": {"offset": len(self.text) + 1, "length": len(settings)},
                    "data": tts_data,
                }
            )
        annotations.extend(self._ingredient_annotations(
            ingredients, used_ingredients, include_volume=include_volume
        ))
        return {
            "type": "STEP",
            "text": self.full_text(),
            "annotations": annotations,
        }

    def _tts_data(self) -> dict:
        # Allowed speed values were probed against the live PATCH validation
        # on 2026-07-19: numeric half steps and "soft" pass, any turbo
        # spelling is rejected, so turbo stays text-only.
        data: dict = {}
        if self.speed == "ruehrstufe":
            data["speed"] = "soft"
        elif isinstance(self.speed, float):
            data["speed"] = _format_speed(self.speed)
        if self.time_seconds is not None:
            data["time"] = self.time_seconds
        if self.temperature is not None:
            value = "varoma" if self.temperature == "varoma" else str(self.temperature)
            data["temperature"] = {"value": value, "unit": "C"}
        return data

    def _ingredient_annotations(
        self, ingredients: list[Ingredient], used: set[int] | None = None,
        *, include_volume: bool | set[str] = True,
    ) -> list[dict]:
        # Each list entry links at most once per recipe (the shared `used`
        # set), so "Zucker (fuer den Teig)" and "Zucker (fuer die Fuellung)"
        # resolve to their own steps in step order instead of the first
        # entry claiming every mention with the wrong quantity.
        used = set() if used is None else used
        claimed: list[tuple[int, int]] = []
        spans: dict[int, tuple[int, int]] = {}
        for index, ingredient in enumerate(ingredients):
            if index in used:
                continue
            span = self._find_exact(_name_candidates(ingredient.name), claimed)
            if span is not None:
                spans[index] = span
                claimed.append(span)
        # Second pass: German compounds ("Puddingpulver" in the text,
        # "Vanillepuddingpulver" in the list) via word suffix matching. Runs
        # only after every exact match has claimed its span, so a literal
        # "Zucker" in the text is never stolen by "Vanillezucker".
        for index, ingredient in enumerate(ingredients):
            if index in used or index in spans:
                continue
            span = self._find_compound(_core_name(ingredient.name), claimed)
            if span is not None:
                spans[index] = span
                claimed.append(span)
        used.update(spans)
        annotations = []
        for index, (start, end) in sorted(spans.items(), key=lambda entry: entry[1]):
            ingredient = ingredients[index]
            text = ingredient.to_text()
            preserve_volume = isinstance(include_volume, set) and text in include_volume
            description = ingredient.to_description() if include_volume is True or preserve_volume else text
            annotations.append({
                "type": "INGREDIENT",
                "position": {"offset": start, "length": end - start},
                "data": {"description": description},
            })
        return annotations

    def _find_exact(
        self, candidates: list[str], claimed: list[tuple[int, int]]
    ) -> tuple[int, int] | None:
        for candidate in candidates:
            # Match on word boundaries only, so a short name like "Ei" does
            # not match inside unrelated words like "eine" or "einruehren".
            pattern = rf"(?<!\w){re.escape(candidate)}(?!\w)"
            for match in re.finditer(pattern, self.text, re.IGNORECASE):
                if not _overlaps(match.span(), claimed):
                    return match.span()
        return None

    def _find_compound(
        self, core: str, claimed: list[tuple[int, int]]
    ) -> tuple[int, int] | None:
        core_lower = core.lower()
        for match in re.finditer(r"\w+", self.text):
            word = match.group().lower()
            if word == core_lower or min(len(word), len(core_lower)) < 6:
                continue
            if word.endswith(core_lower) or core_lower.endswith(word):
                if not _overlaps(match.span(), claimed):
                    return match.span()
        return None


def render_instructions(
    steps: list[RecipeStep],
    ingredients: list[Ingredient],
    *,
    include_volume: bool | set[str] = True,
) -> list[dict]:
    used_ingredients: set[int] = set()
    return [
        step.to_instruction(ingredients, used_ingredients, include_volume=include_volume)
        for step in steps
    ]


class Recipe(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    ingredients: list[Ingredient] = Field(min_length=1)
    steps: list[RecipeStep] = Field(min_length=1)
    servings: int = Field(default=4, ge=1, le=20)
    prep_time_minutes: int = Field(default=30, ge=1, le=1440)
    total_time_minutes: int = Field(default=60, ge=1, le=1440)
    hints: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_recipe_times(self) -> "Recipe":
        if self.prep_time_minutes > self.total_time_minutes:
            raise ValueError("Preparation time cannot exceed total time")
        return self

    def to_payload(self, thermomix_model: str = "TM7", *, include_volume: bool = True) -> dict:
        return {
            "name": self.name,
            "image": None,
            "isImageOwnedByUser": False,
            "tools": [thermomix_model],
            "yield": {"value": self.servings, "unitText": "portion"},
            "prepTime": self.prep_time_minutes * 60,
            # Cookidoo's current write contract uses total minus active time.
            "cookTime": (self.total_time_minutes - self.prep_time_minutes) * 60,
            "totalTime": self.total_time_minutes * 60,
            "ingredients": [
                {"type": "INGREDIENT", "text": ingredient.to_text()}
                for ingredient in self.ingredients
            ],
            "instructions": render_instructions(
                self.steps, self.ingredients, include_volume=include_volume
            ),
            "hints": "\n".join(self.hints),
            "workStatus": "PRIVATE",
            "recipeMetadata": {"requiresAnnotationsCheck": False},
        }
