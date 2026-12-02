import random
from decimal import Decimal

from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import DIET_HELP, PlanForm
from .generator import (
    build_candidates,
    generate_week,
    shopping_list,
    swap_candidate,
)
from .models import DAYS, DIET_CHOICES, Plan, PlanMeal, Store, money
from .pricing import price_coverage


def _floor_spend(candidates, count=7):
    if not candidates:
        return Decimal("0")
    costs = sorted(candidate.cost for candidate in candidates)
    return money(costs[0] * count if len(costs) < count else sum(costs[:count]))


def _home_context(form=None):
    form = form or PlanForm()
    selected = form.data.getlist("cuisines") if form.is_bound else []
    return {
        "form": form,
        "stores": Store.objects.all(),
        "diet_options": [
            (value, label, DIET_HELP[value]) for value, label in DIET_CHOICES
        ],
        "selected_cuisines": selected,
        "recent_plans": Plan.objects.select_related("store")[:3],
    }


def home(request):
    return render(request, "planner/home.html", _home_context())


def plan_list(request):
    plans = Plan.objects.select_related("store").all()[:24]
    return render(request, "planner/plan_list.html", {"plans": plans})


@require_POST
def plan_create(request):
    form = PlanForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the highlighted fields and try again.")
        return render(
            request,
            "planner/home.html",
            _home_context(form),
            status=400,
        )

    data = form.cleaned_data
    store = data["store"]
    cuisines = data["cuisines"]
    candidates = build_candidates(
        store=store,
        household_size=data["household_size"],
        diet=data["diet"],
        cuisines=cuisines,
        dislikes=data["dislikes"],
    )
    seed = random.randrange(1, 2**31)
    week = generate_week(
        candidates,
        budget=data["budget"],
        cuisines=cuisines,
        seed=seed,
    )

    if not week.meals:
        messages.error(
            request,
            "We couldn't build a week from those choices. Try removing a "
            "dislike or allowing another cuisine.",
        )
        return render(request, "planner/home.html", _home_context(form))

    plan = Plan.objects.create(
        store=store,
        budget=data["budget"],
        household_size=data["household_size"],
        diet=data["diet"],
        cuisines=",".join(cuisines),
        dislikes=data["dislikes"],
        seed=seed,
        total_cost=week.total,
    )
    PlanMeal.objects.bulk_create(
        [
            PlanMeal(plan=plan, day=day, recipe=candidate.recipe, cost=candidate.cost)
            for day, candidate in enumerate(week.meals)
        ]
    )

    if week.warnings:
        messages.info(request, week.warnings[0])
    else:
        messages.success(
            request,
            f"Seven dinners planned for £{plan.total_cost:.2f} — "
            f"£{plan.difference:.2f} to spare.",
        )
    return redirect("plan_detail", pk=plan.pk)


def plan_detail(request, pk):
    plan = get_object_or_404(
        Plan.objects.select_related("store"), pk=pk
    )
    meals = list(
        plan.meals.select_related("recipe").prefetch_related(
            "recipe__recipe_ingredients__ingredient"
        )
    )
    basket = shopping_list(plan)
    shopping_total = money(sum((group["subtotal"] for group in basket), Decimal("0")))
    coverage = price_coverage(
        plan.store,
        [row["ingredient"].pk for group in basket for row in group["items"]],
    )

    candidates = build_candidates(
        store=plan.store,
        household_size=plan.household_size,
        diet=plan.diet,
        cuisines=plan.cuisine_list,
        dislikes=plan.dislikes,
    )
    floor = _floor_spend(candidates)

    warnings = []
    if plan.is_over_budget:
        warnings.append(
            f"This week is £{plan.total_cost - plan.budget:.2f} over budget. "
            f"The leanest possible week for these filters is about £{floor:.2f}."
        )
    if len(meals) < len(DAYS):
        warnings.append("Some nights still need a dinner — swap or shuffle to fill them.")

    avg_kcal = round(sum(meal.recipe.kcal for meal in meals) / len(meals)) if meals else 0
    avg_protein = (
        round(sum(meal.recipe.protein_g for meal in meals) / len(meals)) if meals else 0
    )

    context = {
        "plan": plan,
        "meals": meals,
        "basket": basket,
        "shopping_total": shopping_total,
        "coverage": coverage,
        "difference": plan.difference,
        "warnings": warnings,
        "floor_spend": floor,
        "avg_kcal": avg_kcal,
        "avg_protein": avg_protein,
        "diet_label": dict(DIET_CHOICES).get(plan.diet, plan.diet),
    }
    return render(request, "planner/plan_detail.html", context)


@require_POST
def plan_shuffle(request, pk):
    plan = get_object_or_404(Plan.objects.select_related("store"), pk=pk)
    candidates = build_candidates(
        store=plan.store,
        household_size=plan.household_size,
        diet=plan.diet,
        cuisines=plan.cuisine_list,
        dislikes=plan.dislikes,
    )
    seed = random.randrange(1, 2**31)
    week = generate_week(
        candidates,
        budget=plan.budget,
        cuisines=plan.cuisine_list,
        seed=seed,
    )
    if not week.meals:
        messages.error(request, "We couldn't rebuild that week — try a new plan.")
        return redirect("plan_detail", pk=plan.pk)

    plan.meals.all().delete()
    PlanMeal.objects.bulk_create(
        [
            PlanMeal(plan=plan, day=day, recipe=candidate.recipe, cost=candidate.cost)
            for day, candidate in enumerate(week.meals)
        ]
    )
    plan.seed = seed
    plan.total_cost = week.total
    plan.save(update_fields=["seed", "total_cost"])
    messages.success(request, "Fresh week, same budget and preferences.")
    return redirect("plan_detail", pk=plan.pk)


@require_POST
def meal_swap(request, pk, meal_id):
    plan = get_object_or_404(Plan.objects.select_related("store"), pk=pk)
    meal = get_object_or_404(plan.meals.select_related("recipe"), pk=meal_id)
    candidates = build_candidates(
        store=plan.store,
        household_size=plan.household_size,
        diet=plan.diet,
        cuisines=plan.cuisine_list,
        dislikes=plan.dislikes,
    )
    replacement = swap_candidate(
        candidates,
        plan=plan,
        meal=meal,
        budget=plan.budget,
        seed=random.randrange(1, 2**31),
    )
    if replacement is None:
        messages.info(
            request,
            "There isn't another dinner that fits your filters. Try a new week.",
        )
        return redirect("plan_detail", pk=plan.pk)

    meal.recipe = replacement.recipe
    meal.cost = replacement.cost
    meal.save(update_fields=["recipe", "cost"])

    total = plan.meals.aggregate(total=Sum("cost"))["total"] or Decimal("0")
    plan.total_cost = money(total)
    plan.save(update_fields=["total_cost"])

    messages.success(
        request,
        f"{meal.day_name} is now {replacement.recipe.name} — "
        f"£{replacement.cost:.2f} for {plan.household_size}.",
    )
    return redirect("plan_detail", pk=plan.pk)
