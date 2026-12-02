from decimal import Decimal

from django import forms

from .models import CUISINES, DIET_CHOICES, Store

DIET_HELP = {
    "omnivore": "No restrictions",
    "pescatarian": "Fish, but no meat",
    "vegetarian": "No meat or fish",
    "vegan": "Plant-based only",
}

HOUSEHOLD_CHOICES = [
    (1, "1 person"),
    (2, "2 people"),
    (3, "3 people"),
    (4, "4 people"),
    (5, "5 people"),
    (6, "6 people"),
]


class PlanForm(forms.Form):
    budget = forms.DecimalField(
        label="Weekly dinner budget",
        max_value=Decimal("500"),
        initial=Decimal("50"),
        max_digits=6,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={
                "step": "1",
                "min": "15",
                "max": "500",
                "inputmode": "decimal",
                "class": "budget-input",
                "aria-describedby": "budget-help",
            }
        ),
        help_text="Just for the seven dinners — not the whole weekly shop.",
    )
    household_size = forms.TypedChoiceField(
        label="Cooking for",
        choices=HOUSEHOLD_CHOICES,
        coerce=int,
        initial=2,
        widget=forms.Select(attrs={"class": "select-input"}),
    )
    store = forms.ModelChoiceField(
        label="Where do you shop?",
        queryset=Store.objects.none(),
        empty_label=None,
        widget=forms.RadioSelect,
    )
    diet = forms.ChoiceField(
        label="Anything you don't eat?",
        choices=DIET_CHOICES,
        initial="omnivore",
        widget=forms.RadioSelect,
    )
    cuisines = forms.MultipleChoiceField(
        label="Cuisines you fancy",
        choices=[(cuisine, cuisine) for cuisine in CUISINES],
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    dislikes = forms.CharField(
        label="Anything to avoid?",
        required=False,
        max_length=200,
        widget=forms.TextInput(
            attrs={
                "placeholder": "mushrooms, blue cheese, spicy food",
                "autocomplete": "off",
                "class": "text-input",
            }
        ),
        help_text="Comma-separated. We'll keep these out of every dinner.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["store"].queryset = Store.objects.all()
        self.fields["store"].label_from_instance = lambda store: store.name

    def clean_dislikes(self):
        raw = self.cleaned_data.get("dislikes", "")
        words = [word.strip() for word in raw.split(",") if word.strip()]
        return ", ".join(words[:12])

    def clean_budget(self):
        budget = self.cleaned_data["budget"]
        if budget < Decimal("15"):
            raise forms.ValidationError("£15 a week is the minimum we can plan around.")
        return budget
