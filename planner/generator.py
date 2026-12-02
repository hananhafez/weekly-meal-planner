"""Budget-aware dinner selection.

The generator is deliberately explainable rather than clever: it scores every
recipe that fits the shopper's diet and dislikes, then greedily fills the week,
always keeping enough money back for the cheapest possible remaining nights.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from decimal import Decimal

from .models import DIET_RANK, UNIT_PLURALS, Recipe, money
from .pricing import quote_map

# Words shoppers type that should match several ingredients.
DISLIKE_SYNONYMS = {
    "fish": ["salmon", "white fish", "tuna", "prawn"],
    "seafood": ["salmon", "white fish", "tuna", "prawn"],
    "shellfish": ["prawn"],
    "meat": ["chicken", "beef", "pork", "sausage", "bacon"],
    "cheese": ["cheddar", "feta", "parmesan", "mozzarella", "halloumi", "ricotta"],
    "dairy": [
        "milk", "butter", "cream", "yoghurt", "cheddar", "feta",
        "parmesan", "mozzarella", "halloumi", "ricotta",
    ],
    "spicy": ["chilli", "harissa", "curry paste", "spicy"],
    "spice": ["chilli", "harissa", "curry paste", "spicy"],
    "nuts": ["peanut"],
    "nut": ["peanut"],
    "eggs": ["egg", "eggs"],
    "egg": ["egg", "eggs"],
    "gluten": [
        "spaghetti", "penne", "noodles", "tortilla wraps", "pitta", "bread",
        "naan", "couscous", "cannelloni", "burger buns", "flour",
    ],
    "mushrooms": ["mushroom"],
    "mushroom": ["mushroom"],
}


@dataclass(frozen=True)
class Candidate:
    recipe: Recipe
    cost: Decimal
    protein_source: str

    @property
    def recipe_id(self) -> int:
        return self.recipe.pk

    @property
    def cuisine(self) -> str:
        return self.recipe.cuisine


@dataclass
class WeekPlan:
    meals: list[Candidate] = field(default_factory=list)
    total: Decimal = Decimal("0.00")
    floor_spend: Decimal = Decimal("0.00")
    warnings: list[str] = field(default_factory=list)


def parse_dislikes(raw: str) -> list[str]:
    """Split an open text field into lowercase dislike terms."""
    parts = re.split(r"[,;/]|\band\b", (raw or "").replace("\n", ","))
    return [part.strip().lower() for part in parts if part.strip()]


def _terms_for(word: str) -> list[str]:
    terms = [word, *DISLIKE_SYNONYMS.get(word, [])]
    if len(word) > 4 and word.endswith("s"):
        singular = word[:-1]
        terms.extend([singular, *DISLIKE_SYNONYMS.get(singular, [])])
    return list(dict.fromkeys(terms))


def recipe_matches_dislike(recipe: Recipe, words: list[str]) -> bool:
    if not words:
        return False
    ingredients = [item.ingredient.name for item in recipe.recipe_ingredients.all()]
    haystack = " ".join(
        [recipe.name, recipe.tags, recipe.description, *ingredients]
    ).lower()
    for word in words:
        for term in _terms_for(word):
            if re.search(rf"\b{re.escape(term)}\b", haystack):
                return True
    return False


def _main_protein(recipe: Recipe) -> str:
    for item in recipe.recipe_ingredients.all():
        if item.ingredient.category == "protein":
            return item.ingredient.name
    return "vegetables"


def build_candidates(
    store,
    household_size: int,
    diet: str,
    cuisines: list[str],
    dislikes: str,
) -> list[Candidate]:
    max_rank = DIET_RANK.get(diet, DIET_RANK["omnivore"])
    words = parse_dislikes(dislikes)
    quotes = quote_map(store)
    recipes = (
        Recipe.objects.prefetch_related("recipe_ingredients__ingredient")
        .order_by("name")
    )
    candidates = []
    for recipe in recipes:
        if DIET_RANK.get(recipe.diet, 99) > max_rank:
            continue
        if recipe_matches_dislike(recipe, words):
            continue
        candidates.append(
            Candidate(
                recipe=recipe,
                cost=recipe.cost_for(household_size, store, quotes=quotes),
                protein_source=_main_protein(recipe),
            )
        )
    return candidates


def _score(
    candidate: Candidate,
    chosen: list[Candidate],
    cuisines: list[str],
    remaining: Decimal,
    slots_left: int,
    rng: random.Random,
) -> float:
    score = rng.uniform(0, 20)

    if candidate.cuisine in cuisines:
        score += 26
    cuisine_repeats = sum(1 for meal in chosen if meal.cuisine == candidate.cuisine)
    score -= 22 * cuisine_repeats
    protein_repeats = sum(
        1 for meal in chosen if meal.protein_source == candidate.protein_source
    )
    score -= 10 * protein_repeats

    target = remaining / Decimal(max(slots_left + 1, 1))
    if candidate.cost <= target:
        score += 10
    if "quick" in candidate.recipe.tag_list:
        score += 3
    if "comfort" in candidate.recipe.tag_list:
        score += 2
    return score


def generate_week(
    candidates: list[Candidate],
    budget: Decimal,
    cuisines: list[str] | None = None,
    seed: int | None = None,
    count: int = 7,
) -> WeekPlan:
    cuisines = cuisines or []
    result = WeekPlan()
    if not candidates:
        result.warnings.append(
            "No dinners match those filters. Try allowing another cuisine or "
            "removing a dislike."
        )
        return result

    rng = random.Random(seed)
    budget = money(budget)
    costs = sorted(candidate.cost for candidate in candidates)
    repeats_needed = len(candidates) < count
    if repeats_needed:
        result.floor_spend = money(costs[0] * count)
    else:
        result.floor_spend = money(sum(costs[:count]))

    chosen: list[Candidate] = []
    used_ids: set[int] = set()
    remaining = budget

    for day in range(count):
        slots_after = count - day - 1
        options: list[tuple[float, Candidate]] = []
        for candidate in candidates:
            is_used = candidate.recipe_id in used_ids
            if is_used and not repeats_needed:
                continue
            score = _score(candidate, chosen, cuisines, remaining, slots_after, rng)
            if is_used:
                score -= 55  # repeat only once the pool is exhausted
            options.append((score, candidate))

        feasible: list[tuple[float, Candidate]] = []
        for score, candidate in options:
            leftover = remaining - candidate.cost
            if leftover < 0:
                continue
            spare = sorted(
                other.cost
                for other in candidates
                if other.recipe_id != candidate.recipe_id
                and (repeats_needed or other.recipe_id not in used_ids)
            )
            if len(spare) >= slots_after and leftover >= sum(spare[:slots_after]):
                feasible.append((score, candidate))

        if feasible:
            pick = max(feasible, key=lambda pair: pair[0])[1]
        else:
            # Budget doesn't fit a full week: fall back to the cheapest dinners
            # we haven't used yet, rather than repeating the same plate.
            pool = [
                candidate
                for candidate in candidates
                if repeats_needed or candidate.recipe_id not in used_ids
            ]
            pick = min(pool or candidates, key=lambda candidate: candidate.cost)

        chosen.append(pick)
        used_ids.add(pick.recipe_id)
        remaining -= pick.cost

    result.meals = chosen
    result.total = money(sum((meal.cost for meal in chosen), Decimal("0")))

    if result.total > budget:
        result.warnings.append(
            f"Your budget is tight for this many people. The leanest week we can "
            f"build comes to about £{result.floor_spend:.2f}, so this plan is "
            f"£{result.total - budget:.2f} over. Try a cheaper store, more "
            f"plant-based dinners, or a looser filter."
        )
    elif result.floor_spend and result.total - result.floor_spend < Decimal("0.50"):
        result.warnings.append(
            "You're shopping at the bottom of your budget — there's very little "
            "wiggle room for swaps."
        )

    return result


def swap_candidate(
    candidates: list[Candidate],
    plan,
    meal,
    budget: Decimal,
    seed: int | None = None,
) -> Candidate | None:
    """Pick a fresh dinner for one night, preferring affordable variety."""
    rng = random.Random(seed)
    other_meals = [m for m in plan.meals.select_related("recipe") if m.pk != meal.pk]
    used_ids = {m.recipe_id for m in other_meals}
    leftovers = list(candidates)
    options = [c for c in leftovers if c.recipe_id != meal.recipe_id]
    if not options:
        return None

    remaining_after = money(plan.total_cost - meal.cost)
    affordable = [c for c in options if remaining_after + c.cost <= budget]
    pool = affordable or options

    def score(candidate: Candidate) -> float:
        value = rng.uniform(0, 20)
        repeat = sum(1 for m in other_meals if m.recipe.cuisine == candidate.cuisine)
        value -= 18 * repeat
        if candidate.recipe_id in used_ids:
            value -= 40
        if candidate.cost <= budget - remaining_after:
            value += 8
        return value

    if len(pool) < len(options):
        return max(pool, key=score)
    return max(pool, key=score)


def shopping_list(plan) -> list[dict]:
    """Aggregate every dinner into a basket, grouped by supermarket aisle."""
    rows: dict[int, dict] = {}
    quotes = quote_map(plan.store)
    meals = plan.meals.select_related("recipe").prefetch_related(
        "recipe__recipe_ingredients__ingredient"
    )
    for meal in meals:
        scale = Decimal(plan.household_size) / Decimal(meal.recipe.base_servings)
        for item in meal.recipe.recipe_ingredients.all():
            ingredient = item.ingredient
            quantity = item.quantity * scale
            cost = quantity * ingredient.effective_price(plan.store, quotes)
            row = rows.setdefault(
                ingredient.pk,
                {
                    "ingredient": ingredient,
                    "quantity": Decimal("0"),
                    "cost": Decimal("0"),
                    "is_live": ingredient.pk in quotes,
                },
            )
            row["quantity"] += quantity
            row["cost"] += cost

    grouped: dict[str, list[dict]] = {}
    for row in rows.values():
        row["cost"] = money(row["cost"])
        row["display"] = format_quantity(row["quantity"], row["ingredient"].unit)
        grouped.setdefault(row["ingredient"].get_category_display(), []).append(row)

    return [
        {
            "label": label,
            "items": sorted(items, key=lambda r: r["ingredient"].name),
            "subtotal": money(sum((r["cost"] for r in items), Decimal("0"))),
        }
        for label, items in grouped.items()
    ]


def format_quantity(quantity: Decimal, unit: str) -> str:
    """Render a scaled quantity the way a human would write it."""
    value = float(quantity)
    if unit in {"g", "ml"}:
        if value >= 1000:
            return f"{value / 1000:.1f} {'kg' if unit == 'g' else 'L'}"
        if value >= 100:
            return f"{int(round(value / 5) * 5)} {unit}"
        if value >= 10:
            return f"{int(round(value))} {unit}"
        return f"{value:.1f} {unit}"

    rounded = int(round(value))
    if abs(value - rounded) > 0.1:
        label = UNIT_PLURALS.get(unit, f"{unit}s")
        return f"{value:.1f} {label}".strip()
    if rounded == 1:
        return f"1 {unit}".replace("each", "").strip()
    plural = UNIT_PLURALS.get(unit, f"{unit}s")
    return f"{rounded} {plural}".strip()
