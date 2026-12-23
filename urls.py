from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from . import api, views

urlpatterns = [
    path("", views.storefront, name="storefront"),
    path("tim-cay/", views.plant_finder, name="plant-finder"),
    path("gio-hang/", views.cart, name="cart"),
    path("gio-hang/cap-nhat/", views.update_cart, name="update-cart"),
    path("dat-hang/", views.checkout, name="checkout"),
    path("don-hang/", views.customer_orders, name="customer-orders"),
    path("don-hang/<int:order_id>/", views.customer_orders, name="customer-order"),
    path("don-hang/<int:order_id>/<slug:action>/", views.customer_action, name="customer-action"),
    path("khu-vuon/", views.garden, name="garden"),
    path("khu-vuon/3d/", views.garden_3d, name="garden-3d"),
    path("khu-vuon/cay/<int:entry_id>/kich-thuoc/", views.edit_plant_size, name="plant-size"),
    path("xu-ly-don/", views.staff_orders, name="staff-orders"),
    path("xu-ly-don/<int:order_id>/", views.staff_orders, name="staff-order"),
    path("xu-ly-don/<int:order_id>/<slug:action>/", views.staff_action, name="staff-action"),
    path("admin/", admin.site.urls),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(next_page="/login/"), name="logout"),
    path("api/catalog", api.catalog, name="catalog"),
    path("api/orders", api.place_order),
    path("api/me/orders", api.my_orders),
    path("api/me/orders/<int:order_id>", api.my_order),
    path("api/me/orders/<int:order_id>/revise", api.revise_order),
    path("api/me/orders/<int:order_id>/cancel", api.cancel_order),
    path("api/me/orders/<int:order_id>/pay-simulated", api.pay_simulated),
    path("api/me/orders/<int:order_id>/confirm-receipt", api.confirm_receipt),
    path("api/staff/orders", api.staff_orders),
    path("api/staff/orders/<int:order_id>/approve", api.approve_order),
    path("api/staff/orders/<int:order_id>/dispatch", api.dispatch_order),
    path("api/staff/orders/<int:order_id>/deliver", api.deliver_order),
    path("api/me/garden", api.my_garden, name="my-garden-api"),
]
