from django.contrib import admin

from .models import (
    Ingredient,
    Plan,
    PlanMeal,
    PriceQuote,
    Recipe,
    RecipeIngredient,
    Store,
)


class RecipeIngredientInline(admin.TabularInline):
    model = RecipeIngredient
    extra = 1
    autocomplete_fields = ["ingredient"]


@admin.register(Store)
class StoreAdmin(admin.ModelAdmin):
    list_display = ("name", "price_index", "price_note", "sort_order")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "unit", "price_per_unit")
    list_filter = ("category",)
    search_fields = ("name",)


@admin.register(Recipe)
class RecipeAdmin(admin.ModelAdmin):
    list_display = ("name", "emoji", "cuisine", "diet", "total_minutes", "kcal", "protein_g")
    list_filter = ("cuisine", "diet")
    search_fields = ("name", "ingredients__name")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [RecipeIngredientInline]


class PlanMealInline(admin.TabularInline):
    model = PlanMeal
    extra = 0


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("__str__", "store", "budget", "total_cost", "household_size", "created_at")
    list_filter = ("store", "diet")
    inlines = [PlanMealInline]


@admin.register(PlanMeal)
class PlanMealAdmin(admin.ModelAdmin):
    list_display = ("plan", "day_name", "recipe", "cost")
    list_filter = ("plan__store",)


@admin.register(PriceQuote)
class PriceQuoteAdmin(admin.ModelAdmin):
    list_display = (
        "ingredient",
        "store",
        "unit_price",
        "observed_at",
        "source",
        "is_fresh",
    )
    list_filter = ("store", "source")
    search_fields = ("ingredient__name", "product_name")
    autocomplete_fields = ("ingredient",)
    date_hierarchy = "observed_at"
    list_select_related = ("store", "ingredient")

    @admin.display(boolean=True, description="Live")
    def is_fresh(self, obj):
        return obj.is_fresh
