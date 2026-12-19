from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from Products_app.models import Product
from userCart.models import CartItem

User = get_user_model()


class CartUrlTests(TestCase):
    """Products and cart items use UUID primary keys, so the routes must accept UUIDs."""

    def setUp(self):
        self.vendor = User.objects.create_user(email="v@example.com", password="x", username="v", role="vendor")
        self.buyer = User.objects.create_user(email="b@example.com", password="x", username="b", role="buyer")
        self.product = Product.objects.create(
            vendor_id=self.vendor, product_name="Earbuds", description="d", price=8500, quantity=3, category="electronics"
        )
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def test_add_product_to_cart_by_uuid(self):
        res = self.client.post(f"/cart/cart-items/{self.product.id}", {"quantity": 1}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(CartItem.objects.filter(user=self.buyer, product=self.product).count(), 1)

    def test_remove_cart_item_by_uuid(self):
        item = CartItem.objects.create(user=self.buyer, product=self.product)
        res = self.client.delete(f"/cart/cart-items/{item.id}")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(CartItem.objects.filter(pk=item.pk).exists())


class UuidRouteTests(TestCase):
    def test_chat_and_follow_routes_accept_uuids(self):
        vendor = User.objects.create_user(email="v2@example.com", password="x", username="v2", role="vendor")
        buyer = User.objects.create_user(email="b2@example.com", password="x", username="b2", role="buyer")
        client = APIClient()
        client.force_authenticate(buyer)
        self.assertNotEqual(client.post(f"/chat/create/{vendor.id}").status_code, 404)
        self.assertNotEqual(client.post(f"/customers/vendor/{vendor.id}/follow/").status_code, 404)
