from http import HTTPStatus
from django.test import TestCase
from django.contrib.auth import get_user_model
from blog.models import Post, Category, Article
from django.utils import timezone

User = get_user_model()


class BlogViewTests(TestCase):
    def setUp(self):
        # Create a test user
        self.user = User.objects.create_user(
            username="testuser", password="testpass123"
        )

        # Create test category
        self.category = Category.objects.create(name="Test Category")

        # Create test post with detailed content
        self.post = Post.objects.create(
            author=self.user,
            title="Test Post",
            slug="test-post",
            text="This is a test post with some <strong>HTML content</strong> and multiple paragraphs.\n\nSecond paragraph here.",
            status=1,  # Published
            published_at=timezone.now(),
        )
        self.post.categories.add(self.category)

        # Create test article
        self.article = Article.objects.create(
            title="Test Article",
            author="Test Author",
            comment="Test comment",
            link="https://example.com",
        )

    def test_blog_list_view(self):
        response = self.client.get("/blog/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(len(response.context["posts"]), 1)
        self.assertEqual(response.context["posts"][0], self.post)

    def test_blog_category_view(self):
        response = self.client.get(f"/blog/category/{self.category.name}/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "blog/base.html")
        self.assertIn("posts", response.context)
        self.assertIn("category", response.context)
        self.assertEqual(response.context["category"], self.category.name)
        self.assertEqual(len(response.context["posts"]), 1)
        self.assertEqual(response.context["posts"][0], self.post)

    def test_blog_post_view(self):
        response = self.client.get(f"/blog/post/{self.post.slug}/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "blog/post.html")
        self.assertIn("post", response.context)
        self.assertEqual(response.context["post"], self.post)

    def test_blog_article_view(self):
        response = self.client.get("/articles/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "blog/article.html")
        self.assertIn("articles", response.context)
        self.assertEqual(len(response.context["articles"]), 1)
        self.assertEqual(response.context["articles"][0], self.article)

    def test_blog_post_view_invalid_slug(self):
        response = self.client.get("/blog/post/non-existent-slug/")  # Non-existent post
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_blog_category_view_no_posts(self):
        response = self.client.get("/blog/category/non-existent/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "blog/base.html")
        self.assertEqual(len(response.context["posts"]), 0)

    def test_blog_post_content_rendering(self):
        response = self.client.get(f"/blog/post/{self.post.slug}/")

        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTemplateUsed(response, "blog/post.html")

        # Check if the post title is in the response
        self.assertContains(response, self.post.title)

        # Check if the post content is in the response
        self.assertContains(response, "This is a test post with some")
        self.assertContains(response, "HTML content")
        self.assertContains(response, "Second paragraph here")

        # Check if the author is displayed
        self.assertContains(response, self.user.username)

        # Check if the category is displayed
        self.assertContains(response, self.category.name)

        # Check if the publication date is displayed (matching the new 'F j, Y' format)
        from django.template.defaultfilters import date as django_date_filter

        self.assertContains(
            response, django_date_filter(self.post.published_at, "F j, Y")
        )

    def test_draft_post_not_shown(self):
        # Create a draft post
        draft_post = Post.objects.create(
            author=self.user,
            title="Draft Post",
            slug="draft-post",
            text="This is a draft post.",
            status=0,  # Draft
        )
        draft_post.categories.add(self.category)

        # Check blog list view
        response = self.client.get("/blog/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertNotIn(draft_post, response.context["posts"])
        self.assertIn(self.post, response.context["posts"])

        # Check blog category view
        response = self.client.get(f"/blog/category/{self.category.name}/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertNotIn(draft_post, response.context["posts"])
        self.assertIn(self.post, response.context["posts"])

    def test_markdown_rendering_and_sanitization(self):
        markdown_text = (
            "This is **bold** text. This is _italic_ text.\n\n"
            "```python\nprint('Hello, Markdown!')\n```\n"
            "<h1>Dangerous Header</h1><p onclick=\"alert('XSS!')\">Click me</p><script>alert('XSS!')</script>"
        )
        markdown_post = Post.objects.create(
            author=self.user,
            title="Markdown Post",
            slug="markdown-post",
            text=markdown_text,
            status=1,  # Published
            published_at=timezone.now(),
        )
        markdown_post.categories.add(self.category)

        response = self.client.get(f"/blog/post/{markdown_post.slug}/")
        self.assertEqual(response.status_code, HTTPStatus.OK)

        # Check for correct Markdown conversion
        self.assertContains(response, "<strong>bold</strong> text")
        self.assertContains(response, "<em>italic</em> text")
        self.assertContains(
            response,
            '<div class="codehilite"><pre><span></span><code><span class="nb">print</span>',
        )
        self.assertContains(response, "Hello, Markdown!")

        # Check for HTML sanitization (e.g., script tag should be removed or escaped)
        self.assertNotContains(response, "<script>alert('XSS!')</script>")
        # The h1 tag is allowed, so it should be present
        self.assertContains(response, "<h1>Dangerous Header</h1>")
        # Ensure malicious attributes are stripped from allowed tags
        self.assertNotContains(response, "<p onclick=\"alert('XSS!')\">Click me</p>")
        # Check that the paragraph itself is present, but without the malicious attribute
        self.assertContains(response, "<p>Click me</p>")

        # Ensure the content is marked safe by Django
        self.assertContains(
            response,
            "This is <strong>bold</strong> text. This is <em>italic</em> text.",
        )

    def test_draft_post_detail_hidden_from_anonymous_and_non_staff(self):
        draft_post = Post.objects.create(
            author=self.user,
            title="Secret Draft",
            slug="secret-draft",
            text="Unpublished draft content.",
            status=0,
        )

        # Anonymous user gets 404
        response = self.client.get(f"/blog/post/{draft_post.slug}/")
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

        # Authenticated non-staff user gets 404
        self.client.force_login(self.user)
        response = self.client.get(f"/blog/post/{draft_post.slug}/")
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_draft_post_detail_accessible_to_staff(self):
        staff_user = User.objects.create_user(
            username="staffuser", password="staffpass123", is_staff=True
        )
        draft_post = Post.objects.create(
            author=staff_user,
            title="Staff Preview Draft",
            slug="staff-preview-draft",
            text="Draft preview content.",
            status=0,
        )

        self.client.force_login(staff_user)
        response = self.client.get(f"/blog/post/{draft_post.slug}/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertEqual(response.context["post"], draft_post)
        self.assertContains(response, "Draft preview content.")

    def test_search_results_escapes_snippet_html(self):
        # Unclosed HTML tag bypasses strip_tags and would execute if not escaped
        Article.objects.create(
            title="XSS Test Article",
            author="Security Tester",
            comment='Look at <img src=x onerror=alert("xss") marker text here',
            link="https://example.com/xss-test",
        )

        response = self.client.get("/blog/search/", {"q": "<img"})
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertNotContains(response, '<img src=x onerror=alert("xss")')
        self.assertContains(
            response,
            '<mark class="p-0 bg-warning">&lt;img</mark> src=x onerror=alert(&quot;xss&quot;)',
        )

    def test_markdown_lists_without_blank_line_quotes_tables_and_images(self):
        markdown_text = (
            "## Section\n\n"
            "> First quote line\n>\n> — Author\n\n"
            "Requirements include:\n"
            "- Performance\n"
            "- **Reliability**\n\n"
            "```markdown\n"
            "Inside code fence:\n"
            "- not a list\n"
            "```\n\n"
            "| Key | Value |\n"
            "| --- | --- |\n"
            "| A | 1 |\n\n"
            "---\n\n"
            "![Safe](https://example.com/img.png)\n"
            "![Unsafe](javascript:alert(1))\n"
        )
        post = Post.objects.create(
            author=self.user,
            title="Rich Markdown Post",
            slug="rich-markdown-post",
            text=markdown_text,
            status=1,
            published_at=timezone.now(),
        )
        post.categories.add(self.category)

        response = self.client.get(f"/blog/post/{post.slug}/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertContains(response, "<blockquote>")
        self.assertContains(response, "<ul>\n<li>Performance</li>")
        self.assertContains(response, "<li><strong>Reliability</strong></li>")
        self.assertContains(response, "<table>")
        self.assertContains(response, "<hr>")
        self.assertContains(
            response, '<img alt="Safe" src="https://example.com/img.png">'
        )
        # Disallowed protocol is stripped from img src
        self.assertNotContains(response, "javascript:alert(1)")
        # Code fence content is not turned into an HTML list
        self.assertNotContains(response, "<li>not a list</li>")
