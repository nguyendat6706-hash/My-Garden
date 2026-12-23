from django.urls import reverse

from .models import GardenEntry, Kind, Order


# The trial covers the three existing pothos SKUs, not every plant with a similarly named size.
POTHOS_SKUS = {"TRAU-S", "TRAU-M", "TRAU-L"}


def received_entries(customer):
    return GardenEntry.objects.filter(line__order__customer=customer,
                                      line__order__status=Order.Status.RECEIVED).select_related("line")


def supports_size(entry):
    details = entry.line.details
    return (details["kind"] == Kind.PLANT and details["sku"] in POTHOS_SKUS
            and details["visual"] in GardenEntry.Size.values)


def garden_items(customer):
    result = []
    for entry in received_entries(customer).order_by("pk"):
        line = entry.line
        data = {**line.details, "id": entry.pk, "orderId": line.order_id}
        if data["kind"] == Kind.SEED:
            data["quantity"] = line.quantity
        if supports_size(entry):
            current = entry.current_size or data["visual"]
            data.update(current_visual=current, current_size=GardenEntry.Size(current).label,
                        size_reported=bool(entry.current_size),
                        size_url=reverse("plant-size", args=[entry.pk]))
        result.append(data)
    return result
