from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="pizza"),
    path("api/menu/", views.menu, name="pizza_menu"),
    path("api/token/", views.token, name="pizza_token"),
    path("api/price/", views.price, name="pizza_price"),
    path("api/quote/", views.quote, name="pizza_quote"),
    path("api/slots/", views.slots, name="pizza_slots"),
    path("api/place/", views.place, name="pizza_place"),
    path("confirm/<str:token>/", views.confirm, name="pizza_confirm"),
    path("api/confirm/<str:token>/", views.confirm_place, name="pizza_confirm_place"),
]
