from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .models import GardenEntry, Inventory, Order, OrderQueue, PaymentAttempt, Reservation
from .orders import OrderError, approve, expire_due, place

ADDRESS = {"name": "Khách mẫu", "phone": "0123456789", "address": "Địa chỉ mẫu"}


@override_settings(SIMULATION_ENABLED=True, HOLD_SECONDS=120)
class TransactionFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_sample_catalog", verbosity=0)
        users = get_user_model().objects
        cls.alice = users.create_user("alice")
        cls.bob = users.create_user("bob")
        cls.staff = users.create_user("staff")
        cls.admin = users.create_superuser("admin")
        group = Group.objects.create(name="Fulfillment")
        group.permissions.add(Permission.objects.get(codename="fulfill_order"))
        cls.staff.groups.add(group)

    def setUp(self):
        self.alice_client, self.bob_client, self.staff_client = Client(), Client(), Client()
        for client, user in ((self.alice_client, self.alice), (self.bob_client, self.bob),
                             (self.staff_client, self.staff)):
            client.force_login(user)

    def submit(self, client, key, **quantities):
        return client.post("/api/orders", {"shipping": ADDRESS, "lines": [
            {"sku": code, "quantity": quantity} for code, quantity in quantities.items()
        ]}, content_type="application/json", headers={"Idempotency-Key": key})

    def pay(self, order_id, outcome, key):
        return self.alice_client.post(f"/api/me/orders/{order_id}/pay-simulated",
                                      {"outcome": outcome}, content_type="application/json",
                                      headers={"Idempotency-Key": key})

    def test_mixed_order_receipt_is_private_and_repeatable(self):
        quantities = {"TRAU-S": 2, "TRAU-M": 1, "HUONG-DUONG-HAT": 3}
        response = self.submit(self.alice_client, "create", **quantities)
        self.assertEqual(response.status_code, 201)
        order_id = response.json()["id"]
        self.assertEqual(self.submit(self.alice_client, "create", **quantities).json()["id"], order_id)
        self.assertEqual(self.submit(self.alice_client, "create", **{"TRAU-S": 1}).status_code, 409)
        self.assertEqual(self.bob_client.get(f"/api/me/orders/{order_id}").status_code, 404)
        self.assertEqual(self.staff_client.get(f"/api/me/orders/{order_id}").status_code, 404)
        self.assertEqual(self.bob_client.post(f"/api/me/orders/{order_id}/confirm-receipt").status_code, 404)
        self.assertEqual(self.alice_client.post(f"/api/me/orders/{order_id}/confirm-receipt").status_code, 409)
        staff_url = f"/api/staff/orders/{order_id}"
        self.assertEqual(self.staff_client.post(staff_url + "/approve").json()["status"], "awaiting_payment")
        self.assertEqual(Reservation.objects.filter(active=True).count(), 3)
        self.assertEqual(Inventory.objects.get(sku__code="TRAU-S").on_hand, 5)
        self.assertEqual(self.pay(order_id, "failure", "failed").json()["status"], "awaiting_payment")
        self.assertEqual(self.pay(order_id, "success", "paid").json()["status"], "preparing")
        self.assertEqual(self.pay(order_id, "success", "paid").status_code, 200)
        self.assertEqual(PaymentAttempt.objects.count(), 2)
        for _ in range(2):
            self.assertEqual(self.staff_client.post(staff_url + "/dispatch").json()["status"], "dispatched")
            self.assertEqual(Inventory.objects.get(sku__code="TRAU-S").on_hand, 3)
        self.assertFalse(Reservation.objects.filter(active=True).exists())
        self.assertEqual(self.staff_client.post(staff_url + "/deliver").json()["status"], "delivered")
        self.assertEqual(self.alice_client.get("/api/me/garden").json()["entries"], [])
        for _ in range(2):
            self.assertEqual(self.alice_client.post(f"/api/me/orders/{order_id}/confirm-receipt")
                             .json()["status"], "received")
        entries = self.alice_client.get("/api/me/garden").json()["entries"]
        self.assertEqual(len({entry["id"] for entry in entries}), 4)
        self.assertCountEqual([entry["visual"] for entry in entries], ["small", "small", "medium", "empty-pot"])
        self.assertEqual(next(entry for entry in entries if entry["kind"] == "seed")["quantity"], 3)
        self.assertEqual(self.bob_client.get("/api/me/garden?customer=alice").json()["entries"], [])
        self.assertEqual(GardenEntry.objects.count(), 4)

    def test_fifo_short_revision_cancellation_and_expiry(self):
        first = self.submit(self.alice_client, "first", **{"TRAU-S": 3}).json()["id"]
        second = self.submit(self.bob_client, "second", **{"TRAU-S": 3, "TRAU-M": 1}).json()["id"]
        third = self.submit(self.alice_client, "third", **{"TRAU-M": 1}).json()["id"]
        path = lambda identifier: f"/api/staff/orders/{identifier}/approve"
        self.assertEqual(self.staff_client.post(path(second)).json()["code"], "queue_order")
        self.assertEqual(self.staff_client.post(path(first)).status_code, 200)
        short = self.staff_client.post(path(second))
        self.assertEqual(short.status_code, 409)
        self.assertEqual(short.json()["shortages"], {"TRAU-S": 2})
        self.assertEqual(Reservation.objects.count(), 1)
        revised = self.bob_client.post(f"/api/me/orders/{second}/revise",
                                       {"lines": [{"sku": "TRAU-S", "quantity": 2}]},
                                       content_type="application/json")
        self.assertEqual(revised.json()["id"], second)
        self.assertEqual(revised.json()["status"], "pending")
        self.assertEqual(self.staff_client.post(path(second)).json()["code"], "queue_order")
        self.assertEqual(self.staff_client.post(path(third)).status_code, 200)
        self.assertEqual(self.alice_client.post(f"/api/me/orders/{third}/cancel").json()["status"], "cancelled")
        Order.objects.filter(pk=first).update(payment_deadline=timezone.now() - timedelta(seconds=1))
        self.assertEqual(expire_due(), 1)
        self.assertEqual(self.pay(first, "success", "late").status_code, 409)
        self.assertFalse(Reservation.objects.filter(active=True).exists())
        self.assertEqual(Inventory.objects.get(sku__code="TRAU-S").on_hand, 5)

    def test_api_permissions_csrf_and_simulation_gate(self):
        self.assertEqual(Client().get("/api/me/garden").status_code, 401)
        self.assertEqual(self.alice_client.get("/api/staff/orders").status_code, 403)
        self.alice_client.force_login(self.admin)
        self.assertEqual(self.alice_client.get("/api/staff/orders").status_code, 403)
        strict_client = Client(enforce_csrf_checks=True)
        strict_client.force_login(self.alice)
        csrf_error = strict_client.post("/api/orders")
        self.assertEqual(csrf_error.status_code, 403)
        self.assertEqual(csrf_error.json()["code"], "csrf_failed")
        with self.settings(SIMULATION_ENABLED=False):
            self.assertEqual(self.pay(1, "success", "test").status_code, 404)
        order_id = self.submit(self.bob_client, "hold-unconfigured", **{"TRAU-S": 1}).json()["id"]
        with self.settings(HOLD_SECONDS=0):
            self.assertEqual(self.staff_client.post(f"/api/staff/orders/{order_id}/approve").status_code, 503)
        self.assertFalse(Reservation.objects.exists())

    def test_plant_finder_filters_sizes_and_keeps_normal_catalog_available(self):
        visitor = Client()
        self.assertNotContains(visitor.get("/tim-cay/"), "Epipremnum aureum")
        response = visitor.get("/tim-cay/", {
            "placement": "indoors", "light": "indirect", "care": "simple", "budget": 89000,
        })
        self.assertContains(response, "Epipremnum aureum", count=1)
        self.assertContains(response, "Penn State Extension")
        self.assertContains(response, "Ánh sáng", status_code=200)
        self.assertContains(response, "TRAU-S")
        self.assertContains(response, "TRAU-M")
        self.assertNotContains(response, "TRAU-L")
        self.assertNotContains(response, "HUONG-DUONG-HAT")
        self.assertNotContains(response, "CHAU-14")
        add = visitor.post("/gio-hang/cap-nhat/", {"sku": "TRAU-M", "action": "add"})
        self.assertRedirects(add, "/")
        self.assertContains(visitor.get("/gio-hang/"), "Trầu bà")
        self.assertContains(visitor.get("/"), "HUONG-DUONG-HAT")
        self.assertContains(visitor.get("/"), "CHAU-14")

    def test_plant_finder_explains_no_match_without_relaxing_filters(self):
        for criteria, reason in [
            ({"budget": 58999}, "Không có size còn hàng trong ngân sách"),
            ({"placement": "outdoors"}, "Nơi đặt ngoài trời"),
            ({"light": "direct"}, "Ánh sáng đã chọn không khớp"),
        ]:
            with self.subTest(criteria=criteria):
                response = self.client.get("/tim-cay/", criteria)
                self.assertContains(response, reason)
                self.assertNotContains(response, "Epipremnum aureum")

        Inventory.objects.filter(sku__code="TRAU-S").update(on_hand=0)
        response = self.client.get("/tim-cay/", {"budget": 59000})
        self.assertContains(response, "Không có size còn hàng trong ngân sách")
        self.assertNotContains(response, "TRAU-S")

        invalid = self.client.get("/tim-cay/", {"budget": "-1"})
        self.assertTrue(invalid.context["form"].errors)
        self.assertNotContains(invalid, "Epipremnum aureum")

    def test_html_checkout_to_garden_and_permission_boundaries(self):
        customer = Client(enforce_csrf_checks=True)
        customer.force_login(self.alice)
        catalog = customer.get("/")
        self.assertContains(catalog, "Cửa hàng")
        self.assertContains(catalog, 'id="catalog-plant"')
        self.assertContains(catalog, 'id="catalog-seed"')
        self.assertContains(catalog, 'id="catalog-accessory"')
        self.assertContains(catalog, "Có lỗ thoát nước")
        csrf = customer.cookies["csrftoken"].value
        self.assertEqual(customer.post("/gio-hang/cap-nhat/", {
            "sku": "TRAU-S", "action": "add",
        }).status_code, 403)
        for sku in ("TRAU-S", "TRAU-S", "HUONG-DUONG-HAT", "CHAU-14", "DIA-LOT-16"):
            self.assertEqual(customer.post("/gio-hang/cap-nhat/", {
                "sku": sku, "action": "add", "csrfmiddlewaretoken": csrf,
            }).status_code, 302)
        cart = customer.get("/gio-hang/")
        self.assertContains(cart, "118000")
        checkout = customer.get("/dat-hang/")
        self.assertContains(checkout, "Thông tin giao hàng")
        token = checkout.context["form"]["token"].value()
        payload = {**ADDRESS, "token": token, "csrfmiddlewaretoken": csrf}
        self.assertEqual(customer.post("/dat-hang/", payload).status_code, 302)
        order = Order.objects.get(customer=self.alice)
        self.assertEqual(order.total, 201000)
        path = f"/don-hang/{order.pk}/"
        self.assertRedirects(customer.post("/dat-hang/", payload), path)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(self.bob_client.get(path).status_code, 404)
        self.assertEqual(customer.get("/xu-ly-don/").status_code, 403)
        self.assertContains(self.staff_client.get("/xu-ly-don/"), "Đầu hàng")
        staff_url = f"/xu-ly-don/{order.pk}/"
        self.assertRedirects(self.staff_client.post(staff_url + "approve/"), staff_url)
        self.assertEqual(Reservation.objects.filter(line__order=order, active=True).count(), 4)
        self.assertEqual(Inventory.objects.get(sku__code="CHAU-14").on_hand, 12)
        payment_key = customer.get(path).context["payment_key"]
        self.assertRedirects(customer.post(path + "pay-success/", {
            "token": payment_key, "csrfmiddlewaretoken": csrf,
        }), path)
        for action in ("dispatch", "deliver"):
            self.assertRedirects(self.staff_client.post(f"{staff_url}{action}/"), staff_url)
        self.assertEqual(Inventory.objects.get(sku__code="CHAU-14").on_hand, 11)
        self.assertEqual(Inventory.objects.get(sku__code="DIA-LOT-16").on_hand, 15)
        order_page = customer.get(path)
        self.assertContains(order_page, "Chậu trồng 14 cm")
        self.assertContains(order_page, "Đĩa lót chậu 16 cm")
        self.assertContains(customer.get("/khu-vuon/"), "Chưa có mục nào")
        self.assertContains(customer.get(path), "Đã nhận hàng")
        self.assertRedirects(customer.post(path + "receive/", {"csrfmiddlewaretoken": csrf}), path)
        garden_page = customer.get("/khu-vuon/")
        self.assertContains(garden_page, "Hạt giống đã nhận")
        self.assertContains(garden_page, "Đã nhận 1 gói")
        self.assertNotContains(garden_page, "Chậu trống")
        self.assertNotContains(garden_page, "Chậu trồng 14 cm")
        self.assertNotContains(garden_page, "Đĩa lót chậu 16 cm")
        self.assertEqual(GardenEntry.objects.count(), 3)
        self.assertContains(self.bob_client.get("/khu-vuon/"), "Chưa có mục nào")
        scene_url = "/khu-vuon/3d/"
        self.assertRedirects(Client().get(scene_url), f"/login/?next={scene_url}")
        scene = customer.get(scene_url)
        self.assertContains(scene, 'data-garden-endpoint="/api/me/garden"')
        self.assertContains(scene, 'garden-3d/garden.js')
        self.assertIn("no-store", scene["Cache-Control"])
        self.assertEqual(len(customer.get("/api/me/garden?customer=khach-b").json()["entries"]), 3)
        self.assertEqual(self.bob_client.get("/api/me/garden?customer=khach-a").json()["entries"], [])
        received = customer.get("/api/me/garden").json()["entries"]
        self.assertCountEqual([item["kind"] for item in received], ["plant", "plant", "seed"])
        plants = [entry for entry in received if entry["kind"] == "plant"]
        edited, unchanged = plants
        size_url = edited["size_url"]
        self.assertEqual(edited["current_visual"], "small")
        self.assertFalse(edited["size_reported"])
        self.assertEqual(self.bob_client.post(size_url, {"size": "large"}).status_code, 404)
        self.assertEqual(customer.post(size_url, {"size": "medium"}).status_code, 403)
        saved = customer.post(size_url, {
            "size": "medium", "roots": "crowded", "csrfmiddlewaretoken": csrf,
        })
        self.assertRedirects(saved, scene_url, fetch_redirect_response=False)
        returned = customer.get(scene_url)
        self.assertContains(returned, "Đã lưu kích thước Trung")
        self.assertContains(returned, "cân nhắc chậu nhỉnh hơn")
        self.assertNotContains(customer.get(scene_url), "Đã lưu kích thước Trung")
        updated = {entry["id"]: entry for entry in customer.get("/api/me/garden").json()["entries"]}
        self.assertEqual(updated[edited["id"]]["current_visual"], "medium")
        self.assertTrue(updated[edited["id"]]["size_reported"])
        self.assertEqual(updated[edited["id"]]["visual"], "small")
        self.assertEqual(updated[unchanged["id"]]["current_visual"], "small")
        self.assertEqual(GardenEntry.objects.count(), 3)
        seed = next(entry for entry in received if entry["kind"] == "seed")
        self.assertEqual(customer.get(f"/khu-vuon/cay/{seed['id']}/kich-thuoc/").status_code, 404)
        invalid = customer.post(size_url, {"size": "invalid", "csrfmiddlewaretoken": csrf})
        self.assertContains(invalid, "Cập nhật kích thước Trầu bà")
        self.assertTrue(invalid.context["form"].errors)
        self.assertEqual(GardenEntry.objects.get(pk=edited["id"]).current_size, "medium")


@override_settings(SIMULATION_ENABLED=True, HOLD_SECONDS=120)
class ConcurrentApprovalTests(TransactionTestCase):
    def test_concurrent_approval_cannot_overallocate(self):
        OrderQueue.objects.get_or_create(pk=1)
        call_command("seed_sample_catalog", verbosity=0)
        user = get_user_model().objects.create_user("concurrent")
        first, _ = place(user, "first", {"TRAU-S": 3, "TRAU-M": 1}, ADDRESS)
        second, _ = place(user, "second", {"TRAU-S": 3, "TRAU-M": 1}, ADDRESS)
        barrier = Barrier(2)

        def worker(order_id):
            try:
                barrier.wait(timeout=10)
                approve(order_id, user)
                return None
            except OrderError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, [first.pk, second.pk], timeout=20))
        self.assertIsNone(results[0])
        if results[1] == "queue_order":
            approve(second.pk, user)
        else:
            self.assertIsNone(results[1])
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, "awaiting_payment")
        self.assertEqual(second.status, "short")
        self.assertEqual(Reservation.objects.filter(active=True, line__sku__code="TRAU-S").count(), 1)
        self.assertFalse(Reservation.objects.filter(line__order=second).exists())
