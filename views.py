from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import api, orders
from .garden import garden_items, received_entries, supports_size
from .models import GardenEntry, Inventory, Kind, Order
from .orders import OrderError, Status
from .plant_finder import PlantFinderForm, find_plants


class ShippingForm(forms.Form):
    name = forms.CharField(label="Người nhận", max_length=150)
    phone = forms.CharField(label="Số điện thoại", max_length=32)
    address = forms.CharField(label="Địa chỉ giao hàng", max_length=500)
    token = forms.UUIDField(widget=forms.HiddenInput)


def page(request, template, **data):
    return render(request, f"shop/{template}.html", {
        "simulation": settings.SIMULATION_ENABLED,
        "can_fulfill": request.user.is_authenticated and api.fulfillment_granted(request.user),
        "cart_count": sum(request.session.get("cart", {}).values()),
        **data,
    })


def report_error(request, error):
    missing = error.details.get("shortages", {})
    details = ", ".join(f"{sku}: còn {quantity}" for sku, quantity in missing.items())
    messages.error(request, f"{error} {details}".strip())


@never_cache
@require_safe
def storefront(request):
    orders.expire_due()
    items = api.catalog_items()
    groups = [(kind, [item for item in items if item["kind"] == kind]) for kind in Kind]
    return page(request, "catalog", groups=groups)


@never_cache
@require_safe
def plant_finder(request):
    form = PlantFinderForm(request.GET or None)
    recommendation, reasons = None, []
    if form.is_bound and form.is_valid():
        orders.expire_due()
        recommendation, reasons = find_plants(api.catalog_items(), form.cleaned_data)
    return page(request, "plant_finder", form=form, recommendation=recommendation, reasons=reasons)


@never_cache
@require_POST
def update_cart(request):
    orders.expire_due()
    code = request.POST.get("sku")
    item = next((item for item in api.catalog_items() if item["sku"] == code), None)
    current = request.session.get("cart", {})
    action = request.POST.get("action")
    quantity = 1
    if action == "update":
        form = forms.IntegerField(min_value=1, max_value=2_147_483_647)
        try:
            quantity = form.clean(request.POST.get("quantity"))
        except forms.ValidationError:
            messages.error(request, "Nhập số lượng nguyên dương hợp lệ.")
            return redirect("cart")
    if action == "remove":
        current.pop(code, None)
    elif action in ("add", "update") and item and item["in_stock"]:
        if action == "add":
            quantity += current.get(code, 0)
        if quantity > 2_147_483_647:
            messages.error(request, "Số lượng vượt giới hạn.")
            return redirect("cart")
        current[code] = quantity
        messages.success(request, "Đã cập nhật giỏ hàng.")
    else:
        messages.error(request, "Mặt hàng không thể thêm hoặc cập nhật.")
        return redirect("cart")
    request.session["cart"] = current
    return redirect("storefront" if action == "add" else "cart")


def cart_rows(request):
    by_code = {item["sku"]: item for item in api.catalog_items()}
    rows = []
    for code, quantity in request.session.get("cart", {}).items():
        item = by_code.get(code, {"sku": code, "name": code, "in_stock": False})
        rows.append({**item, "quantity": quantity, "subtotal": item.get("unit_price", 0) * quantity})
    return rows


@never_cache
@require_safe
def cart(request):
    orders.expire_due()
    rows = cart_rows(request)
    return page(request, "cart", rows=rows, total=sum(row["subtotal"] for row in rows),
                can_checkout=bool(rows) and all(row["in_stock"] for row in rows))


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def checkout(request):
    orders.expire_due()
    form = ShippingForm(request.POST if request.method == "POST" else None, initial={"token": uuid4()})
    if request.method == "POST" and form.is_valid():
        shipping = form.cleaned_data.copy()
        token = str(shipping.pop("token"))
        previous = Order.objects.filter(customer=request.user, request_key=token).first()
        if previous:
            return redirect("customer-order", order_id=previous.pk)
        try:
            quantities = request.session.get("cart", {})
            if not quantities:
                raise OrderError("empty_cart", "Giỏ hàng đang trống.")
            order, _ = orders.place(request.user, token, quantities, shipping)
        except OrderError as error:
            report_error(request, error)
        else:
            request.session.pop("cart", None)
            messages.success(request, "Đã đặt hàng. Đơn đang chờ duyệt, chưa giữ tồn.")
            return redirect("customer-order", order_id=order.pk)
    rows = cart_rows(request)
    return page(request, "checkout", rows=rows, form=form, total=sum(row["subtotal"] for row in rows),
                can_checkout=bool(rows) and all(row["in_stock"] for row in rows))


@never_cache
@login_required
@require_safe
def customer_orders(request, order_id=None):
    orders.expire_due()
    my_orders = Order.objects.filter(customer=request.user).order_by("-pk")
    selected = get_object_or_404(my_orders, pk=order_id) if order_id is not None else my_orders.first()
    return page(request, "orders", rows=my_orders, order=selected,
                details=api.order_data(selected, detail=True) if selected else None,
                payment_key=uuid4(), statuses=Status)


@never_cache
@login_required
@require_POST
def customer_action(request, order_id, action):
    orders.expire_due()
    order = get_object_or_404(Order, pk=order_id, customer=request.user)
    try:
        if action == "receive":
            orders.confirm_receipt(order_id, request.user)
            messages.success(request, "Đã xác nhận nhận hàng.")
        elif action == "cancel":
            orders.cancel(order_id, request.user)
            messages.success(request, "Đã hủy đơn.")
        elif action == "revise":
            lines = []
            for line in order.lines.all():
                code = line.details["sku"]
                field = forms.IntegerField(min_value=0, max_value=2_147_483_647)
                try:
                    quantity = field.clean(request.POST.get(f"quantity-{code}"))
                except forms.ValidationError:
                    raise OrderError("invalid_quantity", "Nhập số lượng nguyên không âm.") from None
                if quantity:
                    lines.append({"sku": code, "quantity": quantity})
            orders.revise(order_id, request.user, api.requested_lines({"lines": lines}))
            messages.success(request, "Đã gửi lại đơn vào cuối hàng chờ.")
        elif action in ("pay-success", "pay-failure") and settings.SIMULATION_ENABLED:
            try:
                token = forms.UUIDField().clean(request.POST.get("token"))
            except forms.ValidationError:
                raise OrderError("invalid_key", "Mã thanh toán mô phỏng không hợp lệ.") from None
            outcome = action.removeprefix("pay-")
            # Each choice has a distinct key; retrying a failed payment is a new attempt.
            _, attempt = orders.simulate_payment(order_id, request.user, f"{outcome}:{token}", outcome)
            if attempt.outcome == "success":
                messages.success(request, "Thanh toán mô phỏng thành công.")
            else:
                messages.error(request, "Thanh toán mô phỏng thất bại. Có thể thử lại nếu còn hạn.")
        else:
            raise Http404
    except OrderError as error:
        report_error(request, error)
    return redirect("customer-order", order_id=order_id)


@never_cache
@login_required
@require_safe
def garden(request):
    entries = garden_items(request.user)
    return page(request, "garden",
                plants=[entry for entry in entries if entry["kind"] == Kind.PLANT],
                seeds=[entry for entry in entries if entry["kind"] == Kind.SEED])


class PlantSizeForm(forms.Form):
    size = forms.ChoiceField(label="Kích thước thực tế", choices=GardenEntry.Size.choices)
    roots = forms.ChoiceField(
        label="Bạn quan sát thấy gì ở chậu?", required=False,
        choices=[
            ("", "Chưa kiểm tra"),
            ("signs", "Rễ ló ra lỗ thoát nước hoặc giá thể khô nhanh bất thường"),
            ("crowded", "Đã kiểm tra: rễ cuộn dày quanh bầu"),
            ("no-signs", "Không thấy các dấu hiệu trên"),
        ],
    )


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def edit_plant_size(request, entry_id):
    entry = get_object_or_404(received_entries(request.user), pk=entry_id)
    if not supports_size(entry):
        raise Http404
    details = entry.line.details
    form = PlantSizeForm(request.POST if request.method == "POST" else None,
                         initial={"size": entry.current_size or details["visual"]})
    if request.method == "POST" and form.is_valid():
        entry.current_size = form.cleaned_data["size"]
        entry.save(update_fields=["current_size"])
        observation = form.cleaned_data["roots"]
        messages.success(request, f"Đã lưu kích thước {entry.get_current_size_display()} cho chậu #{entry.pk}.")
        guidance = {
            "crowded": "Nếu muốn cây tiếp tục lớn, cân nhắc chậu nhỉnh hơn chậu hiện tại, có lỗ thoát nước.",
            "signs": "Kiểm tra bầu rễ trước khi đổi chậu. Nếu rễ cuộn dày quanh bầu, có thể cân nhắc chậu nhỉnh hơn.",
            "no-signs": "Không cần đổi chậu chỉ vì đã đổi size trong vườn.",
        }.get(observation)
        if guidance:
            messages.info(request, guidance)
        return redirect("garden-3d")
    return page(request, "plant_size", entry=entry, details=details, form=form)


@never_cache
@login_required
@require_safe
def garden_3d(request):
    return render(request, "shop/garden_3d.html", {"simulation": settings.SIMULATION_ENABLED})


@never_cache
@login_required
@require_safe
def staff_orders(request, order_id=None):
    if not api.fulfillment_granted(request.user):
        return HttpResponseForbidden("Bạn không có quyền xử lý đơn.")
    orders.expire_due()
    rows = Order.objects.order_by("queue_position")
    first = rows.filter(status=Status.PENDING).first()
    selected = get_object_or_404(rows, pk=order_id) if order_id is not None else first or rows.last()
    items = []
    if selected:
        stock = list(Inventory.objects.filter(sku__orderline__order=selected).select_related("sku"))
        available = orders.available_stock(stock)
        items = [{**line.details, "quantity": line.quantity, "available": available.get(line.details["sku"], 0)}
                 for line in selected.lines.all()]
    return page(request, "staff", rows=rows, order=selected, items=items, statuses=Status,
                first_id=first.pk if first else None)


@never_cache
@login_required
@require_POST
def staff_action(request, order_id, action):
    if not api.fulfillment_granted(request.user):
        return HttpResponseForbidden("Bạn không có quyền xử lý đơn.")
    orders.expire_due()
    try:
        if action == "approve":
            order, missing = orders.approve(order_id, request.user)
            if order.status == Status.SHORT:
                report_error(request, OrderError("insufficient_stock", "Thiếu hàng. Không giữ tồn dòng nào.",
                                                 shortages=missing))
            else:
                messages.success(request, "Đã kiểm tra và giữ đủ hàng.")
        elif action == "dispatch" and settings.SIMULATION_ENABLED:
            orders.dispatch(order_id, request.user)
            messages.success(request, "Đã bàn giao (mô phỏng).")
        elif action == "deliver" and settings.SIMULATION_ENABLED:
            orders.deliver(order_id, request.user)
            messages.success(request, "Đã giao thành công (mô phỏng).")
        else:
            raise Http404
    except OrderError as error:
        if error.status == 404:
            raise Http404 from error
        report_error(request, error)
    return redirect("staff-order", order_id=order_id)
