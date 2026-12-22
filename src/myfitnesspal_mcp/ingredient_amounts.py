import re

_NUMBER = r"(\d+(?:\.\d+)?|\.\d+)"
_AMOUNT = re.compile(rf"{_NUMBER}\s*([^\d\s./].*)")

_UNIT_FAMILIES = (
    (("mg", "milligram", "milligrams"), "weight", 0.001),
    (("g", "gr", "gram", "grams"), "weight", 1.0),
    (("kg", "kilogram", "kilograms"), "weight", 1000.0),
    (("oz", "ounce", "ounces"), "weight", 28.3495),
    (("lb", "lbs", "pound", "pounds"), "weight", 453.592),
    (("ml", "milliliter", "milliliters", "millilitre", "millilitres"), "volume", 1.0),
    (("l", "liter", "liters", "litre", "litres"), "volume", 1000.0),
    (("tsp", "tsps", "teaspoon", "teaspoons"), "volume", 4.92892),
    (("tbsp", "tbsps", "tablespoon", "tablespoons"), "volume", 14.7868),
    (("cup", "cups"), "volume", 236.588),
    (
        ("fl oz", "floz", "fl ounce", "fluid oz", "fluid ounce", "fluid ounces"),
        "volume",
        29.5735,
    ),
)
_UNITS = {
    name: (dimension, factor)
    for names, dimension, factor in _UNIT_FAMILIES
    for name in names
}


def _unit_text(text: str) -> str:
    return " ".join(text.lower().replace("(s)", "").replace(".", "").split())


def parse_amount(amount) -> tuple[float, str]:
    match = _AMOUNT.fullmatch(amount.strip()) if isinstance(amount, str) else None
    if match is None or float(match.group(1)) <= 0:
        raise ValueError(
            f"could not read amount {amount!r}: it needs a positive number and a "
            "unit, like '825 g', '2 tsp' or '1.5 cups' (write 1/2 as 0.5)"
        )
    return float(match.group(1)), _unit_text(match.group(2))


def _measure(unit: str) -> tuple[str, float] | None:
    """Foods label servings freely ("cup uncooked", "oz (112g)"), so the text
    after a leading unit is ignored."""
    words = unit.split()
    for length in (2, 1):
        known = _UNITS.get(" ".join(words[:length]).rstrip(",;/"))
        if known:
            return known
    return None


def _singular(unit: str) -> str:
    return unit[:-1] if unit.endswith("s") else unit


def _servings_needed(value: float, unit: str, serving: dict) -> tuple[int, float]:
    """How closely the serving's unit matches (0 is best, 3 not at all), and how
    many of the serving the amount is."""
    label = _unit_text(str(serving["unit"]))
    per_serving = float(serving["value"])
    if _singular(label) == _singular(unit):
        return 0, value / per_serving
    wanted, offered = _UNITS.get(unit), _measure(label)
    if wanted is None or offered is None or wanted[0] != offered[0]:
        return 3, 0.0
    quantity = value * wanted[1] / (per_serving * offered[1])
    return (1 if wanted == offered else 2), quantity


def serving_for_amount(
    value: float, unit: str, servings: list[dict]
) -> tuple[int, float] | None:
    """The index of the serving size that measures the amount best, and how many
    of it the amount is. None when no serving size can measure it."""
    fits = [
        (closeness, index, quantity)
        for index, serving in enumerate(servings)
        for closeness, quantity in [_servings_needed(value, unit, serving)]
        if closeness < 3
    ]
    if not fits:
        return None
    _, index, quantity = min(fits)
    return index, round(quantity, 4)
