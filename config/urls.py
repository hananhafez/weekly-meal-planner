from django.contrib import admin
from django.urls import path

from planner import views

urlpatterns = [
    path("", views.home, name="home"),
    path("plans/", views.plan_list, name="plan_list"),
    path("plans/new/", views.plan_create, name="plan_create"),
    path("plans/<int:pk>/", views.plan_detail, name="plan_detail"),
    path("plans/<int:pk>/shuffle/", views.plan_shuffle, name="plan_shuffle"),
    path(
        "plans/<int:pk>/meals/<int:meal_id>/swap/",
        views.meal_swap,
        name="meal_swap",
    ),
    path("admin/", admin.site.urls),
]
