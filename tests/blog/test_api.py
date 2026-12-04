import socket
from unittest.mock import MagicMock, patch

import httpx
from django.contrib.auth.models import User
from django.test import SimpleTestCase
from django.urls import reverse
from pydantic_ai.models.test import TestModel
from rest_framework import status
from rest_framework.test import APITestCase

from blog.extractor import (
    MAX_RESPONSE_BYTES,
    UnsafeURLError,
    _validate_public_url,
    article_agent,
    fetch_webpage_content,
)
from blog.models import Article

PUBLIC_DNS_RESULT = [
    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
]


class ArticleAPITestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", password="testpassword"
        )
        self.staff_user = User.objects.create_user(
            username="staffuser", password="staffpassword", is_staff=True
        )
        self.article_data = {
            "title": "Test Article",
            "author": "Test Author",
            "comment": "This is a test comment.",
            "link": "http://example.com",
        }
        self.article = Article.objects.create(**self.article_data)
        self.url = reverse("api-article-list-create")

    def _mock_stream_response(
        self,
        mock_client_cls,
        html_content: str,
        status_code: int = 200,
        headers: dict | None = None,
        is_redirect: bool = False,
    ):
        mock_response = MagicMock()
        mock_response.status_code = status_code
        mock_response.is_redirect = is_redirect
        mock_response.headers = headers or {}
        mock_response.encoding = "utf-8"
        mock_response.iter_bytes.return_value = [html_content.encode("utf-8")]
        mock_response.raise_for_status.return_value = None

        mock_stream_ctx = MagicMock()
        mock_stream_ctx.__enter__.return_value = mock_response

        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.stream.return_value = mock_stream_ctx
        mock_client_cls.return_value = mock_client
        return mock_client, mock_response

    def test_list_articles(self):
        """
        Ensure we can retrieve a list of articles.
        """
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["title"], self.article_data["title"])

    def test_create_article_authenticated(self):
        """
        Ensure we can create a new article as an authenticated user.
        """
        self.client.login(username="testuser", password="testpassword")
        new_article_data = {
            "title": "New Article",
            "author": "New Author",
            "comment": "Another test comment.",
            "link": "http://newexample.com",
        }
        response = self.client.post(self.url, new_article_data, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Article.objects.count(), 2)
        self.assertEqual(Article.objects.last().title, new_article_data["title"])

    def test_create_article_unauthenticated(self):
        """
        Ensure we cannot create a new article as an unauthenticated user.
        """
        new_article_data = {
            "title": "Unauthorized Article",
            "author": "Unauthorized Author",
            "comment": "This should not be created.",
            "link": "http://unauthorized.com",
        }
        response = self.client.post(self.url, new_article_data, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            Article.objects.count(), 1
        )  # Should still be only the initial article

    def test_create_article_invalid_data(self):
        """
        Ensure we cannot create an article with invalid data.
        """
        self.client.login(username="testuser", password="testpassword")
        invalid_article_data = {
            "title": "",  # Invalid: title cannot be empty
            "author": "Invalid Author",
            "comment": "This should fail.",
            "link": "invalid-link",  # Invalid URL
        }
        response = self.client.post(self.url, invalid_article_data, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("title", response.data)
        self.assertIn("link", response.data)
        self.assertEqual(Article.objects.count(), 1)

    def test_auto_create_article_unauthenticated(self):
        """
        Ensure unauthenticated requests to auto-create are rejected.
        """
        auto_url = reverse("api-article-auto-create")
        response = self.client.post(
            auto_url, {"url": "https://example.com/article"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Article.objects.count(), 1)

    def test_auto_create_article_non_staff_forbidden(self):
        """
        Ensure authenticated non-staff users cannot access auto-create.
        """
        self.client.login(username="testuser", password="testpassword")
        auto_url = reverse("api-article-auto-create")
        response = self.client.post(
            auto_url, {"url": "https://example.com/article"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Article.objects.count(), 1)

    def test_auto_create_article_invalid_url(self):
        """
        Ensure invalid URLs return 400 Bad Request.
        """
        self.client.login(username="staffuser", password="staffpassword")
        auto_url = reverse("api-article-auto-create")
        response = self.client.post(auto_url, {"url": "not-a-valid-url"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("url", response.data)
        self.assertEqual(Article.objects.count(), 1)

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_auto_create_article_success(self, mock_client_cls, _mock_dns):
        """
        Ensure an article is automatically created from URL using LLM extraction.
        """
        self.client.login(username="staffuser", password="staffpassword")
        auto_url = reverse("api-article-auto-create")

        html = """
        <html>
            <head>
                <title>Exciting AI Breakthrough</title>
                <meta name="author" content="Alice Smith">
                <meta name="description" content="A breakthrough in neural networks.">
            </head>
            <body>
                <article>
                    <h1>Exciting AI Breakthrough</h1>
                    <p>Details about the breakthrough in AI.</p>
                </article>
            </body>
        </html>
        """
        self._mock_stream_response(mock_client_cls, html)

        test_model = TestModel(
            custom_output_args={
                "title": "Exciting AI Breakthrough",
                "author": "Alice Smith",
                "description": "A breakthrough in neural networks.",
            }
        )

        with article_agent.override(model=test_model):
            response = self.client.post(
                auto_url,
                {"url": "https://example.com/ai-article"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["title"], "Exciting AI Breakthrough")
        self.assertEqual(response.data["author"], "Alice Smith")
        self.assertEqual(response.data["comment"], "A breakthrough in neural networks.")
        self.assertEqual(response.data["link"], "https://example.com/ai-article")
        self.assertEqual(Article.objects.count(), 2)

        created_article = Article.objects.get(link="https://example.com/ai-article")
        self.assertEqual(created_article.title, "Exciting AI Breakthrough")
        self.assertIsNotNone(created_article.embedding)

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_auto_create_article_comment_override(self, mock_client_cls, _mock_dns):
        """
        Ensure user comment overrides the extracted description when provided.
        """
        self.client.login(username="staffuser", password="staffpassword")
        auto_url = reverse("api-article-auto-create")

        self._mock_stream_response(
            mock_client_cls,
            "<html><body><article>Some content</article></body></html>",
        )

        test_model = TestModel(
            custom_output_args={
                "title": "Extracted Title",
                "author": "Extracted Author",
                "description": "Extracted description that should be overridden.",
            }
        )

        with article_agent.override(model=test_model):
            response = self.client.post(
                auto_url,
                {
                    "url": "https://example.com/override-article",
                    "comment": "My personal reading notes.",
                },
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["comment"], "My personal reading notes.")
        created_article = Article.objects.get(
            link="https://example.com/override-article"
        )
        self.assertEqual(created_article.comment, "My personal reading notes.")

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_auto_create_article_fetch_http_error(self, mock_client_cls, _mock_dns):
        """
        Ensure HTTP errors when fetching the URL return 400 Bad Request.
        """
        self.client.login(username="staffuser", password="staffpassword")
        auto_url = reverse("api-article-auto-create")

        mock_request = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.is_redirect = False
        mock_response.headers = {}
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=mock_request, response=mock_response
        )
        mock_stream_ctx = MagicMock()
        mock_stream_ctx.__enter__.return_value = mock_response
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.stream.return_value = mock_stream_ctx
        mock_client_cls.return_value = mock_client

        response = self.client.post(
            auto_url,
            {"url": "https://example.com/non-existent"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("error", response.data)
        self.assertEqual(Article.objects.count(), 1)

    def test_extract_article_unauthenticated(self):
        """
        Ensure unauthenticated requests to extract endpoint are rejected.
        """
        extract_url = reverse("api-article-extract")
        response = self.client.post(
            extract_url, {"url": "https://example.com/article"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_extract_article_non_staff_forbidden(self):
        """
        Ensure authenticated non-staff users cannot access extract endpoint.
        """
        self.client.login(username="testuser", password="testpassword")
        extract_url = reverse("api-article-extract")
        response = self.client.post(
            extract_url, {"url": "https://example.com/article"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_extract_article_invalid_url(self):
        """
        Ensure invalid URLs to extract endpoint return 400 Bad Request.
        """
        self.client.login(username="staffuser", password="staffpassword")
        extract_url = reverse("api-article-extract")
        response = self.client.post(
            extract_url, {"url": "not-a-valid-url"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("url", response.data)

    def test_extract_article_rejects_private_ip(self):
        """
        Ensure SSRF attempts targeting private/metadata IPs are rejected with 400.
        """
        self.client.login(username="staffuser", password="staffpassword")
        extract_url = reverse("api-article-extract")
        response = self.client.post(
            extract_url,
            {"url": "http://169.254.169.254/latest/meta-data/"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["error"], "The requested URL is not allowed.")

    @patch(
        "blog.views.extract_article_from_url",
        side_effect=RuntimeError("sensitive-internal-secret"),
    )
    def test_extract_article_hides_internal_exception_details(self, _mock_extract):
        """
        Ensure unexpected server errors return a generic message without leaking internals.
        """
        self.client.login(username="staffuser", password="staffpassword")
        extract_url = reverse("api-article-extract")
        response = self.client.post(
            extract_url,
            {"url": "https://example.com/article"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("sensitive-internal-secret", response.data["error"])

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_extract_article_success(self, mock_client_cls, _mock_dns):
        """
        Ensure extract endpoint returns extracted fields without saving to DB.
        """
        self.client.login(username="staffuser", password="staffpassword")
        extract_url = reverse("api-article-extract")

        self._mock_stream_response(
            mock_client_cls, "<html><body><h1>Article</h1></body></html>"
        )

        test_model = TestModel(
            custom_output_args={
                "title": "Extracted Preview Title",
                "author": "John Doe",
                "description": "Preview description for admin review.",
            }
        )

        initial_count = Article.objects.count()
        with article_agent.override(model=test_model):
            response = self.client.post(
                extract_url,
                {"url": "https://example.com/preview"},
                format="json",
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["title"], "Extracted Preview Title")
        self.assertEqual(response.data["author"], "John Doe")
        self.assertEqual(
            response.data["description"], "Preview description for admin review."
        )
        # Ensure it was NOT saved to database (human in the loop review)
        self.assertEqual(Article.objects.count(), initial_count)


class ExtractorSecurityTests(SimpleTestCase):
    def test_rejects_disallowed_schemes(self):
        for bad_url in [
            "file:///etc/passwd",
            "ftp://example.com/resource",
            "javascript:alert(1)",
        ]:
            with self.subTest(url=bad_url):
                with self.assertRaises(UnsafeURLError):
                    _validate_public_url(bad_url)

    def test_rejects_private_loopback_and_link_local_ips(self):
        for bad_url in [
            "http://127.0.0.1/admin",
            "http://localhost/admin",
            "http://10.0.0.1/internal",
            "http://172.16.0.1/internal",
            "http://192.168.1.1/router",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0/",
            "http://[::1]/",
        ]:
            with self.subTest(url=bad_url):
                with self.assertRaises(UnsafeURLError):
                    _validate_public_url(bad_url)

    @patch(
        "blog.extractor.socket.getaddrinfo",
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
    )
    def test_rejects_hostname_resolving_to_private_ip(self, _mock_dns):
        with self.assertRaises(UnsafeURLError):
            _validate_public_url("https://internal.example.com/secret")

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_rejects_redirect_to_private_ip(self, mock_client_cls, _mock_dns):
        mock_response = MagicMock()
        mock_response.is_redirect = True
        mock_response.headers = {"location": "http://169.254.169.254/latest/meta-data/"}

        mock_stream_ctx = MagicMock()
        mock_stream_ctx.__enter__.return_value = mock_response
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.stream.return_value = mock_stream_ctx
        mock_client_cls.return_value = mock_client

        with self.assertRaises(UnsafeURLError):
            fetch_webpage_content("https://example.com/redirect-me")

    @patch("blog.extractor.socket.getaddrinfo", return_value=PUBLIC_DNS_RESULT)
    @patch("blog.extractor.httpx.Client")
    def test_rejects_oversized_response_body(self, mock_client_cls, _mock_dns):
        mock_response = MagicMock()
        mock_response.is_redirect = False
        mock_response.headers = {}
        mock_response.encoding = "utf-8"
        mock_response.raise_for_status.return_value = None
        mock_response.iter_bytes.return_value = [b"a" * (MAX_RESPONSE_BYTES + 1)]

        mock_stream_ctx = MagicMock()
        mock_stream_ctx.__enter__.return_value = mock_response
        mock_client = MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.stream.return_value = mock_stream_ctx
        mock_client_cls.return_value = mock_client

        with self.assertRaises(ValueError):
            fetch_webpage_content("https://example.com/huge-page")
