from django.core.management.base import BaseCommand

from mygarden.orders import expire_due


class Command(BaseCommand):
    help = "Release allocations for orders past their payment deadline."

    def handle(self, *args, **options):
        self.stdout.write(f"Expired orders: {expire_due()}")
