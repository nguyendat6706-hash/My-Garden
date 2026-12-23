from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import GardenEntry, Inventory, Kind, Order, OrderEvent, OrderLine, OrderQueue, PaymentAttempt, Reservation

Status = Order.Status


class OrderError(Exception):
    def __init__(self, code, message, status=409, **details):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


def next_position(queue):
    queue.last_position += 1
    queue.save(update_fields=["last_position"])
    return queue.last_position


def get_locked_order(order_id, customer=None):
    orders = Order.objects.select_for_update()
    if customer is not None:
        orders = orders.filter(customer=customer)
    try:
        return orders.get(pk=order_id)
    except Order.DoesNotExist:
        raise OrderError("not_found", "Không tìm thấy đơn.", 404) from None


def change_status(order, status, action, actor=None, **details):
    previous_status = order.status
    order.status = status
    order.save(update_fields=["status"])
    OrderEvent.objects.create(order=order, actor=actor, action=action,
                              previous_status=previous_status, status=status, details=details)


def locked_inventory(sku_ids=None, codes=None):
    items = Inventory.objects.select_related("sku__product__species")
    if codes is not None:
        items = items.filter(sku__code__in=codes)
    else:
        items = items.filter(sku_id__in=sku_ids)
    return list(items.order_by("sku_id").select_for_update(of=("self",)))


def available_stock(items):
    reserved = Reservation.objects.filter(
        active=True, line__sku_id__in=[item.sku_id for item in items],
    ).values("line__sku_id").annotate(quantity=Sum("line__quantity"))
    totals = {row["line__sku_id"]: row["quantity"] for row in reserved}
    return {item.sku.code: item.on_hand - totals.get(item.sku_id, 0) for item in items}


def shortages(items, requested):
    return {code: max(available, 0) for code, available in available_stock(items).items()
            if requested[code] > available}


def validate_stock(items, requested):
    missing = shortages(items, requested)
    if missing:
        raise OrderError("insufficient_stock", "Chưa đủ hàng.", shortages=missing)


def snapshot(sku):
    species = sku.product.species
    return {"sku": sku.code, "name": sku.product.name, "species": species.name if species else "",
            "size": sku.size, "kind": sku.kind, "unit": sku.unit, "visual": sku.visual}


@transaction.atomic
def place(customer, request_key, requested, shipping):
    queue = OrderQueue.objects.select_for_update().get(pk=1)
    request_data = {"lines": requested, "shipping": shipping}
    existing = Order.objects.filter(customer=customer, request_key=request_key).first()
    if existing:
        if existing.original_request != request_data:
            raise OrderError("key_reused", "Mã yêu cầu đã dùng với nội dung khác.")
        return existing, False
    stock = locked_inventory(codes=requested)
    if len(stock) != len(requested) or any(not item.sku.active for item in stock):
        raise OrderError("invalid_sku", "Có mã hàng không còn bán hoặc không hợp lệ.", 400)
    validate_stock(stock, requested)
    total = sum(item.sku.price * requested[item.sku.code] for item in stock)
    order = Order.objects.create(customer=customer, queue_position=next_position(queue),
                                 shipping=shipping, total=total, request_key=request_key,
                                 original_request=request_data)
    OrderLine.objects.bulk_create([
        OrderLine(order=order, sku=item.sku, details=snapshot(item.sku),
                  quantity=requested[item.sku.code], unit_price=item.sku.price)
        for item in stock
    ])
    OrderEvent.objects.create(order=order, actor=customer, action="place", status=order.status)
    return order, True


def require_status(order, *statuses):
    if order.status not in statuses:
        raise OrderError("invalid_status", "Thao tác không hợp lệ với trạng thái hiện tại.",
                         order_status=order.status)


@transaction.atomic
def revise(order_id, customer, requested):
    queue = OrderQueue.objects.select_for_update().get(pk=1)
    order = get_locked_order(order_id, customer)
    require_status(order, Status.SHORT)
    lines = {line.details["sku"]: line for line in order.lines.all()}
    if not requested.keys() <= lines.keys():
        raise OrderError("invalid_sku", "Chỉ sửa những mã hàng đã có trong đơn.", 400)
    stock = locked_inventory(sku_ids=[lines[code].sku_id for code in requested])
    if any(not item.sku.active for item in stock):
        raise OrderError("invalid_sku", "Hãy bỏ dòng chứa mã hàng không còn bán.", 400)
    validate_stock(stock, requested)
    previous = {code: line.quantity for code, line in lines.items()}
    for code, line in lines.items():
        if code not in requested:
            line.delete()
        else:
            line.quantity = requested[code]
            line.save(update_fields=["quantity"])
    order.total = sum(lines[code].unit_price * quantity for code, quantity in requested.items())
    order.queue_position = next_position(queue)
    order.save(update_fields=["total", "queue_position"])
    change_status(order, Status.PENDING, "revise", customer, before=previous, after=requested)
    return order


@transaction.atomic
def approve(order_id, staff):
    OrderQueue.objects.select_for_update().get(pk=1)
    order = get_locked_order(order_id)
    if order.status == Status.AWAITING_PAYMENT:
        return order, {}
    if order.status == Status.SHORT:
        return order, shortages_for(order)
    require_status(order, Status.PENDING)
    first = Order.objects.filter(status=Status.PENDING).order_by("queue_position").first()
    if first.pk != order.pk:
        raise OrderError("queue_order", "Cần xử lý đơn đang chờ đến trước.")
    lines = list(order.lines.all())
    stock = locked_inventory(sku_ids=[line.sku_id for line in lines])
    missing = shortages(stock, {line.details["sku"]: line.quantity for line in lines})
    if missing:
        change_status(order, Status.SHORT, "approve_short", staff, shortages=missing)
        return order, missing
    if not settings.SIMULATION_ENABLED or settings.HOLD_SECONDS <= 0:
        raise OrderError("payment_unconfigured", "Chưa cấu hình thanh toán và thời hạn giữ hàng.", 503)
    Reservation.objects.bulk_create([Reservation(line=line) for line in lines])
    order.payment_deadline = timezone.now() + timedelta(seconds=settings.HOLD_SECONDS)
    order.save(update_fields=["payment_deadline"])
    change_status(order, Status.AWAITING_PAYMENT, "approve", staff)
    return order, {}


def shortages_for(order):
    lines = list(order.lines.all())
    stock = Inventory.objects.select_related("sku").filter(sku_id__in=[line.sku_id for line in lines])
    return shortages(list(stock), {line.details["sku"]: line.quantity for line in lines})


def close_reservations(order, dispatch=False):
    reservations = Reservation.objects.filter(line__order=order, active=True)
    quantities = dict(reservations.values_list("line__sku_id", "line__quantity"))
    stock = locked_inventory(sku_ids=quantities)
    if dispatch:
        lines = {line.sku_id: line.quantity for line in order.lines.all()}
        if quantities != lines or len(stock) != len(lines):
            raise OrderError("missing_reservation", "Phân bổ tồn của đơn không đầy đủ.")
        for item in stock:
            item.on_hand -= quantities[item.sku_id]
        Inventory.objects.bulk_update(stock, ["on_hand"])
    reservations.update(active=False)


@transaction.atomic
def cancel(order_id, customer):
    order = get_locked_order(order_id, customer)
    if order.status != Status.CANCELLED:
        require_status(order, Status.PENDING, Status.SHORT, Status.AWAITING_PAYMENT)
        close_reservations(order)
        change_status(order, Status.CANCELLED, "cancel", customer)
    return order


def expire_due():
    cutoff = timezone.now()
    ids = list(Order.objects.filter(status=Status.AWAITING_PAYMENT,
                                   payment_deadline__lte=cutoff).values_list("id", flat=True))
    count = 0
    for order_id in ids:
        with transaction.atomic():
            order = get_locked_order(order_id)
            if order.status == Status.AWAITING_PAYMENT and order.payment_deadline <= cutoff:
                close_reservations(order)
                change_status(order, Status.EXPIRED, "expire")
                count += 1
    return count


@transaction.atomic
def simulate_payment(order_id, customer, request_key, outcome):
    order = get_locked_order(order_id, customer)
    previous = PaymentAttempt.objects.filter(order=order, request_key=request_key).first()
    if previous:
        if previous.outcome != outcome:
            raise OrderError("key_reused", "Mã yêu cầu đã dùng với kết quả khác.")
        return order, previous
    require_status(order, Status.AWAITING_PAYMENT)
    if order.payment_deadline <= timezone.now():
        raise OrderError("payment_expired", "Đã hết hạn giữ hàng.")
    attempt = PaymentAttempt.objects.create(order=order, request_key=request_key, outcome=outcome)
    if outcome == "success":
        change_status(order, Status.PREPARING, "payment_simulated", customer)
    else:
        OrderEvent.objects.create(order=order, actor=customer, action="payment_failed_simulated",
                                  previous_status=order.status, status=order.status)
    return order, attempt


@transaction.atomic
def dispatch(order_id, staff):
    order = get_locked_order(order_id)
    if order.status not in (Status.DISPATCHED, Status.DELIVERED, Status.RECEIVED):
        require_status(order, Status.PREPARING)
        close_reservations(order, dispatch=True)
        change_status(order, Status.DISPATCHED, "dispatch_simulated", staff)
    return order


@transaction.atomic
def deliver(order_id, staff):
    order = get_locked_order(order_id)
    if order.status not in (Status.DELIVERED, Status.RECEIVED):
        require_status(order, Status.DISPATCHED)
        change_status(order, Status.DELIVERED, "deliver_simulated", staff)
    return order


@transaction.atomic
def confirm_receipt(order_id, customer):
    order = get_locked_order(order_id, customer)
    if order.status != Status.RECEIVED:
        require_status(order, Status.DELIVERED)
        GardenEntry.objects.bulk_create(
            GardenEntry(line=line, ordinal=ordinal)
            for line in order.lines.all()
            if line.details["kind"] in (Kind.PLANT, Kind.SEED)
            for ordinal in range(1, (1 if line.details["kind"] == Kind.SEED else line.quantity) + 1)
        )
        change_status(order, Status.RECEIVED, "confirm_receipt", customer)
    return order
