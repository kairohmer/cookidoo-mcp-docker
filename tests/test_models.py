"""Tests for the recipe models that build the Cookidoo PATCH payload."""

import pytest
from pydantic import ValidationError

from cookidoo_mcp.models import Ingredient, Recipe, RecipeStep


def make_step(**kwargs):
    kwargs.setdefault("text", "Alles vermischen.")
    return RecipeStep(**kwargs)


class TestIngredientToText:
    def test_all_parts(self):
        assert Ingredient(name="Mehl", quantity="200", unit="g").to_text() == "200 g Mehl"

    def test_quantity_only(self):
        assert Ingredient(name="Ei", quantity="1").to_text() == "1 Ei"

    def test_name_only(self):
        assert Ingredient(name="Salz").to_text() == "Salz"


    @pytest.mark.parametrize("quantity,unit,name", [
        ("1/2", "TL", "Vanille"), ("bis zu 2", "EL", "Milch"),
        ("100-150", "g", "Mehl"), ("1.000", "g", "Mehl"),
        ("0,5", "g", "Salz"), ("0", "g", "Mehl"),
        (None, "g", "Mehl"), ("150", "ml", "Wasser"),
        ("150", "g", "Mehl (optional)"), ("150", "g", "Mehl nach Bedarf"),
    ])
    def test_ambiguous_or_unverified_amounts_remain_text(self, quantity, unit, name):
        ingredient = Ingredient(name=name, quantity=quantity, unit=unit)
        assert ingredient.to_description() == ingredient.to_text()

    def test_live_verified_volume_description(self):
        ingredient = Ingredient(name="Wasser", quantity="150", unit="g")
        assert ingredient.to_description() == {
            "text": "150 g Wasser",
            "annotations": [{
                "type": "VOLUME",
                "data": {"amount": 150, "unit": "gram", "unitText": "g"},
                "position": {"offset": 0, "length": 5},
            }],
        }


class TestSettingsText:
    def test_no_settings_returns_none(self):
        assert make_step().settings_text() is None

    def test_time_seconds_only(self):
        assert make_step(time_seconds=30).settings_text() == "30 Sek."

    def test_time_whole_minutes(self):
        assert make_step(time_seconds=180).settings_text() == "3 Min."

    def test_time_mixed(self):
        assert make_step(time_seconds=90).settings_text() == "1 Min. 30 Sek."

    def test_temperature_int(self):
        assert make_step(temperature=100).settings_text() == "100°C"

    def test_temperature_varoma(self):
        assert make_step(temperature="varoma").settings_text() == "Varoma"

    def test_reverse(self):
        assert make_step(reverse=True).settings_text() == "Linkslauf"

    def test_speed_int(self):
        assert make_step(speed=5).settings_text() == "Stufe 5"

    def test_speed_half_step_renders_german_comma(self):
        assert make_step(speed=4.5).settings_text() == "Stufe 4,5"

    def test_speed_turbo(self):
        assert make_step(speed="turbo").settings_text() == "Turbo"

    def test_speed_ruehrstufe(self):
        assert make_step(speed="ruehrstufe").settings_text() == "Rührstufe"

    def test_combined_order(self):
        step = make_step(time_seconds=90, temperature=100, reverse=True, speed=2)
        assert step.settings_text() == "1 Min. 30 Sek./100°C/Linkslauf/Stufe 2"


class TestFullText:
    def test_without_settings(self):
        assert make_step().full_text() == "Alles vermischen."

    def test_with_settings(self):
        step = make_step(time_seconds=30, speed=5)
        assert step.full_text() == "Alles vermischen. 30 Sek./Stufe 5"


class TestValidation:
    def test_temperature_out_of_range(self):
        with pytest.raises(ValidationError):
            make_step(temperature=200)

    def test_speed_out_of_range(self):
        with pytest.raises(ValidationError):
            make_step(speed=11)

    def test_speed_half_steps_only(self):
        with pytest.raises(ValidationError):
            make_step(speed=4.3)

    def test_speed_lowest_half_step_is_valid(self):
        assert make_step(speed=0.5).settings_text() == "Stufe 0,5"

    def test_recipe_rejects_prep_time_greater_than_total_time(self):
        with pytest.raises(ValidationError, match="Preparation time"):
            Recipe(
                name="Test", ingredients=[Ingredient(name="Wasser")],
                steps=[make_step()], prep_time_minutes=20, total_time_minutes=10,
            )

    def test_equal_active_and_total_times_have_zero_cook_time(self):
        recipe = Recipe(
            name="Test", ingredients=[Ingredient(name="Wasser")],
            steps=[make_step()], prep_time_minutes=10, total_time_minutes=10,
        )
        assert recipe.to_payload()["cookTime"] == 0

    def test_recipe_needs_ingredients_and_steps(self):
        with pytest.raises(ValidationError):
            Recipe(name="Leer", ingredients=[], steps=[])


class TestToInstruction:
    def test_no_settings_no_ingredients(self):
        instruction = make_step().to_instruction([])
        assert instruction == {
            "type": "STEP",
            "text": "Alles vermischen.",
            "annotations": [],
        }

    def test_tts_position_spans_settings_in_full_text(self):
        step = make_step(time_seconds=90, temperature="varoma", speed="turbo")
        instruction = step.to_instruction([])
        tts = [a for a in instruction["annotations"] if a["type"] == "TTS"]
        assert len(tts) == 1
        pos = tts[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == step.settings_text()
        # The live API rejects any "Turbo" speed value in TTS data
        # (verified 2026-07-19); turbo stays text-only in the notation.
        assert tts[0]["data"] == {
            "time": 90,
            "temperature": {"value": "varoma", "unit": "C"},
        }

    def test_tts_data_int_values(self):
        step = make_step(time_seconds=30, temperature=100, speed=5)
        tts = step.to_instruction([])["annotations"][0]
        assert tts["data"] == {
            "speed": "5",
            "time": 30,
            "temperature": {"value": "100", "unit": "C"},
        }

    def test_tts_data_ruehrstufe_maps_to_soft(self):
        # "soft" is the value the live API accepts for the stirring
        # speed (verified against the PATCH validation on 2026-07-19).
        step = make_step(speed="ruehrstufe")
        tts = step.to_instruction([])["annotations"][0]
        assert tts["data"] == {"speed": "soft"}

    def test_tts_data_half_step_uses_dot(self):
        step = make_step(speed=4.5)
        tts = step.to_instruction([])["annotations"][0]
        assert tts["data"] == {"speed": "4.5"}

    def test_turbo_only_step_has_no_tts_annotation(self):
        # Turbo has no valid TTS speed value; without time or temperature
        # the data would be empty, so no annotation is emitted.
        step = make_step(speed="turbo")
        instruction = step.to_instruction([])
        assert instruction["text"] == "Alles vermischen. Turbo"
        assert instruction["annotations"] == []

    def test_reverse_only_step_has_no_tts_annotation(self):
        # Reverse has no field in the TTS data schema; an annotation with
        # empty data must not be emitted over the settings text.
        step = make_step(reverse=True)
        instruction = step.to_instruction([])
        assert instruction["text"] == "Alles vermischen. Linkslauf"
        assert instruction["annotations"] == []

    def test_ingredient_annotation_case_insensitive_and_positioned(self):
        mehl = Ingredient(name="Mehl", quantity="200", unit="g")
        salz = Ingredient(name="Salz")
        step = make_step(text="Das mehl zugeben und verkneten.", time_seconds=30, speed=5)
        instruction = step.to_instruction([mehl, salz])
        ingredient_annotations = [
            a for a in instruction["annotations"] if a["type"] == "INGREDIENT"
        ]
        assert len(ingredient_annotations) == 1
        pos = ingredient_annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span.lower() == "mehl"
        assert pos["length"] == len("Mehl")
        assert ingredient_annotations[0]["data"]["description"] == mehl.to_description()
        assert ingredient_annotations[0]["data"]["description"]["text"] == "200 g Mehl"

    def test_ingredient_annotation_requires_word_boundaries(self):
        ei = Ingredient(name="Ei", quantity="1")
        salz = Ingredient(name="Salz")
        step = make_step(text="Eine Prise salzen und das Ei einruehren.")
        instruction = step.to_instruction([ei, salz])
        ingredient_annotations = [
            a for a in instruction["annotations"] if a["type"] == "INGREDIENT"
        ]
        # "Ei" must not match inside "Eine" or "einruehren",
        # "Salz" must not match inside "salzen".
        assert len(ingredient_annotations) == 1
        pos = ingredient_annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == "Ei"


    def test_ingredient_annotation_strips_parenthetical_qualifier(self):
        # LLMs qualify list entries ("(natur, ungeroestet)") but write the
        # bare name in step texts; the bare name must still link.
        cashews = Ingredient(
            name="Cashewkerne (natur, ungeröstet)", quantity="100", unit="g"
        )
        step = make_step(text="Die Cashewkerne in den Mixtopf geben.")
        instruction = step.to_instruction([cashews])
        annotations = instruction["annotations"]
        assert len(annotations) == 1
        pos = annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == "Cashewkerne"
        assert annotations[0]["data"] == {
            "description": cashews.to_description()
        }

    def test_ingredient_annotation_strips_comma_qualifier(self):
        onions = Ingredient(name="Zwiebeln, gewürfelt", quantity="2")
        step = make_step(text="Die Zwiebeln glasig dünsten.")
        instruction = step.to_instruction([onions])
        annotations = instruction["annotations"]
        assert len(annotations) == 1
        pos = annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == "Zwiebeln"

    def test_ingredient_annotation_matches_oder_alternative(self):
        margarine = Ingredient(
            name="Margarine oder Butter, kalt, in Stücken", quantity="200", unit="g"
        )
        step = make_step(text="Die Margarine zugeben und verkneten.")
        instruction = step.to_instruction([margarine])
        annotations = instruction["annotations"]
        assert len(annotations) == 1
        pos = annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == "Margarine"

    def test_ingredient_annotation_matches_compound_word(self):
        # German compounds: the list says "Vanillepuddingpulver", the step
        # text just "Puddingpulver"; the suffix pass must still link them.
        pudding = Ingredient(name="Vanillepuddingpulver", quantity="2", unit="Pck.")
        step = make_step(text="Das Puddingpulver einrühren.")
        instruction = step.to_instruction([pudding])
        annotations = instruction["annotations"]
        assert len(annotations) == 1
        pos = annotations[0]["position"]
        span = instruction["text"][pos["offset"] : pos["offset"] + pos["length"]]
        assert span == "Puddingpulver"
        assert annotations[0]["data"] == {"description": "2 Pck. Vanillepuddingpulver"}

    def test_ingredient_annotations_do_not_overlap(self):
        # Two qualified names sharing the same core must not both claim the
        # single occurrence in the text.
        red = Ingredient(name="Paprika (rot)", quantity="1")
        green = Ingredient(name="Paprika (grün)", quantity="1")
        step = make_step(text="Die Paprika zugeben.")
        instruction = step.to_instruction([red, green])
        assert len(instruction["annotations"]) == 1


class TestRecipePayload:
    def test_duplicate_core_names_link_in_step_order(self):
        # Baking recipes list "Zucker (fuer den Teig)" and "Zucker (fuer die
        # Fuellung)" separately; each entry must link exactly once, in step
        # order, instead of the first entry claiming every mention.
        recipe = Recipe(
            name="Kuchen",
            ingredients=[
                Ingredient(name="Zucker (für den Teig)", quantity="200", unit="g"),
                Ingredient(name="Zucker (für die Füllung)", quantity="150", unit="g"),
            ],
            steps=[
                RecipeStep(text="Zucker zum Teig geben."),
                RecipeStep(text="Zucker in die Füllung rühren."),
            ],
        )
        instructions = recipe.to_payload()["instructions"]
        first = [a for a in instructions[0]["annotations"] if a["type"] == "INGREDIENT"]
        second = [a for a in instructions[1]["annotations"] if a["type"] == "INGREDIENT"]
        assert [a["data"]["description"]["text"] for a in first] == [
            "200 g Zucker (für den Teig)"
        ]
        assert [a["data"]["description"]["annotations"][0]["data"]["amount"]
                for a in second] == [150]

    def test_golden_payload(self):
        recipe = Recipe(
            name="Testbrot",
            ingredients=[Ingredient(name="Mehl", quantity="500", unit="g")],
            steps=[RecipeStep(text="Das Mehl verkneten.", time_seconds=120, speed=2)],
            servings=2,
            prep_time_minutes=10,
            total_time_minutes=70,
            hints=["Gut abkuehlen lassen."],
        )
        assert recipe.to_payload() == {
            "name": "Testbrot",
            "image": None,
            "isImageOwnedByUser": False,
            "tools": ["TM7"],
            "yield": {"value": 2, "unitText": "portion"},
            "prepTime": 600,
            "cookTime": 3600,
            "totalTime": 4200,
            "ingredients": [{"type": "INGREDIENT", "text": "500 g Mehl"}],
            "instructions": [
                {
                    "type": "STEP",
                    "text": "Das Mehl verkneten. 2 Min./Stufe 2",
                    "annotations": [
                        {
                            "type": "TTS",
                            "position": {"offset": 20, "length": 14},
                            "data": {"speed": "2", "time": 120},
                        },
                        {
                            "type": "INGREDIENT",
                            "position": {"offset": 4, "length": 4},
                            "data": {
                                "description": {
                                    "text": "500 g Mehl",
                                    "annotations": [{
                                        "type": "VOLUME",
                                        "data": {"amount": 500, "unit": "gram", "unitText": "g"},
                                        "position": {"offset": 0, "length": 5},
                                    }],
                                }
                            },
                        },
                    ],
                }
            ],
            "hints": "Gut abkuehlen lassen.",
            "workStatus": "PRIVATE",
            "recipeMetadata": {"requiresAnnotationsCheck": False},
        }

    def test_defaults_and_empty_hints(self):
        recipe = Recipe(
            name="Salzwasser",
            ingredients=[Ingredient(name="Salz")],
            steps=[RecipeStep(text="Salz aufloesen.")],
        )
        payload = recipe.to_payload(thermomix_model="TM6")
        assert payload["tools"] == ["TM6"]
        assert payload["yield"] == {"value": 4, "unitText": "portion"}
        assert payload["prepTime"] == 1800
        assert payload["totalTime"] == 3600
        assert payload["hints"] == ""
