from functools import wraps

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe


class SecurityHeaders:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
            "connect-src 'self'; object-src 'none'; form-action 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; worker-src 'self'; manifest-src 'self'",
        )
        response.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=(), microphone=()")
        return response


@require_safe
@never_cache
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return HttpResponse("unavailable\n", status=503, content_type="text/plain")
    return HttpResponse("ok\n", content_type="text/plain")


def role_required(role, *, api=False):
    def decorate(view):
        @never_cache
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                if api:
                    return JsonResponse({"error": "Sign in to continue.", "code": "sign_in"}, status=401)
                return redirect("login")
            if user.role != role:
                if api:
                    return JsonResponse({"error": "This action requires a driver account.", "code": "role"}, status=403)
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapped
    return decorate


def csrf_failed(request, reason=""):
    message = "Your session could not be verified. Refresh the page or sign in again."
    if request.path.startswith("/api/"):
        response = JsonResponse({"error": message, "code": "csrf"}, status=403)
        response.headers["Cache-Control"] = "no-store"
        return response
    return render(request, "403.html", {"detail": message}, status=403)
