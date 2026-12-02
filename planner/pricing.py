"""Live-price lookups and plan re-pricing.

Imported quotes live in ``PriceQuote``. Everything else falls back to the
ingredient's baseline price with the store's basket multiplier applied.
"""

from decimal import Decimal

from .models import Plan, PriceQuote, fresh_price_cutoff, money


def quote_map(store) -> dict[int, PriceQuote]:
    """Fresh quotes for a store, keyed by ingredient id (one query)."""
    quotes = PriceQuote.objects.filter(
        store=store, observed_at__gte=fresh_price_cutoff()
    )
    return {quote.ingredient_id: quote for quote in quotes}


def price_coverage(store, ingredient_ids) -> dict:
    """How many of the given ingredients have a fresh quote at this store."""
    ids = list(dict.fromkeys(ingredient_ids))
    fresh = PriceQuote.objects.filter(
        store=store,
        ingredient_id__in=ids,
        observed_at__gte=fresh_price_cutoff(),
    )
    latest = fresh.order_by("-observed_at").values_list("observed_at", flat=True).first()
    return {
        "live": fresh.count(),
        "total": len(ids),
        "missing": max(len(ids) - fresh.count(), 0),
        "latest": latest,
        "has_live": fresh.exists(),
    }


def reprice_plan(plan, quotes=None) -> Decimal:
    """Recalculate stored meal and plan costs from current prices."""
    quotes = quote_map(plan.store) if quotes is None else quotes
    meals = plan.meals.select_related("recipe").prefetch_related(
        "recipe__recipe_ingredients__ingredient"
    )
    total = Decimal("0")
    for meal in meals:
        cost = meal.recipe.cost_for(plan.household_size, plan.store, quotes=quotes)
        total += cost
        if cost != meal.cost:
            meal.cost = cost
            meal.save(update_fields=["cost"])
    total = money(total)
    if total != plan.total_cost:
        plan.total_cost = total
        plan.save(update_fields=["total_cost"])
    return total


def reprice_plans(stores=None) -> int:
    """Re-price saved plans, optionally limited to some stores."""
    plans = Plan.objects.select_related("store")
    if stores:
        plans = plans.filter(store__in=stores)
    count = 0
    for plan in plans:
        reprice_plan(plan)
        count += 1
    return count
