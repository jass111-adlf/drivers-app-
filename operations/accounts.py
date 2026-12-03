import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .forms import LoginForm
from .models import Account, LoginWindow


def destination(user):
    return "dashboard" if user.role == Account.Role.ADMIN else "driver"


@require_GET
@never_cache
def home(request):
    return redirect(destination(request.user) if request.user.is_authenticated else "login")


def check_login_budget(request, username):
    ip = request.META.get("REMOTE_ADDR", "unknown")
    now = timezone.now()
    window = now.replace(minute=now.minute - (now.minute % 15), second=0, microsecond=0)
    # A proxy can aggregate IPs. Keep the IP-wide ceiling high enough for a shift sign-in.
    identities = [(ip, 300), (f"{ip}:{username}", 12)]
    with transaction.atomic():
        rows = []
        for identity, limit in identities:
            key = hmac.new(settings.SECRET_KEY.encode(), identity.encode(), hashlib.sha256).hexdigest()
            row, _ = LoginWindow.objects.select_for_update().get_or_create(key=key, opens_at=window)
            if row.attempts >= limit:
                return False
            rows.append(row)
        for row in rows:
            row.attempts += 1
            row.save(update_fields=["attempts"])
    return True


@require_http_methods(["GET", "POST"])
@never_cache
def sign_in(request):
    if request.user.is_authenticated:
        return redirect(destination(request.user))
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"]
        if not check_login_budget(request, username):
            form.add_error(None, "Too many sign-in attempts. Try again in 15 minutes.")
            return render(request, "login.html", {"form": form}, status=429)
        user = authenticate(request, username=username, password=form.cleaned_data["password"])
        if user is not None:
            login(request, user)
            request.session.set_expiry(timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE))
            return redirect(destination(user))
        form.add_error(None, "The username or password is incorrect.")
    return render(request, "login.html", {"form": form})


@require_POST
@never_cache
def sign_out(request):
    logout(request)
    messages.success(request, "You signed out.")
    return redirect("login")
