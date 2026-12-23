from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class Kind(models.TextChoices):
    PLANT = "plant", "Cây"
    SEED = "seed", "Hạt giống"
    ACCESSORY = "accessory", "Phụ kiện"


class Species(models.Model):
    name = models.CharField(max_length=150, unique=True)

    def __str__(self):
        return self.name


class Product(models.Model):
    species = models.ForeignKey(Species, on_delete=models.PROTECT, null=True, blank=True)
    name = models.CharField(max_length=150)

    def __str__(self):
        return self.name


class SKU(models.Model):
    code = models.CharField(max_length=64, unique=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    kind = models.CharField(max_length=9, choices=Kind)
    size = models.CharField(max_length=50)
    unit = models.CharField(max_length=30)
    visual = models.CharField(max_length=50, blank=True)
    price = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)

    def clean(self):
        super().clean()
        if self.kind in (Kind.PLANT, Kind.SEED):
            if not self.visual:
                raise ValidationError({"visual": "Cây và hạt giống cần mã hình."})
            if self.product_id and self.product.species_id is None:
                raise ValidationError({"product": "Chọn sản phẩm đã gắn loài."})

    def __str__(self):
        return self.code


class Inventory(models.Model):
    sku = models.OneToOneField(SKU, on_delete=models.PROTECT, primary_key=True)
    on_hand = models.PositiveIntegerField(default=0)


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Chờ duyệt"
        SHORT = "short", "Thiếu hàng"
        AWAITING_PAYMENT = "awaiting_payment", "Chờ thanh toán"
        PREPARING = "preparing", "Đang chuẩn bị"
        DISPATCHED = "dispatched", "Đang giao"
        DELIVERED = "delivered", "Giao thành công"
        RECEIVED = "received", "Đã nhận"
        CANCELLED = "cancelled", "Đã hủy"
        EXPIRED = "expired", "Hết hạn"

    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=Status, default=Status.PENDING)
    queue_position = models.PositiveBigIntegerField(unique=True)
    shipping = models.JSONField()
    total = models.PositiveBigIntegerField()
    request_key = models.CharField(max_length=100)
    original_request = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    payment_deadline = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["customer", "request_key"], name="unique_order_request",
        )]
        indexes = [models.Index(fields=["status", "queue_position"])]
        permissions = [("fulfill_order", "Can approve, dispatch and deliver orders")]


class OrderQueue(models.Model):
    last_position = models.PositiveBigIntegerField(default=0)


class OrderLine(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="lines")
    sku = models.ForeignKey(SKU, on_delete=models.PROTECT)
    details = models.JSONField()
    quantity = models.PositiveIntegerField()
    unit_price = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["order", "sku"], name="unique_sku_per_order"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="order_line_quantity_positive"),
        ]


class Reservation(models.Model):
    line = models.OneToOneField(OrderLine, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)


class PaymentAttempt(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT)
    request_key = models.CharField(max_length=100)
    outcome = models.CharField(max_length=7, choices={"success": "Thành công", "failure": "Thất bại"})
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["order", "request_key"], name="unique_payment_request",
        )]


class OrderEvent(models.Model):
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    action = models.CharField(max_length=32)
    previous_status = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=20)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class GardenEntry(models.Model):
    class Size(models.TextChoices):
        SMALL = "small", "Nhỏ"
        MEDIUM = "medium", "Trung"
        LARGE = "large", "Lớn"

    line = models.ForeignKey(OrderLine, on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()
    current_size = models.CharField(max_length=6, choices=Size, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["line", "ordinal"], name="unique_garden_entry"),
            models.CheckConstraint(condition=Q(ordinal__gt=0), name="garden_ordinal_positive"),
            models.CheckConstraint(
                condition=Q(current_size__in=["", "small", "medium", "large"]),
                name="garden_current_size_valid",
            ),
        ]
