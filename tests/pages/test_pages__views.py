from http import HTTPStatus
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from blog.models import Activity, Post
from pages.forms import ContactForm

User = get_user_model()


class FaviconTests(TestCase):
    def test_get(self):
        response = self.client.get("/favicon.ico")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response["Cache-Control"], "max-age=86400, immutable, public")
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertGreater(len(response.getvalue()), 0)


class HomeViewTests(TestCase):
    def setUp(self):
        # Create test activities
        self.activity1 = Activity.objects.create(
            details="Test Activity 1", link="https://example.com/1", link_hpv="Link 1"
        )
        self.activity2 = Activity.objects.create(
            details="Test Activity 2", link="https://example.com/2", link_hpv="Link 2"
        )
        self.activity3 = Activity.objects.create(
            details="Test Activity 3", link="https://example.com/3", link_hpv="Link 3"
        )

    def test_get(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "pages/home.html")
        self.assertIn("activities", response.context)
        self.assertEqual(len(response.context["activities"]), 3)
        self.assertIn("latest_posts", response.context)

    def test_get_with_latest_posts(self):
        user = User.objects.create_user(username="author", password="password")
        Post.objects.create(
            author=user,
            title="Published Post",
            slug="published-post",
            text="Hello world from markdown content.",
            status=1,
        )
        Post.objects.create(
            author=user,
            title="Draft Post",
            slug="draft-post",
            text="Draft content.",
            status=0,
        )

        response = self.client.get("/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(len(response.context["latest_posts"]), 1)
        self.assertEqual(response.context["latest_posts"][0].title, "Published Post")
        self.assertContains(response, "Latest from the Blog")
        self.assertContains(response, "Published Post")
        self.assertNotContains(response, "Draft Post")


class ContactViewTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_get(self):
        response = self.client.get(reverse("contact"))
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "pages/contact.html")
        self.assertIsInstance(response.context["form"], ContactForm)

    def test_post_valid_data(self):
        form_data = {
            "name": "Test User",
            "email": "test@example.com",
            "message": "This is a test message.",
            "validator": "mostaza",
        }
        response = self.client.post(reverse("contact"), data=form_data)

        self.assertEqual(response.status_code, HTTPStatus.FOUND)  # 302 redirect
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            mail.outbox[0].subject, "Contact Form submission from Test User"
        )
        self.assertEqual(mail.outbox[0].from_email, "noreply@cacrespo.xyz")
        self.assertEqual(mail.outbox[0].reply_to, ["test@example.com"])

    @override_settings(DEBUG=False)
    def test_post_rate_limited_by_x_forwarded_for(self):
        form_data = {
            "name": "Test User",
            "email": "test@example.com",
            "message": "This is a test message.",
            "validator": "mostaza",
        }
        first = self.client.post(
            reverse("contact"),
            data=form_data,
            HTTP_X_FORWARDED_FOR="203.0.113.10, 10.0.0.1",
        )
        self.assertEqual(first.status_code, HTTPStatus.FOUND)
        self.assertEqual(len(mail.outbox), 1)

        # Second request from same forwarded client IP is rate-limited
        second = self.client.post(
            reverse("contact"),
            data=form_data,
            HTTP_X_FORWARDED_FOR="203.0.113.10, 10.0.0.2",
        )
        self.assertEqual(second.status_code, HTTPStatus.FOUND)
        self.assertEqual(len(mail.outbox), 1)

        # Request from a different forwarded client IP succeeds
        third = self.client.post(
            reverse("contact"),
            data=form_data,
            HTTP_X_FORWARDED_FOR="203.0.113.20, 10.0.0.1",
        )
        self.assertEqual(third.status_code, HTTPStatus.FOUND)
        self.assertEqual(len(mail.outbox), 2)

    def test_post_invalid_data(self):
        form_data = {
            "name": "Test User",
            "email": "",  # Invalid email
            "message": "This is a test message.",
            "validator": "mostaza",
        }
        response = self.client.post(reverse("contact"), data=form_data)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("form", response.context)
        self.assertTrue(response.context["form"].errors)

    def test_post_invalid_validator(self):
        form_data = {
            "name": "Test User",
            "email": "test@example.com",
            "message": "This is a test message.",
            "validator": "incorrecto",
        }
        response = self.client.post(reverse("contact"), data=form_data)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("form", response.context)
        self.assertIn("validator", response.context["form"].errors)

    def test_post_empty_message(self):
        form_data = {
            "name": "Test User",
            "email": "test@example.com",
            "message": "",
            "validator": "mostaza",
        }
        response = self.client.post(reverse("contact"), data=form_data)

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("form", response.context)
        self.assertIn("message", response.context["form"].errors)


# class AboutViewTests(SimpleTestCase):
#    def test_get(self):
#        response = self.client.get("/about/")
#
#        self.assertEqual(response.status_code, HTTPStatus.OK)
#        self.assertTemplateUsed(response, "pages/about.html")
