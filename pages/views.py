import time
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.http import FileResponse, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

from django.utils.html import strip_tags

from blog.models import Activity, Post
from blog.views import _markdown_to_html

from .forms import ContactForm


@require_GET
@cache_control(max_age=60 * 60 * 24, immutable=True, public=True)  # one day
def favicon(request: HttpRequest) -> HttpResponse:
    file = (settings.BASE_DIR / "static" / "img" / "favicon.png").open("rb")
    return FileResponse(file)


def home(request):
    activities = Activity.objects.order_by("-created_at")[:5]
    latest_posts = Post.objects.filter(status=1).order_by("-created_at")[:3]
    for post in latest_posts:
        post.plain_text_preview = strip_tags(_markdown_to_html(post.text))[:160]
    context = {
        "activities": activities,
        "latest_posts": latest_posts,
    }
    return render(request, "pages/home.html", context)


def _get_client_ip(request: HttpRequest) -> str:
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if x_forwarded_for:
        first_hop = x_forwarded_for.split(",")[0].strip()
        if first_hop:
            return first_hop
    return request.META.get("REMOTE_ADDR", "")


def contact(request):
    if request.method != "POST":
        form = ContactForm()
        return render(request, "pages/contact.html", {"form": form})

    ip_address = _get_client_ip(request)
    cache_key = f"contact_form_{ip_address}"

    # Check if this IP has submitted in the last hour (production only)
    if not settings.DEBUG and cache.get(cache_key):
        messages.warning(
            request,
            "You have already submitted the form recently. Please try again later.",
        )
        return HttpResponseRedirect(reverse("contact"))

    form = ContactForm(request.POST)
    if not form.is_valid():
        return render(request, "pages/contact.html", {"form": form})

    # Simulate email sending delay in development
    if settings.DEBUG:
        time.sleep(2)

    name = form.cleaned_data["name"]
    email = form.cleaned_data["email"]
    message = form.cleaned_data["message"]
    message_body = f"Name: {name}\nEmail: {email}\n\nMessage:\n{message}"

    default_from = getattr(settings, "DEFAULT_FROM_EMAIL", None)
    if default_from == "webmaster@localhost":
        default_from = None
    from_email = default_from or settings.EMAIL_HOST_USER or "noreply@cacrespo.xyz"

    email_message = EmailMessage(
        subject=f"Contact Form submission from {name}",
        body=message_body,
        from_email=from_email,
        to=["lvccrespo@gmail.com"],
        reply_to=[email],
    )
    email_message.send()
    messages.success(request, "Your message has been sent successfully! Thank you. ✨")

    # Set cache for this IP for 1 hour (production only)
    if not settings.DEBUG:
        cache.set(cache_key, True, 3600)

    return HttpResponseRedirect(reverse("contact"))


# def about(request):
#    return render(request, "pages/about.html", {})
