import ipaddress
import os
import socket
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from django.conf import settings
import httpx
from pydantic import BaseModel, Field
from pydantic_ai import Agent

MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_REDIRECTS = 5


class UnsafeURLError(ValueError):
    """Raised when a URL targets a disallowed scheme, host, or non-public IP."""


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _validate_public_url(url: str) -> None:
    """
    Validates that the given URL uses http/https and resolves exclusively to
    publicly routable IP addresses (protecting against SSRF).
    """
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise UnsafeURLError("Only http and https URLs are allowed.")

    hostname = parsed.hostname
    if not hostname:
        raise UnsafeURLError("URL must include a valid hostname.")

    normalized_host = hostname.lower().rstrip(".")
    if normalized_host == "localhost" or normalized_host.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise UnsafeURLError("Access to local or internal hosts is not allowed.")

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not _is_public_ip(literal_ip):
            raise UnsafeURLError("Access to non-public IP addresses is not allowed.")
        return

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError("Could not resolve URL hostname.") from exc

    if not addr_info:
        raise UnsafeURLError("Could not resolve URL hostname.")

    for entry in addr_info:
        ip_str = entry[4][0]
        resolved_ip = ipaddress.ip_address(ip_str)
        if not _is_public_ip(resolved_ip):
            raise UnsafeURLError("URL resolves to a non-public IP address.")


def _get_default_model() -> str:
    configured = getattr(settings, "LLM_MODEL", None) or os.getenv(
        "LLM_MODEL", "google:gemini-3.8-flash"
    )
    if configured.startswith("google-gla:"):
        return "google:" + configured.removeprefix("google-gla:")
    return configured


DEFAULT_MODEL = _get_default_model()


class ExtractedArticle(BaseModel):
    title: str = Field(
        description="The title of the article. Maximum 200 characters.",
        max_length=200,
    )
    author: str = Field(
        description=(
            "The author of the article. If an individual author is not identified, "
            "use the name of the publication, organization, or website domain. Max 200 characters."
        ),
        max_length=200,
    )
    description: str = Field(
        description="A concise summary or description of the article's core content."
    )


article_agent = Agent(
    model=DEFAULT_MODEL,
    output_type=ExtractedArticle,
    defer_model_check=True,
    system_prompt=(
        "You are an expert content analyzer. Given the URL, metadata, and text content "
        "of a webpage, extract the title of the article, the author's name (or site/publication "
        "name if the author is not explicitly stated), and provide a concise description/summary."
    ),
)


def fetch_webpage_content(url: str, timeout: float = 10.0) -> str:
    """
    Fetches the web page at url and returns structured text including metadata and body.
    """
    _validate_public_url(url)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    }
    current_url = url
    html_content = ""
    with httpx.Client(
        timeout=timeout, follow_redirects=False, headers=headers
    ) as client:
        for redirect_count in range(MAX_REDIRECTS + 1):
            with client.stream("GET", current_url) as response:
                if response.is_redirect and "location" in response.headers:
                    if redirect_count >= MAX_REDIRECTS:
                        raise UnsafeURLError("Too many redirects.")
                    current_url = urljoin(current_url, response.headers["location"])
                    _validate_public_url(current_url)
                    continue

                response.raise_for_status()

                content_length = response.headers.get("content-length")
                if content_length is not None:
                    try:
                        parsed_length = int(content_length)
                    except ValueError:
                        parsed_length = None
                    if parsed_length is not None and parsed_length > MAX_RESPONSE_BYTES:
                        raise ValueError("Response body exceeds maximum allowed size.")

                chunks: list[bytes] = []
                total_bytes = 0
                for chunk in response.iter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > MAX_RESPONSE_BYTES:
                        raise ValueError("Response body exceeds maximum allowed size.")
                    chunks.append(chunk)

                encoding = response.encoding or "utf-8"
                html_content = b"".join(chunks).decode(encoding, errors="replace")
                break

    soup = BeautifulSoup(html_content, "html.parser")

    # Remove non-content tags
    for tag in soup(
        ["script", "style", "nav", "footer", "header", "aside", "noscript"]
    ):
        tag.decompose()

    meta_parts = []
    if soup.title and soup.title.string:
        meta_parts.append(f"HTML Title: {soup.title.string.strip()}")

    # Meta author candidates
    author_meta = (
        soup.find("meta", attrs={"name": "author"})
        or soup.find("meta", attrs={"property": "article:author"})
        or soup.find("meta", attrs={"name": "byl"})
        or soup.find("meta", attrs={"name": "twitter:creator"})
    )
    if author_meta and author_meta.get("content"):
        meta_parts.append(f"Author Meta: {author_meta['content'].strip()}")

    # Meta description candidates
    desc_meta = (
        soup.find("meta", attrs={"name": "description"})
        or soup.find("meta", attrs={"property": "og:description"})
        or soup.find("meta", attrs={"name": "twitter:description"})
    )
    if desc_meta and desc_meta.get("content"):
        meta_parts.append(f"Description Meta: {desc_meta['content'].strip()}")

    # OpenGraph title candidates
    og_title = soup.find("meta", attrs={"property": "og:title"}) or soup.find(
        "meta", attrs={"name": "twitter:title"}
    )
    if og_title and og_title.get("content"):
        meta_parts.append(f"OG Title: {og_title['content'].strip()}")

    # Main article body
    main_el = soup.find("article") or soup.find("main") or soup.body or soup
    body_text = main_el.get_text(separator=" ", strip=True)

    truncated_body = body_text[:12000]
    metadata_section = "\n".join(meta_parts) if meta_parts else "None"

    return (
        f"Article URL: {url}\n\n"
        f"Metadata:\n{metadata_section}\n\n"
        f"Extracted Content:\n{truncated_body}"
    )


def ensure_api_key(agent: Agent | None = None):
    """
    Ensure GOOGLE_API_KEY is synchronized from GEMINI_API_KEY if present,
    or raise a clear descriptive error if missing.
    """
    target_agent = agent if agent is not None else article_agent
    override_model = getattr(target_agent, "_override_model", None)
    if override_model is not None and override_model.get() is not None:
        return

    gemini_key = getattr(settings, "GEMINI_API_KEY", None) or os.environ.get(
        "GEMINI_API_KEY"
    )
    google_key = getattr(settings, "GOOGLE_API_KEY", None) or os.environ.get(
        "GOOGLE_API_KEY"
    )

    if gemini_key and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = gemini_key

    if not os.environ.get("GOOGLE_API_KEY") and not google_key and not gemini_key:
        raise ValueError(
            "GEMINI_API_KEY o GOOGLE_API_KEY no está configurada en el servidor."
        )


def extract_article_from_url(
    url: str, agent: Agent | None = None, timeout: float = 10.0
) -> ExtractedArticle:
    """
    Fetches the webpage at the given URL and uses Pydantic AI to extract
    the title, author, and description.
    """
    _validate_public_url(url)
    ensure_api_key(agent)
    content_prompt = fetch_webpage_content(url, timeout=timeout)
    active_agent = agent if agent is not None else article_agent
    result = active_agent.run_sync(content_prompt)
    return result.output
