import io
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .generator import (
    build_candidates,
    format_quantity,
    generate_week,
    parse_dislikes,
    shopping_list,
)
from .models import (
    DIET_RANK,
    Ingredient,
    Plan,
    PlanMeal,
    PriceQuote,
    Recipe,
    Store,
    money,
)
from .pricing import price_coverage, reprice_plan


def seed():
    call_command("seed_mealplan", stdout=io.StringIO())


class CatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()

    def test_seed_creates_a_full_catalogue(self):
        self.assertEqual(Store.objects.count(), 9)
        self.assertGreaterEqual(Recipe.objects.count(), 30)
        for recipe in Recipe.objects.prefetch_related("recipe_ingredients"):
            self.assertTrue(recipe.recipe_ingredients.exists(), recipe.name)
            self.assertGreater(recipe.cost_per_serving(), Decimal("0.5"), recipe.name)

    def test_store_price_notes(self):
        self.assertEqual(Store.objects.get(slug="aldi").price_delta, -14)
        self.assertEqual(Store.objects.get(slug="tesco").price_note, "baseline prices")
        self.assertIn("pricier", Store.objects.get(slug="waitrose").price_note)

    def test_costs_scale_with_household_and_store(self):
        recipe = Recipe.objects.get(name="Chickpea & spinach curry")
        one = recipe.cost_for(1, Store.objects.get(slug="tesco"))
        four = recipe.cost_for(4, Store.objects.get(slug="tesco"))
        aldi_four = recipe.cost_for(4, Store.objects.get(slug="aldi"))
        self.assertAlmostEqual(float(four), float(one) * 4, delta=0.03)
        self.assertLess(aldi_four, four)

    def test_parse_dislikes(self):
        self.assertEqual(
            parse_dislikes("mushrooms, blue cheese and spicy food"),
            ["mushrooms", "blue cheese", "spicy food"],
        )


class FilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.store = Store.objects.get(slug="tesco")

    def candidates(self, diet="omnivore", cuisines=(), dislikes=""):
        return build_candidates(
            store=self.store,
            household_size=2,
            diet=diet,
            cuisines=list(cuisines),
            dislikes=dislikes,
        )

    def test_vegan_only_returns_vegan_recipes(self):
        candidates = self.candidates(diet="vegan")
        self.assertTrue(candidates)
        for candidate in candidates:
            self.assertEqual(candidate.recipe.diet, "vegan")

    def test_vegetarian_excludes_meat_and_fish(self):
        for candidate in self.candidates(diet="vegetarian"):
            self.assertLessEqual(DIET_RANK[candidate.recipe.diet], DIET_RANK["vegetarian"])

    def test_fish_dislike_matches_synonyms(self):
        candidates = self.candidates(dislikes="fish")
        names = {candidate.recipe.name for candidate in candidates}
        self.assertNotIn("Salmon & potato traybake", names)
        self.assertNotIn("Prawn & pea risotto", names)
        self.assertIn("Chicken tikka masala", names)

    def test_meat_dislike_removes_all_meat_recipes(self):
        names = {candidate.recipe.name for candidate in self.candidates(dislikes="meat")}
        for meaty in (
            "Chicken tikka masala",
            "Beef & bean chilli",
            "Sausage & lentil casserole",
            "Cottage pie",
        ):
            self.assertNotIn(meaty, names)

    def test_mushroom_dislike(self):
        names = {candidate.recipe.name for candidate in self.candidates(dislikes="mushrooms")}
        self.assertNotIn("Mushroom & lentil bolognese", names)

    def test_dislike_removes_every_matching_ingredient(self):
        candidates = self.candidates(dislikes="chickpea")
        self.assertTrue(candidates)
        for candidate in candidates:
            ingredient_names = [item.ingredient.name for item in candidate.recipe.recipe_ingredients.all()]
            self.assertFalse(any("chickpea" in name for name in ingredient_names))


class GeneratorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.store = Store.objects.get(slug="tesco")
        cls.candidates = build_candidates(
            store=cls.store, household_size=2, diet="omnivore", cuisines=[], dislikes=""
        )

    def test_generous_budget_fills_seven_unique_dinners(self):
        week = generate_week(self.candidates, budget=Decimal("200"), seed=7)
        self.assertEqual(len(week.meals), 7)
        self.assertEqual(len({meal.recipe_id for meal in week.meals}), 7)
        self.assertLessEqual(week.total, Decimal("200"))
        self.assertEqual(week.warnings, [])

    def test_generation_is_deterministic_for_a_seed(self):
        first = generate_week(self.candidates, budget=Decimal("80"), seed=42)
        second = generate_week(self.candidates, budget=Decimal("80"), seed=42)
        self.assertEqual(
            [meal.recipe_id for meal in first.meals],
            [meal.recipe_id for meal in second.meals],
        )

    def test_tight_budget_returns_cheapest_week_with_warning(self):
        week = generate_week(self.candidates, budget=Decimal("200"), seed=1)
        floor = week.floor_spend
        tight = generate_week(self.candidates, budget=floor - Decimal("10"), seed=1)
        self.assertEqual(len(tight.meals), 7)
        self.assertTrue(tight.warnings)
        self.assertGreaterEqual(tight.total, floor - Decimal("0.01"))

    def test_cuisine_preferences_are_respected_when_possible(self):
        week = generate_week(
            self.candidates,
            budget=Decimal("200"),
            cuisines=["Indian"],
            seed=5,
        )
        cuisines = [meal.recipe.cuisine for meal in week.meals]
        self.assertGreaterEqual(cuisines.count("Indian"), 2)

    def test_shopping_list_matches_plan_total(self):
        week = generate_week(self.candidates, budget=Decimal("90"), seed=11)
        plan = Plan.objects.create(
            store=self.store,
            budget=Decimal("90"),
            household_size=2,
            diet="omnivore",
            seed=11,
            total_cost=week.total,
        )
        PlanMeal.objects.bulk_create(
            [
                PlanMeal(plan=plan, day=day, recipe=meal.recipe, cost=meal.cost)
                for day, meal in enumerate(week.meals)
            ]
        )
        basket = shopping_list(plan)
        self.assertTrue(basket)
        total = money(sum(group["subtotal"] for group in basket))
        self.assertAlmostEqual(float(total), float(plan.total_cost), delta=0.3)

    def test_format_quantity_reads_naturally(self):
        self.assertEqual(format_quantity(Decimal("1500"), "g"), "1.5 kg")
        self.assertEqual(format_quantity(Decimal("400"), "g"), "400 g")
        self.assertEqual(format_quantity(Decimal("2"), "tin"), "2 tins")
        self.assertEqual(format_quantity(Decimal("1"), "each"), "1")
        self.assertEqual(format_quantity(Decimal("2.5"), "onion"), "2.5 onions")


class ViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.store = Store.objects.get(slug="tesco")

    def post_plan(self, **overrides):
        data = {
            "budget": "80",
            "household_size": "2",
            "store": str(self.store.pk),
            "diet": "omnivore",
            "cuisines": ["Italian", "Indian"],
            "dislikes": "mushrooms",
        }
        data.update(overrides)
        return self.client.post(reverse("plan_create"), data)

    def test_home_page_renders(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Seven dinners")
        self.assertContains(response, "Tesco")

    def test_invalid_budget_is_rejected(self):
        response = self.post_plan(budget="5")
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "minimum we can plan around", status_code=400)

    def test_create_plan_builds_a_full_week(self):
        response = self.post_plan()
        self.assertEqual(response.status_code, 302)
        plan = Plan.objects.latest("created_at")
        self.assertEqual(plan.meals.count(), 7)
        self.assertEqual(
            list(plan.meals.values_list("day", flat=True)), [0, 1, 2, 3, 4, 5, 6]
        )
        self.assertLessEqual(plan.total_cost, plan.budget)
        self.assertNotIn("mushroom", " ".join(m.recipe.name.lower() for m in plan.meals.all()))

        detail = self.client.get(reverse("plan_detail", args=[plan.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Shopping list")
        self.assertContains(detail, plan.store.name)

    def test_meal_swap_changes_the_recipe(self):
        self.post_plan()
        plan = Plan.objects.latest("created_at")
        meal = plan.meals.first()
        original = meal.recipe_id
        response = self.client.post(
            reverse("meal_swap", args=[plan.pk, meal.pk]), follow=True
        )
        self.assertEqual(response.status_code, 200)
        meal.refresh_from_db()
        self.assertNotEqual(meal.recipe_id, original)
        plan.refresh_from_db()
        self.assertEqual(
            plan.total_cost,
            money(sum(m.cost for m in plan.meals.all())),
        )

    def test_shuffle_rebuilds_seven_dinners(self):
        self.post_plan()
        plan = Plan.objects.latest("created_at")
        old_seed = plan.seed
        response = self.client.post(
            reverse("plan_shuffle", args=[plan.pk]), follow=True
        )
        self.assertEqual(response.status_code, 200)
        plan.refresh_from_db()
        self.assertEqual(plan.meals.count(), 7)
        self.assertNotEqual(plan.seed, old_seed)

    def test_plan_list_shows_saved_plans(self):
        self.post_plan()
        response = self.client.get(reverse("plan_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Tesco")


class PriceImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.tesco = Store.objects.get(slug="tesco")
        cls.aldi = Store.objects.get(slug="aldi")
        cls.chicken = Ingredient.objects.get(name="chicken thigh")

    def write_csv(self, rows, header="store,ingredient,unit_price"):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8", newline=""
        )
        handle.write(header + "\n")
        for row in rows:
            handle.write(row + "\n")
        handle.close()
        self.addCleanup(Path(handle.name).unlink)
        return handle.name

    def import_prices(self, path, *args, **kwargs):
        out = io.StringIO()
        call_command("import_prices", path, *args, stdout=out, **kwargs)
        return out.getvalue()

    def test_unit_price_row_is_stored(self):
        path = self.write_csv(["Tesco,chicken thigh,0.0075"])
        self.import_prices(path, "--source", "test-export")

        quote = PriceQuote.objects.get(store=self.tesco, ingredient=self.chicken)
        self.assertEqual(quote.unit_price, Decimal("0.00750"))
        self.assertEqual(quote.source, "test-export")
        self.assertTrue(quote.is_fresh)

    def test_pack_price_is_converted_to_ingredient_unit(self):
        path = self.write_csv(
            [
                "Tesco,chicken thigh,3.50,500,g",
                "Tesco,olive oil,4.20,1.2,l",
            ],
            header="store,ingredient,pack_price,pack_size,pack_unit",
        )
        self.import_prices(path)

        chicken = PriceQuote.objects.get(store=self.tesco, ingredient=self.chicken)
        self.assertAlmostEqual(float(chicken.unit_price), 0.007, places=5)
        oil = PriceQuote.objects.get(
            store=self.tesco, ingredient=Ingredient.objects.get(name="olive oil")
        )
        # 4.20 per 1.2 kg is 0.0035 per ml.
        self.assertAlmostEqual(float(oil.unit_price), 0.0035, places=5)

    def test_reimport_updates_the_existing_quote(self):
        path = self.write_csv(["Tesco,chicken thigh,0.0075"])
        self.import_prices(path)
        newer = self.write_csv(["Tesco,chicken thigh,0.0090"])
        self.import_prices(newer)

        self.assertEqual(PriceQuote.objects.count(), 1)
        self.assertEqual(
            PriceQuote.objects.get().unit_price, Decimal("0.00900")
        )

    def test_unknown_rows_are_reported_but_valid_rows_import(self):
        path = self.write_csv(
            ["Tesco,chicken thigh,0.0075", "Tesco,unicorn steak,9.99"]
        )
        output = self.import_prices(path)

        self.assertIn("unknown ingredient", output)
        self.assertEqual(PriceQuote.objects.count(), 1)
        self.assertTrue(
            PriceQuote.objects.filter(store=self.tesco, ingredient=self.chicken).exists()
        )

    def test_strict_mode_raises_after_importing_valid_rows(self):
        path = self.write_csv(["Tesco,chicken thigh,0.0075", "Tesco,unicorn steak,9.99"])
        with self.assertRaises(CommandError):
            self.import_prices(path, "--strict")
        self.assertEqual(PriceQuote.objects.count(), 1)

    def test_unknown_store_is_an_error(self):
        path = self.write_csv(["Narnia,chicken thigh,0.0075"])
        output = self.import_prices(path)
        self.assertIn("unknown store", output)
        self.assertEqual(PriceQuote.objects.count(), 0)

    def test_dry_run_writes_nothing(self):
        path = self.write_csv(["Tesco,chicken thigh,0.0075"])
        output = self.import_prices(path, "--dry-run")
        self.assertIn("DRY RUN", output)
        self.assertEqual(PriceQuote.objects.count(), 0)

    def test_older_quote_does_not_replace_a_newer_one(self):
        fresh = timezone.now()
        old = fresh - timedelta(days=90)
        header = "store,ingredient,unit_price,observed_at"
        path = self.write_csv(
            [f"Tesco,chicken thigh,0.0075,{fresh:%Y-%m-%d}"], header=header
        )
        self.import_prices(path)
        older = self.write_csv(
            [f"Tesco,chicken thigh,0.0010,{old:%Y-%m-%d}"], header=header
        )
        output = self.import_prices(older)

        self.assertIn("older than the stored quote", output)
        self.assertEqual(
            PriceQuote.objects.get().unit_price, Decimal("0.00750")
        )

    @override_settings(PRICE_QUOTE_MAX_AGE_DAYS=30)
    def test_stale_quote_falls_back_to_the_estimate(self):
        old = timezone.now() - timedelta(days=60)
        PriceQuote.objects.create(
            store=self.tesco,
            ingredient=self.chicken,
            unit_price=Decimal("10"),
            observed_at=old,
        )
        self.assertEqual(
            self.chicken.effective_price(self.tesco),
            self.chicken.price_per_unit * self.tesco.price_index,
        )

    def test_fresh_quote_overrides_the_estimate(self):
        PriceQuote.objects.create(
            store=self.tesco,
            ingredient=self.chicken,
            unit_price=Decimal("0.02"),
        )
        self.assertEqual(
            self.chicken.effective_price(self.tesco), Decimal("0.02000")
        )

    def test_import_reprices_saved_plans(self):
        recipe = Recipe.objects.get(name="Chicken tikka masala")
        plan = Plan.objects.create(
            store=self.tesco,
            budget=Decimal("80"),
            household_size=2,
            diet="omnivore",
            seed=1,
            total_cost=recipe.cost_for(2, self.tesco),
        )
        PlanMeal.objects.create(
            plan=plan, day=0, recipe=recipe, cost=plan.total_cost
        )
        before = plan.total_cost

        path = self.write_csv(["Tesco,chicken thigh,0.0500"])
        self.import_prices(path)

        plan.refresh_from_db()
        self.assertGreater(plan.total_cost, before)
        self.assertEqual(
            plan.total_cost, money(sum(meal.cost for meal in plan.meals.all()))
        )

    def test_price_coverage_counts_fresh_quotes_only(self):
        fresh = self.chicken
        stale = Ingredient.objects.get(name="olive oil")
        PriceQuote.objects.create(
            store=self.tesco, ingredient=fresh, unit_price=Decimal("0.01")
        )
        PriceQuote.objects.create(
            store=self.tesco,
            ingredient=stale,
            unit_price=Decimal("0.01"),
            observed_at=timezone.now() - timedelta(days=90),
        )
        coverage = price_coverage(self.tesco, [fresh.pk, stale.pk])
        self.assertEqual(coverage["live"], 1)
        self.assertEqual(coverage["total"], 2)
        self.assertEqual(coverage["missing"], 1)
        self.assertTrue(coverage["has_live"])

    def test_plan_detail_marks_live_prices(self):
        response = self.client.post(
            reverse("plan_create"),
            {
                "budget": "80",
                "household_size": "2",
                "store": str(self.tesco.pk),
                "diet": "omnivore",
                "cuisines": [],
                "dislikes": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        plan = Plan.objects.latest("created_at")
        ingredient = (
            plan.meals.select_related("recipe")
            .first()
            .recipe.recipe_ingredients.first()
            .ingredient
        )
        PriceQuote.objects.create(
            store=self.tesco, ingredient=ingredient, unit_price=Decimal("0.01")
        )

        detail = self.client.get(reverse("plan_detail", args=[plan.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "priced live")
        self.assertContains(detail, "live-dot")


class RepriceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seed()
        cls.store = Store.objects.get(slug="tesco")

    def test_reprice_plan_uses_current_quotes(self):
        recipe = Recipe.objects.get(name="Chickpea & spinach curry")
        plan = Plan.objects.create(
            store=self.store,
            budget=Decimal("80"),
            household_size=2,
            diet="omnivore",
            seed=1,
            total_cost=recipe.cost_for(2, self.store),
        )
        PlanMeal.objects.create(plan=plan, day=0, recipe=recipe, cost=plan.total_cost)
        ingredient = recipe.recipe_ingredients.first().ingredient
        PriceQuote.objects.create(
            store=self.store,
            ingredient=ingredient,
            unit_price=ingredient.price_per_unit * Decimal("2"),
        )

        total = reprice_plan(plan)
        self.assertGreater(total, Decimal("0"))
        plan.refresh_from_db()
        self.assertEqual(plan.total_cost, total)
