from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from mygarden.models import Inventory, Kind, Product, SKU, Species


class Command(BaseCommand):
    help = "Create sample catalog and stock without overwriting existing data."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.SIMULATION_ENABLED:
            raise CommandError("Sample data requires local simulation mode.")
        rows = [
            ("TRAU-S", "Trầu bà", "Nhỏ", "plant", "chậu", "small", 59000, 5),
            ("TRAU-M", "Trầu bà", "Trung", "plant", "chậu", "medium", 89000, 4),
            ("TRAU-L", "Trầu bà", "Lớn", "plant", "chậu", "large", 149000, 2),
            ("HUONG-DUONG-HAT", "Hướng dương lùn", "Hạt giống", "seed", "gói", "empty-pot", 25000, 8),
            ("CHAU-14", "Chậu trồng 14 cm", "Đường kính 14 cm · Có lỗ thoát nước",
             Kind.ACCESSORY, "cái", "", 39000, 12),
            ("DIA-LOT-16", "Đĩa lót chậu 16 cm", "Đường kính 16 cm",
             Kind.ACCESSORY, "cái", "", 19000, 16),
        ]
        for code, name, size, kind, unit, visual, price, on_hand in rows:
            if SKU.objects.filter(code=code).exists():
                continue
            species = None
            if kind != Kind.ACCESSORY:
                species, _ = Species.objects.get_or_create(name=name)
            product, _ = Product.objects.get_or_create(name=name, species=species)
            sku = SKU.objects.create(code=code, product=product, kind=kind, size=size, unit=unit,
                                     visual=visual, price=price)
            Inventory.objects.create(sku=sku, on_hand=on_hand)
        self.stdout.write("SAMPLE catalog is ready.")
