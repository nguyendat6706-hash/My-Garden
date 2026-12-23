import json
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.views.csrf import csrf_failure as default_csrf_failure
from django.views.decorators.cache import never_cache

from . import orders
from .garden import garden_items
from .models import Inventory, Order
from .orders import OrderError, Status


def csrf_failure(request, reason=""):
    if not request.path.startswith("/api/"):
        return default_csrf_failure(request, reason)
    return JsonResponse({"code": "csrf_failed", "message": "Phiên hoặc mã CSRF không hợp lệ."}, status=403)


def fulfillment_granted(user):
    permission = {"content_type__app_label": "mygarden", "codename": "fulfill_order"}
    return (user.user_permissions.filter(**permission).exists()
            or user.groups.filter(**{f"permissions__{name}": value for name, value in permission.items()}).exists())


def endpoint(*methods, role="customer", simulation=False):
    def decorate(view):
        @never_cache
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                if request.method not in methods:
                    response = JsonResponse({"code": "method_not_allowed"}, status=405)
                    response["Allow"] = ", ".join(methods)
                    return response
                if role != "public" and not request.user.is_authenticated:
                    raise OrderError("login_required", "Vui lòng đăng nhập.", 401)
                if role == "staff" and not fulfillment_granted(request.user):
                    raise OrderError("forbidden", "Bạn không có quyền xử lý đơn.", 403)
                if simulation and not settings.SIMULATION_ENABLED:
                    raise OrderError("not_found", "Không tìm thấy tác vụ.", 404)
                orders.expire_due()
                return view(request, *args, **kwargs)
            except OrderError as error:
                return JsonResponse({"code": error.code, "message": str(error), **error.details},
                                    status=error.status)
        return wrapped
    return decorate


def json_body(request):
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeError):
        payload = None
    if not isinstance(payload, dict):
        raise OrderError("invalid_json", "Nội dung phải là đối tượng JSON hợp lệ.", 400)
    return payload


def request_key(request):
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key or len(key) > 100:
        raise OrderError("invalid_key", "Cần Idempotency-Key dài từ 1 đến 100 ký tự.", 400)
    return key


def requested_lines(payload):
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines:
        raise OrderError("invalid_lines", "Đơn phải có ít nhất một dòng hàng.", 400)
    requested = {}
    for line in lines:
        if not isinstance(line, dict):
            raise OrderError("invalid_lines", "Dòng hàng không hợp lệ.", 400)
        code, quantity = line.get("sku"), line.get("quantity")
        if (not isinstance(code, str) or not code or len(code) > 64 or code in requested
                or type(quantity) is not int or not 0 < quantity <= 2_147_483_647):
            raise OrderError("invalid_lines", "SKU không được lặp; số lượng phải là số nguyên dương.", 400)
        requested[code] = quantity
    return requested


def shipping_details(payload):
    shipping = payload.get("shipping")
    if not isinstance(shipping, dict):
        raise OrderError("invalid_shipping", "Cần thông tin giao hàng.", 400)
    result = {}
    for field, limit in (("name", 150), ("phone", 32), ("address", 500)):
        value = shipping.get(field)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
            raise OrderError("invalid_shipping", "Thông tin giao hàng không hợp lệ.", 400, field=field)
        result[field] = value.strip()
    return result


def order_data(order, detail=False):
    data = {"id": order.pk, "status": order.status, "status_label": order.get_status_display(),
            "total": order.total, "currency": "VND", "created_at": order.created_at,
            "payment_deadline": order.payment_deadline}
    if detail:
        data["shipping"] = order.shipping
        data["lines"] = [{**line.details, "quantity": line.quantity, "unit_price": line.unit_price}
                         for line in order.lines.order_by("pk")]
        if order.status == Status.SHORT:
            data["shortages"] = orders.shortages_for(order)
        data["history"] = list(order.events.order_by("pk").values("action", "status", "created_at"))
    return data


def catalog_items():
    items = list(Inventory.objects.filter(sku__active=True)
                 .select_related("sku__product__species").order_by("sku_id"))
    stock = orders.available_stock(items)
    return [{**orders.snapshot(item.sku), "unit_price": item.sku.price,
             "in_stock": stock[item.sku.code] > 0} for item in items]


@endpoint("GET", role="public")
def catalog(request):
    return JsonResponse({"items": catalog_items(),
                         "currency": "VND", "simulation": settings.SIMULATION_ENABLED})


@endpoint("POST")
def place_order(request):
    payload = json_body(request)
    order, created = orders.place(request.user, request_key(request), requested_lines(payload),
                                  shipping_details(payload))
    return JsonResponse(order_data(order, detail=True), status=201 if created else 200)


@endpoint("GET")
def my_orders(request):
    rows = Order.objects.filter(customer=request.user).order_by("-pk")
    return JsonResponse({"orders": [order_data(order) for order in rows]})


@endpoint("GET")
def my_order(request, order_id):
    order = Order.objects.filter(customer=request.user, pk=order_id).first()
    if order is None:
        raise OrderError("not_found", "Không tìm thấy đơn.", 404)
    return JsonResponse(order_data(order, detail=True))


@endpoint("POST")
def revise_order(request, order_id):
    order = orders.revise(order_id, request.user, requested_lines(json_body(request)))
    return JsonResponse(order_data(order, detail=True))


@endpoint("POST")
def cancel_order(request, order_id):
    return JsonResponse(order_data(orders.cancel(order_id, request.user)))


@endpoint("GET", role="staff")
def staff_orders(request):
    rows = Order.objects.order_by("queue_position")
    return JsonResponse({"orders": [order_data(order, detail=True) for order in rows]})


@endpoint("POST", role="staff")
def approve_order(request, order_id):
    order, missing = orders.approve(order_id, request.user)
    if order.status == Status.SHORT:
        return JsonResponse({"code": "insufficient_stock", "message": "Chưa đủ hàng.",
                             "order": order_data(order), "shortages": missing}, status=409)
    return JsonResponse(order_data(order))


@endpoint("POST", simulation=True)
def pay_simulated(request, order_id):
    outcome = json_body(request).get("outcome")
    if outcome not in ("success", "failure"):
        raise OrderError("invalid_outcome", "Kết quả mô phỏng không hợp lệ.", 400)
    order, attempt = orders.simulate_payment(order_id, request.user, request_key(request), outcome)
    return JsonResponse({**order_data(order), "payment_outcome": attempt.outcome, "simulation": True})


@endpoint("POST", role="staff", simulation=True)
def dispatch_order(request, order_id):
    return JsonResponse({**order_data(orders.dispatch(order_id, request.user)), "simulation": True})


@endpoint("POST", role="staff", simulation=True)
def deliver_order(request, order_id):
    return JsonResponse({**order_data(orders.deliver(order_id, request.user)), "simulation": True})


@endpoint("POST")
def confirm_receipt(request, order_id):
    return JsonResponse(order_data(orders.confirm_receipt(order_id, request.user)))


@endpoint("GET")
def my_garden(request):
    return JsonResponse({"entries": garden_items(request.user)})
