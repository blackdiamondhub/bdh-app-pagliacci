from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="pagliacci"),
    path("api/menu/", views.menu, name="pagliacci_menu"),
    path("api/token/", views.token, name="pagliacci_token"),
    path("api/price/", views.price, name="pagliacci_price"),
    path("api/quote/", views.quote, name="pagliacci_quote"),
    path("api/slots/", views.slots, name="pagliacci_slots"),
    path("api/place/", views.place, name="pagliacci_place"),
    path("draft/", views.draft, name="pagliacci_draft"),
    path("confirm/<str:token>/", views.confirm, name="pagliacci_confirm"),
    path("api/confirm/<str:token>/", views.confirm_place, name="pagliacci_confirm_place"),
]
