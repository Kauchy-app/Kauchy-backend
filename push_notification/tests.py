import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from io import StringIO
from rest_framework.test import APIClient

from .models import PushSubscription

User = get_user_model()
IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_vapid():
    out = StringIO()
    call_command("generate_vapid_keys", stdout=out)
    pairs = dict(line.split("=", 1) for line in out.getvalue().split())
    return pairs["VAPID_PUBLIC_KEY"], pairs["VAPID_PRIVATE_KEY"]


class FakePushService(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakePushService.received.append((self.path, dict(self.headers), body))
        self.send_response(410 if self.path == "/gone" else 201)
        self.end_headers()

    def log_message(self, *args):
        pass


class PushSubscriptionApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="a@example.com", password="x", username="a")
        self.client = APIClient()

    def test_requires_login(self):
        res = self.client.post("/push/subscribe/", {}, format="json")
        self.assertEqual(res.status_code, 401)

    def test_subscribe_is_idempotent_and_unsubscribe_removes(self):
        self.client.force_authenticate(self.user)
        body = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "k", "auth": "a"}}
        self.assertEqual(self.client.post("/push/subscribe/", body, format="json").status_code, 201)
        self.assertEqual(self.client.post("/push/subscribe/", body, format="json").status_code, 200)
        self.assertEqual(PushSubscription.objects.count(), 1)
        res = self.client.post("/push/unsubscribe/", {"endpoint": body["endpoint"]}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(PushSubscription.objects.count(), 0)

    @override_settings(VAPID_PUBLIC_KEY="pub", VAPID_PRIVATE_KEY="priv")
    def test_public_key_endpoint(self):
        res = self.client.get("/push/vapid-public-key/")
        self.assertEqual(res.json(), {"public_key": "pub", "enabled": True})


class PushDeliveryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = HTTPServer(("127.0.0.1", 0), FakePushService)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        super().tearDownClass()

    def test_notification_is_pushed_encrypted_and_dead_subscriptions_are_dropped(self):
        pub, priv = make_vapid()
        user = User.objects.create_user(email="b@example.com", password="x", username="b")
        # Pretend to be a browser: its own key pair and auth secret.
        receiver = ec.generate_private_key(ec.SECP256R1())
        receiver_pub = receiver.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        auth = b"0123456789abcdef"
        PushSubscription.objects.create(
            user=user, endpoint=f"{self.base}/ok", p256dh=b64url(receiver_pub), auth=b64url(auth)
        )
        PushSubscription.objects.create(
            user=user, endpoint=f"{self.base}/gone", p256dh=b64url(receiver_pub), auth=b64url(auth)
        )
        FakePushService.received.clear()

        from notification.utils import send_notification_to_user

        with override_settings(
            VAPID_PUBLIC_KEY=pub, VAPID_PRIVATE_KEY=priv, CHANNEL_LAYERS=IN_MEMORY_LAYER
        ), mock.patch(
            "push_notification.utils._run_in_background", lambda fn, *a: fn(*a)
        ), mock.patch.dict(
            "os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        ):
            send_notification_to_user(user, "Order shipped", "Your order is on the way", "order", "/orders")

        paths = sorted(p for p, _, _ in FakePushService.received)
        self.assertEqual(paths, ["/gone", "/ok"])
        _, headers, body = next(r for r in FakePushService.received if r[0] == "/ok")
        auth_header = {k.lower(): v for k, v in headers.items()}["authorization"]
        self.assertTrue(auth_header.startswith("vapid "))
        # The key the server signs with must be the public key the browser subscribed with.
        self.assertIn(f"k={pub}", auth_header)
        payload = json.loads(http_ece.decrypt(body, private_key=receiver, auth_secret=auth))
        self.assertEqual(payload["title"], "Order shipped")
        self.assertEqual(payload["link"], "/orders")
        self.assertEqual(payload["type"], "order")
        # The 410 subscription is forgotten, the good one is kept.
        self.assertEqual(
            list(PushSubscription.objects.values_list("endpoint", flat=True)), [f"{self.base}/ok"]
        )

    def test_nothing_sent_without_keys(self):
        user = User.objects.create_user(email="c@example.com", password="x", username="c")
        PushSubscription.objects.create(user=user, endpoint=f"{self.base}/ok", p256dh="k", auth="a")
        FakePushService.received.clear()
        from push_notification.utils import send_push_to_user

        with override_settings(VAPID_PUBLIC_KEY="", VAPID_PRIVATE_KEY=""):
            send_push_to_user(user, "t", "b")
        self.assertEqual(FakePushService.received, [])
