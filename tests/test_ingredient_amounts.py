import pytest

from myfitnesspal_mcp.ingredient_amounts import parse_amount, serving_for_amount


def serving(value, unit):
    return {"value": value, "unit": unit, "nutrition_multiplier": 1.0}


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("825 g", (825.0, "g")),
        ("2 tsp", (2.0, "tsp")),
        ("1.5 Cups", (1.5, "cups")),
        (".5 fl. oz", (0.5, "fl oz")),
        ("2 large eggs", (2.0, "large eggs")),
    ],
)
def test_reads_amounts(amount, expected):
    assert parse_amount(amount) == expected


@pytest.mark.parametrize("amount", ["825", "1/2 cup", "0 g", "some", "", None, 5])
def test_refuses_unreadable_amounts(amount):
    with pytest.raises(ValueError, match="could not read amount"):
        parse_amount(amount)


@pytest.mark.parametrize(
    ("value", "unit", "servings", "expected"),
    [
        (825, "g", [serving(4, "oz"), serving(1, "gram(s)")], (1, 825)),
        (2, "tsp", [serving(1, "tbsp"), serving(1, "tsp(s)")], (1, 2)),
        (1.5, "cups", [serving(0.25, "cup uncooked")], (0, 6)),
        (1.5, "cups", [serving(0.25, "cup / 45 gr"), serving(1, "cup")], (1, 1.5)),
        (112, "g", [serving(4, "oz (112g)")], (0, 0.9877)),
        (3, "tsp", [serving(1, "tablespoon")], (0, 1)),
        (2, "breasts", [serving(100, "g"), serving(1, "breast")], (1, 2)),
        (1, "fl oz", [serving(1, "oz"), serving(1, "ml")], (1, 29.5735)),
    ],
)
def test_measures_with_the_closest_serving(value, unit, servings, expected):
    index, quantity = serving_for_amount(value, unit, servings)
    assert (index, quantity) == (expected[0], pytest.approx(expected[1], abs=1e-3))


def test_a_volume_is_not_a_weight():
    assert serving_for_amount(1, "cup", [serving(100, "g")]) is None
    assert serving_for_amount(1, "g", [serving(1, "container (500 g ea.)")]) is None
