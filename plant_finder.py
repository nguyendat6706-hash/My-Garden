from django import forms

from .garden import POTHOS_SKUS
from .models import Kind


UNSPECIFIED = ("", "Chưa biết / Bỏ qua")


class PlantFinderForm(forms.Form):
    placement = forms.ChoiceField(label="Nơi đặt cây", required=False, choices=[
        UNSPECIFIED, ("indoors", "Trong nhà"), ("outdoors", "Ngoài trời"),
    ])
    light = forms.ChoiceField(label="Ánh sáng", required=False, choices=[
        UNSPECIFIED, ("low", "Ít sáng"), ("indirect", "Ánh sáng gián tiếp vừa hoặc sáng"),
        ("direct", "Nắng chiếu trực tiếp"),
    ])
    care = forms.ChoiceField(label="Công chăm sóc", required=False, choices=[
        UNSPECIFIED, ("simple", "Ưu tiên cây dễ chăm"),
        ("regular", "Sẵn sàng chăm thường xuyên"),
    ])
    budget = forms.IntegerField(label="Ngân sách tối đa mỗi cây (₫)", required=False,
                                min_value=0, max_value=9_223_372_036_854_775_807)


def find_plants(items, preferences):
    # The first verified profile covers the existing Trầu bà assortment only.
    # The source addresses indoor cultivation, so outdoor and low light are not recommended here.
    sizes = [item for item in items if item["kind"] == Kind.PLANT
             and item["sku"] in POTHOS_SKUS and item["species"] == "Trầu bà"]
    if not sizes:
        return None, ["Chưa có cây đang bán với hồ sơ chăm sóc đã xác minh."]

    reasons = []
    if preferences["placement"] == "outdoors":
        reasons.append("Nơi đặt ngoài trời: hồ sơ Trầu bà hiện chỉ xác minh điều kiện trong nhà.")
    if preferences["light"] in ("direct", "low"):
        reasons.append("Ánh sáng đã chọn không khớp mức khuyến nghị của bản thử: ánh sáng gián tiếp vừa hoặc sáng.")
    available = [item for item in sizes if item["in_stock"]]
    if not available:
        reasons.append("Các size của cây đã xác minh hiện đều hết hàng.")
    budget = preferences["budget"]
    within_budget = [item for item in available if budget is None or item["unit_price"] <= budget]
    if available and not within_budget:
        reasons.append("Không có size còn hàng trong ngân sách mỗi cây đã chọn.")
    if reasons:
        return None, reasons

    matches = []
    if preferences["placement"] == "indoors":
        matches.append("Có hướng dẫn chăm sóc trong nhà.")
    if preferences["light"] == "indirect":
        matches.append("Khớp ánh sáng gián tiếp vừa hoặc sáng.")
    if preferences["care"] == "simple":
        matches.append("Là cây nội thất dễ chăm nếu kiểm tra giá thể và tưới khi khô.")
    elif preferences["care"] == "regular":
        matches.append("Phù hợp với việc kiểm tra giá thể thường xuyên; không cần tưới theo lịch cứng.")
    if budget is not None:
        matches.append("Các size bên dưới còn hàng và không vượt ngân sách mỗi cây.")

    return {
        "name": sizes[0]["species"],
        "scientific_name": "Epipremnum aureum",
        "sizes": sorted(within_budget, key=lambda item: (item["unit_price"], item["sku"])),
        "matches": matches,
        "care_note": "Đặt nơi có ánh sáng gián tiếp vừa hoặc sáng; tưới khi giá thể khô.",
        "source_url": "https://extension.psu.edu/pothos-as-houseplants",
    }, []
