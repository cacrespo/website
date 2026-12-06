import logging
import re
from itertools import chain

import bleach
import markdown
from django.shortcuts import get_object_or_404, render
import httpx
from rest_framework import generics, permissions, status, views
from rest_framework.permissions import IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from django.urls import reverse
from django.utils.html import escape, strip_tags
from django.utils.safestring import mark_safe

from blog.extractor import UnsafeURLError, extract_article_from_url
from blog.models import Post, Article
from blog.serializers import ArticleAutoCreateSerializer, ArticleSerializer


_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_TOP_LEVEL_LIST_RE = re.compile(r"^(?:[-*+]|\d+\.)[ \t]+\S")
_ANY_LIST_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+")


def _normalize_markdown_lists(markdown_text: str) -> str:
    """
    Inserts a blank line before top-level Markdown lists that directly follow
    a paragraph line (CommonMark/GFM style), since python-markdown requires
    a blank line before lists. Ignores content inside fenced code blocks.
    """
    lines = markdown_text.replace("\r\n", "\n").split("\n")
    normalized = []
    fence_char = None
    fence_len = 0

    for line in lines:
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = None
                fence_len = 0
            normalized.append(line)
            continue

        if (
            fence_char is None
            and _TOP_LEVEL_LIST_RE.match(line)
            and normalized
            and normalized[-1].strip()
            and not _ANY_LIST_RE.match(normalized[-1])
        ):
            normalized.append("")

        normalized.append(line)

    return "\n".join(normalized)


def _markdown_to_html(markdown_text):
    """
    Converts Markdown text to HTML and sanitizes it.
    """
    normalized_text = _normalize_markdown_lists(markdown_text)
    html = markdown.markdown(
        normalized_text,
        extensions=["fenced_code", "codehilite", "tables", "sane_lists"],
    )
    # Define allowed tags and attributes for sanitization
    allowed_tags = [
        "a",
        "abbr",
        "acronym",
        "b",
        "blockquote",
        "code",
        "del",
        "em",
        "hr",
        "i",
        "img",
        "li",
        "ol",
        "p",
        "s",
        "strong",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "pre",
        "div",
        "span",
        "br",
    ]
    allowed_attrs = {
        "*": ["id", "class"],
        "a": ["href", "title"],
        "abbr": ["title"],
        "acronym": ["title"],
        "img": ["src", "alt", "title"],
        "td": ["align"],
        "th": ["align"],
    }
    sanitized_html = bleach.clean(
        html,
        tags=allowed_tags,
        attributes=allowed_attrs,
        protocols=["http", "https", "mailto"],
        strip=True,
    )
    return mark_safe(sanitized_html)


def blog_list(request):
    posts = Post.objects.filter(status=1).order_by("-created_at")
    for post in posts:
        # Convert Markdown to HTML, then strip HTML tags for plain text preview
        post.plain_text_preview = strip_tags(_markdown_to_html(post.text))
    context = {
        "posts": posts,
    }
    return render(request, "blog/base.html", context)


def blog_category(request, category):
    posts = Post.objects.filter(categories__name__contains=category, status=1).order_by(
        "-created_at"
    )
    for post in posts:
        # Convert Markdown to HTML, then strip HTML tags for plain text preview
        post.plain_text_preview = strip_tags(_markdown_to_html(post.text))
    context = {
        "category": category,
        "posts": posts,
    }
    return render(request, "blog/base.html", context)


def blog_post(request, slug):
    posts = (
        Post.objects.all() if request.user.is_staff else Post.objects.filter(status=1)
    )
    post = get_object_or_404(posts, slug=slug)
    post.html_text = _markdown_to_html(post.text)  # Convert Markdown to HTML

    # Find related posts using semantic search (excluding the current post)
    related_posts = []
    if post.embedding is not None:
        from pgvector.django import CosineDistance

        related_posts = (
            Post.objects.filter(status=1)
            .exclude(pk=post.pk)
            .alias(distance=CosineDistance("embedding", post.embedding))
            .order_by("distance")[:3]
        )

    context = {
        "post": post,
        "related_posts": related_posts,
    }
    return render(request, "blog/post.html", context)


def blog_article(request):
    articles = Article.objects.order_by("-created_at")
    context = {
        "articles": articles,
    }
    return render(request, "blog/article.html", context)


def search_results(request):
    query = request.GET.get("q")
    processed_results = []
    if query:
        # Full-text search cosine distance + literal
        post_results = Post.objects.search(query, status=1)
        article_results = Article.objects.search(query)

        combined_results = sorted(
            chain(post_results, article_results),
            key=lambda instance: instance.created_at,
            reverse=True,
        )

        for result in combined_results:
            if isinstance(result, Post):
                text_content = result.text
                url = reverse("blog_post", args=[result.slug])
                is_external = False
                categories = result.categories.all()
                item_type = "Post"
            elif isinstance(result, Article):
                text_content = result.comment
                url = result.link
                is_external = True
                categories = None
                item_type = "Article"
            else:
                continue

            # Convert markdown to HTML for display in search results snippet if it's a Post
            if isinstance(result, Post):
                display_text_content = _markdown_to_html(text_content)
            else:
                display_text_content = text_content

            text = strip_tags(
                display_text_content
            )  # Strip tags from the HTML for snippet generation
            position = text.lower().find(query.lower())
            snippet = ""
            if position != -1:
                start = max(0, position - 50)
                end = min(len(text), position + len(query) + 50)
                raw_snippet = text[start:end]
                escaped_snippet = escape(raw_snippet)
                escaped_query = escape(query)
                highlighted_snippet = re.sub(
                    f"({re.escape(escaped_query)})",
                    r'<mark class="p-0 bg-warning">\1</mark>',
                    escaped_snippet,
                    flags=re.IGNORECASE,
                )
                snippet = mark_safe(f"...{highlighted_snippet}...")

            processed_results.append(
                {
                    "type": item_type,
                    "title": result.title,
                    "url": url,
                    "date": result.created_at,
                    "snippet": snippet,
                    "is_external": is_external,
                    "categories": categories,
                    "text": display_text_content,  # Pass the HTML text to the context
                }
            )

    context = {
        "query": query,
        "results": processed_results,
    }
    return render(request, "blog/search_results.html", context)


class ArticleListCreateAPIView(generics.ListCreateAPIView):
    """
    API endpoint that allows articles to be viewed or created.

    **GET:**
    Returns a list of all existing articles.
    No authentication is required for this method.

    **POST:**
    Creates a new article.
    Authentication is required for this method.

    *Request body:*
    ```json
    {
        "title": "string",
        "author": "string",
        "comment": "string",
        "link": "string (URL)"
    }
    ```
    """

    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]


logger = logging.getLogger(__name__)


def _extract_article_or_error(url: str):
    """
    Helper function to extract article details or return an appropriate error Response.
    """
    try:
        extracted = extract_article_from_url(url)
        return extracted, None
    except UnsafeURLError:
        logger.warning("Blocked unsafe URL during article extraction: %s", url)
        return None, Response(
            {"error": "The requested URL is not allowed."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    except httpx.HTTPStatusError as e:
        logger.warning(
            "HTTP %s error fetching URL for article extraction: %s",
            e.response.status_code,
            url,
        )
        return None, Response(
            {"error": f"Failed to fetch URL: HTTP {e.response.status_code}"},
            status=status.HTTP_400_BAD_REQUEST,
        )
    except httpx.RequestError:
        logger.exception("Network error connecting to URL: %s", url)
        return None, Response(
            {"error": "Failed to connect to the requested URL."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    except Exception:
        logger.exception("Error extracting article from URL: %s", url)
        return None, Response(
            {"error": "Failed to extract article from the requested URL."},
            status=status.HTTP_400_BAD_REQUEST,
        )


class ArticleExtractAPIView(views.APIView):
    """
    API endpoint that extracts article details from a URL using Pydantic AI
    without saving them to the database. Useful for autofilling forms in Django Admin.

    **POST:**
    Extracts article title, author, and description from a URL.
    Staff/admin authentication is required.

    *Request body:*
    ```json
    {
        "url": "https://example.com/some-article"
    }
    ```
    """

    permission_classes = [permissions.IsAdminUser]

    def post(self, request, *args, **kwargs):
        serializer = ArticleAutoCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        url = serializer.validated_data["url"]
        extracted, error_response = _extract_article_or_error(url)
        if error_response is not None:
            return error_response

        return Response(
            {
                "title": extracted.title[:200],
                "author": extracted.author[:200],
                "description": extracted.description,
            },
            status=status.HTTP_200_OK,
        )


class ArticleAutoCreateAPIView(views.APIView):
    """
    API endpoint that automatically creates an article from a URL.
    Extracts title, author, and description using Pydantic AI.

    **POST:**
    Creates a new article from a given URL.
    Staff/admin authentication is required for this method.

    *Request body:*
    ```json
    {
        "url": "https://example.com/some-article",
        "comment": "optional comment override"
    }
    ```
    """

    permission_classes = [permissions.IsAdminUser]

    def post(self, request, *args, **kwargs):
        serializer = ArticleAutoCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        url = serializer.validated_data["url"]
        user_comment = serializer.validated_data.get("comment", "").strip()

        extracted, error_response = _extract_article_or_error(url)
        if error_response is not None:
            return error_response

        comment = user_comment if user_comment else extracted.description
        article = Article.objects.create(
            title=extracted.title[:200],
            author=extracted.author[:200],
            comment=comment,
            link=url,
        )

        response_serializer = ArticleSerializer(article)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)
