"""Domain models for the meal planner."""

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

MONEY = Decimal("0.01")

DAYS = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]

# Lower rank == more restrictive. A shopper picking "vegetarian" can eat
# anything with rank <= 1 (vegan + vegetarian recipes).
DIET_RANK = {"vegan": 0, "vegetarian": 1, "pescatarian": 2, "omnivore": 3}

DIET_CHOICES = [
    ("omnivore", "Everything"),
    ("pescatarian", "Pescatarian"),
    ("vegetarian", "Vegetarian"),
    ("vegan", "Vegan"),
]

CUISINES = [
    "British",
    "Italian",
    "Indian",
    "Mexican",
    "East Asian",
    "Middle Eastern",
    "Mediterranean",
]

INGREDIENT_CATEGORIES = [
    ("produce", "Fruit & veg"),
    ("protein", "Meat, fish & pulses"),
    ("dairy", "Dairy & eggs"),
    ("bakery", "Bread & pasta"),
    ("pantry", "Cupboard"),
    ("frozen", "Frozen"),
]

UNIT_PLURALS = {
    "each": "",
    "clove": "cloves",
    "tin": "tins",
    "pack": "packs",
    "bunch": "bunches",
    "loaf": "loaves",
    "g": "g",
    "ml": "ml",
}


def money(value) -> Decimal:
    """Round a value to pounds and pence."""
    return Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def fresh_price_cutoff(now=None):
    """Quotes older than this fall back to the store-adjusted estimate."""
    max_age = int(getattr(settings, "PRICE_QUOTE_MAX_AGE_DAYS", 30))
    return (now or timezone.now()) - timedelta(days=max_age)


class Store(models.Model):
    name = models.CharField(max_length=60, unique=True)
    slug = models.SlugField(max_length=60, unique=True, blank=True)
    # Multiplier applied to our baseline ingredient prices.
    price_index = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("1.00"))
    colour = models.CharField(max_length=7, default="#1f5c43")
    tagline = models.CharField(max_length=120, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    @property
    def price_delta(self) -> int:
        """Percentage difference from our baseline basket."""
        return int(round((self.price_index - 1) * 100))

    @property
    def price_note(self) -> str:
        delta = self.price_delta
        if delta == 0:
            return "baseline prices"
        if delta < 0:
            return f"{abs(delta)}% cheaper than average"
        return f"{delta}% pricier than average"


class Ingredient(models.Model):
    name = models.CharField(max_length=80, unique=True)
    category = models.CharField(max_length=20, choices=INGREDIENT_CATEGORIES, default="pantry")
    unit = models.CharField(max_length=12, default="g")
    price_per_unit = models.DecimalField(max_digits=8, decimal_places=5)

    class Meta:
        ordering = ["category", "name"]

    def __str__(self):
        return self.name

    def effective_price(self, store, quotes=None) -> Decimal:
        """Price per ingredient unit at a store.

        Uses a fresh imported quote when one exists, otherwise the ingredient's
        baseline price adjusted by the store's basket index.
        """
        quote = quotes.get(self.pk) if quotes is not None else None
        if quotes is None:
            quote = (
                self.price_quotes.filter(
                    store=store, observed_at__gte=fresh_price_cutoff()
                )
                .order_by("-observed_at")
                .first()
            )
        if quote is not None:
            return quote.unit_price
        return self.price_per_unit * store.price_index


class Recipe(models.Model):
    name = models.CharField(max_length=120, unique=True)
    slug = models.SlugField(max_length=140, unique=True, blank=True)
    emoji = models.CharField(max_length=8, default="🍽️")
    cuisine = models.CharField(max_length=30, choices=[(c, c) for c in CUISINES])
    diet = models.CharField(max_length=20, choices=DIET_CHOICES, default="omnivore")
    description = models.CharField(max_length=240, blank=True)
    steps = models.TextField(help_text="One step per line.")
    prep_minutes = models.PositiveSmallIntegerField(default=10)
    cook_minutes = models.PositiveSmallIntegerField(default=20)
    kcal = models.PositiveSmallIntegerField(default=0, help_text="Approx. kcal per serving")
    protein_g = models.PositiveSmallIntegerField(default=0, help_text="Approx. grams of protein per serving")
    base_servings = models.PositiveSmallIntegerField(default=2)
    tags = models.CharField(max_length=120, blank=True, help_text="Comma-separated: quick, comfort, budget…")
    ingredients = models.ManyToManyField(Ingredient, through="RecipeIngredient", related_name="recipes")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    @property
    def total_minutes(self) -> int:
        return self.prep_minutes + self.cook_minutes

    @property
    def tag_list(self) -> list[str]:
        return [tag.strip() for tag in self.tags.split(",") if tag.strip()]

    @property
    def step_list(self) -> list[str]:
        return [line.strip() for line in self.steps.splitlines() if line.strip()]

    def ingredient_cost(self, store=None, quotes=None) -> Decimal:
        """Cost of the whole recipe, using live prices when a store is given."""
        total = Decimal("0")
        for item in self.recipe_ingredients.all():
            price = (
                item.ingredient.effective_price(store, quotes)
                if store is not None
                else item.ingredient.price_per_unit
            )
            total += item.quantity * price
        return money(total)

    def cost_per_serving(self, store=None, quotes=None) -> Decimal:
        return money(self.ingredient_cost(store, quotes) / Decimal(self.base_servings))

    def cost_for(self, household_size: int, store: Store, quotes=None) -> Decimal:
        """What this dinner costs to put on the table for the household."""
        per_head = self.cost_per_serving(store, quotes)
        return money(per_head * Decimal(household_size))


class RecipeIngredient(models.Model):
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name="recipe_ingredients")
    ingredient = models.ForeignKey(Ingredient, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=8, decimal_places=2)
    note = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["ingredient__category", "ingredient__name"]
        unique_together = [("recipe", "ingredient")]

    def __str__(self):
        return f"{self.quantity} {self.ingredient.unit} {self.ingredient.name}"


class Plan(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="plans")
    budget = models.DecimalField(max_digits=7, decimal_places=2)
    household_size = models.PositiveSmallIntegerField(default=2)
    diet = models.CharField(max_length=20, choices=DIET_CHOICES, default="omnivore")
    cuisines = models.CharField(max_length=240, blank=True, help_text="Comma-separated")
    dislikes = models.CharField(max_length=240, blank=True)
    seed = models.BigIntegerField(default=0)
    total_cost = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.store} plan · £{self.budget} · {self.created_at:%d %b %Y}"

    @property
    def cuisine_list(self) -> list[str]:
        return [c.strip() for c in self.cuisines.split(",") if c.strip()]

    @property
    def dislike_list(self) -> list[str]:
        return [d.strip() for d in self.dislikes.split(",") if d.strip()]

    @property
    def difference(self) -> Decimal:
        """Positive means under budget, negative means over."""
        return money(self.budget - self.total_cost)

    @property
    def is_over_budget(self) -> bool:
        return self.total_cost > self.budget

    @property
    def over_budget_amount(self) -> Decimal:
        return money(max(Decimal("0"), self.total_cost - self.budget))

    @property
    def budget_percentage(self) -> int:
        if not self.budget:
            return 0
        return min(100, int(round(self.total_cost / self.budget * 100)))

    @property
    def cost_per_head(self) -> Decimal:
        meals = self.meals.count() or 7
        return money(self.total_cost / Decimal(meals * self.household_size))


class PlanMeal(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.CASCADE, related_name="meals")
    day = models.PositiveSmallIntegerField()
    recipe = models.ForeignKey(Recipe, on_delete=models.PROTECT, related_name="plan_meals")
    cost = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))

    class Meta:
        ordering = ["day"]
        unique_together = [("plan", "day")]

    def __str__(self):
        return f"{self.day_name}: {self.recipe.name}"

    @property
    def day_name(self) -> str:
        return DAYS[self.day % len(DAYS)]

    @property
    def cost_per_head(self) -> Decimal:
        household = self.plan.household_size or 1
        return money(self.cost / Decimal(household))


class PriceQuote(models.Model):
    """A price imported from a retailer export for one ingredient at one store."""

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="price_quotes")
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE, related_name="price_quotes")
    # Price for one of the ingredient's units (per g, per ml, per tin, …).
    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=5,
        validators=[MinValueValidator(Decimal("0.00001"))],
    )
    observed_at = models.DateTimeField(default=timezone.now, db_index=True)
    source = models.CharField(max_length=120, default="csv")
    product_name = models.CharField(max_length=200, blank=True)
    imported_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-observed_at"]
        unique_together = [("store", "ingredient")]
        indexes = [models.Index(fields=["store", "observed_at"])]

    def __str__(self):
        return f"{self.ingredient} @ {self.store}: £{self.unit_price}/{self.ingredient.unit}"

    @property
    def is_fresh(self) -> bool:
        return self.observed_at >= fresh_price_cutoff()
