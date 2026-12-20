from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .models import KauchModel, PostModel

User = get_user_model()


class PostCounterTests(TestCase):
    """Likes, comments, bookmarks and follows must change the counters shown in the app."""

    def setUp(self):
        self.vendor = User.objects.create_user(email="v@example.com", password="x", username="v", role="vendor")
        self.buyer = User.objects.create_user(email="b@example.com", password="x", username="b", role="buyer")
        self.kauch = KauchModel.objects.create(owner=self.vendor, name="Tobi Gadgets")
        self.post = PostModel.objects.create(kauch=self.kauch, description="d", media_type="video", media_url="https://x/v.mp4")
        self.client = APIClient()
        self.client.force_authenticate(self.buyer)

    def test_like_then_unlike(self):
        res = self.client.post(f"/kauch/posts/{self.post.id}/like/")
        self.assertEqual(res.data, {"liked": True, "likes_count": 1})
        res = self.client.post(f"/kauch/posts/{self.post.id}/like/")
        self.assertEqual(res.data, {"liked": False, "likes_count": 0})

    def test_comment_counts(self):
        res = self.client.post(f"/kauch/posts/{self.post.id}/comments/", {"text": "Nice"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.post.refresh_from_db()
        self.assertEqual(self.post.comments_count, 1)

    def test_bookmark_counts(self):
        self.client.post(f"/kauch/posts/{self.post.id}/bookmark/")
        self.post.refresh_from_db()
        self.assertEqual(self.post.bookmarks_count, 1)

    def test_follow_counts(self):
        self.client.post(f"/kauch/{self.kauch.id}/follow/")
        self.kauch.refresh_from_db()
        self.assertEqual(self.kauch.followers_count, 1)
