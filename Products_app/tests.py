from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from paymentapp.views import build_vendor_items
from userCart.models import CartItem

from .models import Product

User = get_user_model()


class SalePriceTests(TestCase):
    def setUp(self):
        self.vendor = User.objects.create_user(email="v@example.com", password="x", username="v", role="vendor")
        self.buyer = User.objects.create_user(email="b@example.com", password="x", username="b", role="buyer")
        self.product = Product.objects.create(
            vendor_id=self.vendor, product_name="Sneakers", description="d", price=20000, quantity=5, category="fashion"
        )
        self.vendor_client = APIClient()
        self.vendor_client.force_authenticate(self.vendor)

    def test_current_price_without_sale(self):
        self.assertFalse(self.product.on_sale)
        self.assertEqual(self.product.current_price, Decimal("20000"))

    def test_current_price_with_sale(self):
        self.product.sale_price = Decimal("15000")
        self.assertTrue(self.product.on_sale)
        self.assertEqual(self.product.current_price, Decimal("15000"))

    def test_sale_price_not_lower_is_ignored(self):
        self.product.sale_price = Decimal("25000")
        self.assertFalse(self.product.on_sale)
        self.assertEqual(self.product.current_price, Decimal("20000"))

    def test_checkout_charges_sale_price(self):
        self.product.sale_price = Decimal("15000")
        self.product.save()
        _, total = build_vendor_items([{"product_id": self.product.id, "quantity": 2}])
        self.assertEqual(total, Decimal("30000"))

    def _put(self, **extra):
        body = {
            "product_name": "Sneakers", "description": "d", "price": "20000",
            "quantity": 5, "category": "fashion", **extra,
        }
        return self.vendor_client.put(f"/products/{self.product.id}", body, format="json")

    def test_vendor_sets_and_clears_sale_price(self):
        res = self._put(sale_price="15000")
        self.assertEqual(res.status_code, 200, res.data)
        self.product.refresh_from_db()
        self.assertEqual(self.product.sale_price, Decimal("15000"))

        res = self._put(sale_price="")
        self.assertEqual(res.status_code, 200, res.data)
        self.product.refresh_from_db()
        self.assertIsNone(self.product.sale_price)

    def test_sale_price_must_be_lower(self):
        res = self._put(sale_price="20000")
        self.assertEqual(res.status_code, 400)
        self.assertIn("sale_price", res.data["errors"])

    def test_product_and_cart_expose_prices(self):
        self.product.sale_price = Decimal("15000")
        self.product.save()
        res = self.client.get(f"/products/{self.product.id}")
        self.assertEqual(res.data["sale_price"], "15000.00")
        self.assertEqual(res.data["current_price"], "15000.00")
        self.assertTrue(res.data["on_sale"])

        CartItem.objects.create(user=self.buyer, product=self.product)
        buyer = APIClient()
        buyer.force_authenticate(self.buyer)
        res = buyer.get("/cart/cart-items/")
        item = (res.data if isinstance(res.data, list) else res.data.get("results", res.data))[0]
        self.assertEqual(item["product_price"], 15000)
        self.assertEqual(item["product_original_price"], 20000)
        self.assertTrue(item["product_on_sale"])


# Liking notifies the vendor over Channels; use the in-memory layer instead of Redis.
@override_settings(CHANNEL_LAYERS={'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}})
class ProductLikeTests(TestCase):
    def setUp(self):
        self.vendor = User.objects.create_user(email="pv@example.com", password="x", username="pv", role="vendor")
        self.buyer = User.objects.create_user(email="pb@example.com", password="x", username="pb", role="buyer")
        self.product = Product.objects.create(
            vendor_id=self.vendor, product_name="Lamp", description="d", price=6000, quantity=2, category="furniture"
        )
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def test_like_then_unlike(self):
        res = self.client.post(f"/products/{self.product.id}/like/")
        self.assertTrue(res.data["has_liked"])
        self.assertEqual(res.data["likes_count"], 1)
        res = self.client.post(f"/products/{self.product.id}/like/")
        self.assertFalse(res.data["has_liked"])
        self.product.refresh_from_db()
        self.assertEqual(self.product.likes_count, 0)
        # Liking again works (the old code never deleted the like row).
        res = self.client.post(f"/products/{self.product.id}/like/")
        self.assertTrue(res.data["has_liked"])
