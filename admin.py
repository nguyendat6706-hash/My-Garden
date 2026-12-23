from django.contrib import admin

from .models import Inventory, Product, SKU, Species


@admin.register(SKU)
class SKUAdmin(admin.ModelAdmin):
    list_display = ("code", "product", "kind", "size", "price", "active")
    def get_readonly_fields(self, request, obj=None):
        return ("code",) if obj else ()

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        Inventory.objects.get_or_create(sku=obj)


admin.site.register(Species)
admin.site.register(Product)
