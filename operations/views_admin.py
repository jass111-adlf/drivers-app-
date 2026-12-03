from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import FileResponse, Http404, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_GET, require_http_methods

from .day_archive import stream_day_archive
from .domain import MAXIMUM, MINIMUM, archived_route_evidence, audit, expiration_for, route_summary, split_photos, upload_status
from .forms import AccountForm, AssignmentForm, ReasonForm, RouteUpdateForm, VanForm
from .http import role_required
from .models import Account, Audit, Photo, Route, Shift, Stop, UploadStatus, Van
from .route_updates import RouteUpdateError, update_route
from .storage import StorageUnavailable, evidence_store

admin_required = role_required(Account.Role.ADMIN)


def live_routes():
    return Route.objects.filter(shift__expires_at__gt=timezone.now()).select_related("shift__driver", "shift__van")


def evidence_routes():
    photos = Photo.objects.select_related("van", "uploader").order_by("created_at", "id")
    return live_routes().prefetch_related(
        "stops", Prefetch("shift__photos", queryset=photos),
        Prefetch("inspection_archive__shift__photos", queryset=photos),
    )


@admin_required
@require_GET
def dashboard(request):
    now = timezone.localdate()
    try:
        selected_day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        selected_day = now
    routes = list(live_routes().filter(shift__service_date=selected_day).prefetch_related("stops", "shift__photos"))
    rows = []
    photos_by_shift = {}
    for route in routes:
        if route.shift_id not in photos_by_shift:
            photos_by_shift[route.shift_id] = split_photos(route.shift.photos.all(), route.shift)
        summary = route_summary(route, photos_by_shift[route.shift_id])
        rows.append({"route": route, **summary})

    status_choices = {"scheduled": "Scheduled", "in-progress": "In progress", "ready": "Ready to submit", "submitted": "Submitted"}
    upload_choices = dict(UploadStatus.choices)
    filters = {key: request.GET.get(key, "").strip() for key in ("driver", "van", "route", "stop", "status", "upload")}
    visible = []
    for row in rows:
        route = row["route"]
        if filters["driver"] and filters["driver"] != str(route.shift.driver_id):
            continue
        if filters["van"] and filters["van"] != str(route.shift.van_id):
            continue
        if filters["route"] and filters["route"].casefold() not in route.name.casefold():
            continue
        stop_number = filters["stop"].lstrip("0")
        if filters["stop"] and not any(stop_number == str(stop["position"]) for stop in row["stops"]):
            continue
        if filters["status"] and filters["status"] != row["status"]:
            continue
        if filters["upload"] and filters["upload"] != row["upload_status"]:
            continue
        row["status_label"] = status_choices[row["status"]]
        visible.append(row)

    photos = [photo for targets in photos_by_shift.values() for entries in targets.values() for photo in entries]
    context = {
        "day": selected_day, "tomorrow": now + timedelta(days=1),
        "previous_day": selected_day - timedelta(days=1) if selected_day > date.min else selected_day,
        "next_day": selected_day + timedelta(days=1) if selected_day < date.max else selected_day,
        "filters": filters, "status_choices": status_choices, "upload_choices": upload_choices,
        "drivers": Account.objects.filter(role=Account.Role.DRIVER).order_by("first_name", "username"),
        "vans": Van.objects.all(), "rows": visible,
        "route_count": len(rows), "van_count": len({route.shift.van_id for route in routes}),
        "submitted": sum(row["submitted"] for row in rows),
        "stops_complete": sum(row["complete"] for row in rows),
        "stops_total": sum(row["total"] for row in rows),
        "pending_photos": sum(photo.state == Photo.State.PENDING for photo in photos),
        "failed_photos": sum(photo.state in {Photo.State.FAILED, Photo.State.MISSING} for photo in photos),
    }
    return render(request, "dashboard.html", context)


@admin_required
@require_GET
def download_day(request):
    try:
        day = date.fromisoformat(request.GET["date"]) if "date" in request.GET else timezone.localdate()
    except ValueError as exc:
        raise Http404("Choose a valid assignment date.") from exc
    routes = list(evidence_routes().filter(shift__service_date=day))
    if not routes:
        raise Http404("There are no retained routes for this date.")
    try:
        store = evidence_store()
    except StorageUnavailable:
        return render(request, "unavailable.html", status=503)
    response = StreamingHttpResponse(stream_day_archive(day, routes, store), content_type="application/zip")
    response.headers["Content-Disposition"] = content_disposition_header(True, f"fleet-{day.isoformat()}.zip")
    return response


@admin_required
@require_http_methods(["GET", "POST"])
def assign(request):
    try:
        default_day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        default_day = timezone.localdate() + timedelta(days=1)
    form = AssignmentForm(request.POST or None, initial={"service_date": default_day})
    if request.method == "POST" and form.is_valid():
        values = form.cleaned_data
        day, driver, van = values["service_date"], values["driver"], values["van"]
        try:
            with transaction.atomic():
                # Route updates acquire the driver and van locks in this order as well.
                driver = Account.objects.select_for_update().get(pk=driver.pk, is_active=True)
                van = Van.objects.select_for_update().get(pk=van.pk, active=True)
                shift = Shift.objects.select_for_update().filter(service_date=day, driver=driver, van=van).first()
                if shift is None:
                    conflicting = Shift.objects.filter(service_date=day, routes__isnull=False).filter(Q(driver=driver) | Q(van=van))
                    if conflicting.exists():
                        raise RouteUpdateError("That driver or van already has a different assignment for this date.")
                    shift = Shift.objects.create(service_date=day, driver=driver, van=van, expires_at=expiration_for(day))
                elif shift.expires_at <= timezone.now():
                    raise RouteUpdateError("That date is outside the retention window.")
                route = Route.objects.create(shift=shift, name=values["name"])
                Stop.objects.bulk_create([
                    Stop(route=route, position=position, label=f"{position:02d}")
                    for position in range(1, values["drop_count"] + 1)
                ])
                audit(request.user, "Route assigned", f"{route.name} · {driver.label} · {van.code} · {values['drop_count']} drops", shift)
            messages.success(request, f"{route.name} assigned to {driver.label}.")
            return redirect("route-detail", pk=route.pk)
        except (Account.DoesNotExist, Van.DoesNotExist):
            form.add_error(None, "The driver or van is no longer active. Select an active assignment.")
        except RouteUpdateError as exc:
            form.add_error(None, str(exc))
    return render(request, "form.html", {
        "form": form, "title": "New assignment", "description": "Choose the driver, van and delivery drops for this route.",
        "action": "Create assignment", "back": reverse("dashboard"),
    })


@admin_required
@require_GET
def route_detail(request, pk):
    route = get_object_or_404(evidence_routes(), pk=pk)
    shift = route.shift
    targets = split_photos(shift.photos.all(), shift)
    summary = route_summary(route, targets)

    def section(title, kind, counts, stop_id=None):
        return {
            "title": title, "required": MINIMUM[kind], "maximum": MAXIMUM[kind],
            "items": targets.get((kind, stop_id), []), "counts": counts,
            "status": upload_status(counts, counts["verified"] >= MINIMUM[kind]),
        }

    sections = [section("Start inspection", Photo.Kind.START, summary["start"])]
    sections.extend(
        section(f'Drop {stop["position"]:02d}', Photo.Kind.DELIVERY, stop, stop["id"])
        for stop in summary["stops"]
    )
    sections.append(section("End inspection", Photo.Kind.END, summary["end"]))
    superseded, removed = archived_route_evidence(route)
    return render(request, "route_detail.html", {
        "route": route, "shift": shift, "summary": summary, "sections": sections,
        "superseded": superseded, "removed": removed,
    })


def route_form_context(route, form, title, action, description):
    return {
        "route": route, "form": form, "title": title, "action": action, "description": description,
        "back": reverse("route-detail", kwargs={"pk": route.id}),
    }


@admin_required
@require_http_methods(["GET", "POST"])
def route_update(request, pk):
    route = get_object_or_404(live_routes(), pk=pk)
    form = RouteUpdateForm(request.POST or None, shift=route.shift, initial={
        "drop_count": route.stops.count(), "driver": route.shift.driver_id, "van": route.shift.van_id,
    })
    if request.method == "POST" and form.is_valid():
        try:
            changed = update_route(route, actor=request.user, **form.cleaned_data)
        except RouteUpdateError as exc:
            form.add_error(None, str(exc))
        except (Account.DoesNotExist, Van.DoesNotExist, IntegrityError):
            form.add_error(None, "The assignment changed while you were editing it. Reopen the route to try again.")
        else:
            messages.success(request, "Route updated." if changed else "The route already has these details.")
            return redirect("route-detail", pk=pk)
    return render(request, "form.html", route_form_context(
        route, form, "Update route", "Save route",
        "Change the drop count, driver or van for this route. Existing evidence stays available.",
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def reopen(request, pk):
    route = get_object_or_404(live_routes(), pk=pk)
    form = ReasonForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            get_object_or_404(Shift.objects.select_for_update(), pk=route.shift_id, expires_at__gt=timezone.now())
            current = get_object_or_404(Route.objects.select_for_update(), pk=pk, shift_id=route.shift_id)
            if current.submitted_at is None:
                form.add_error(None, "This route is already open.")
            else:
                current.submitted_at = None
                current.save(update_fields=["submitted_at"])
                audit(request.user, "Route reopened", f"{route.name}: {form.cleaned_data['reason']}", route.shift)
        if not form.errors:
            messages.success(request, f"{route.name} is open for the assigned driver.")
            return redirect("route-detail", pk=pk)
    return render(request, "form.html", route_form_context(
        route, form, "Reopen route", "Reopen route", "Record the reason for reopening this route.",
    ))


@admin_required
@require_GET
def accounts(request):
    return render(request, "accounts.html", {"accounts": Account.objects.order_by("role", "first_name", "username")})


@admin_required
@require_http_methods(["GET", "POST"])
def account_edit(request, pk=None):
    account = get_object_or_404(Account, pk=pk) if pk is not None else Account(is_active=True)
    form = AccountForm(request.POST or None, instance=account)
    if request.method == "POST" and form.is_valid():
        if account.pk == request.user.pk and not form.cleaned_data["is_active"]:
            form.add_error("is_active", "Use another administrator account to deactivate this account.")
        else:
            try:
                with transaction.atomic():
                    if pk is not None and account.role == Account.Role.ADMIN:
                        admins = list(Account.objects.select_for_update().filter(role=Account.Role.ADMIN).order_by("pk"))
                        if not any(admin.pk == request.user.pk and admin.is_active for admin in admins):
                            raise PermissionDenied
                    elif pk is not None:
                        Account.objects.select_for_update().get(pk=pk)
                    saved = form.save(commit=False)
                    password = form.cleaned_data["password"]
                    fields = ["username", "first_name", "last_name", "is_active"]
                    if password:
                        saved.set_password(password)
                        fields.append("password")
                    saved.save(update_fields=fields if pk is not None else None)
                    audit(request.user, "Account created" if pk is None else "Account updated",
                          f"{saved.label} · {saved.get_role_display()} · {'Active' if saved.is_active else 'Inactive'}")
                if saved.pk == request.user.pk and password:
                    update_session_auth_hash(request, saved)
                messages.success(request, "Account saved.")
                return redirect("accounts")
            except IntegrityError:
                if not Account.objects.filter(username__iexact=form.cleaned_data["username"]).exclude(pk=pk).exists():
                    raise
                form.add_error("username", "This username is already in use.")
    return render(request, "form.html", {
        "form": form, "title": "Edit account" if pk else "Create account", "action": "Save account",
        "description": "Account credentials determine which workspace a person can access.",
        "back": reverse("accounts"),
    })


@admin_required
@require_GET
def vans(request):
    return render(request, "vans.html", {"vans": Van.objects.all()})


@admin_required
@require_http_methods(["GET", "POST"])
def van_edit(request, pk=None):
    van = get_object_or_404(Van, pk=pk) if pk is not None else Van(active=True)
    form = VanForm(request.POST or None, instance=van)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                van = form.save()
                audit(request.user, "Van created" if pk is None else "Van updated",
                      f"{van.code} · {van.registration} · {'Active' if van.active else 'Inactive'}")
            messages.success(request, "Van saved.")
            return redirect("vans")
        except IntegrityError:
            form.add_error(None, "That van number or registration is already in use.")
    return render(request, "form.html", {
        "form": form, "title": "Edit van" if pk else "Add van", "action": "Save van",
        "description": "Manage fleet registration and availability for future assignments.", "back": reverse("vans"),
    })


@admin_required
@require_GET
def audit_log(request):
    records = Audit.objects.filter(expires_at__gt=timezone.now()).select_related("actor", "shift")
    page = Paginator(records, 50).get_page(request.GET.get("page"))
    return render(request, "audit.html", {"records": page})


@admin_required
@require_GET
def photo_view(request, uid):
    photo = get_object_or_404(
        Photo, pk=uid, state=Photo.State.VERIFIED, shift__expires_at__gt=timezone.now(),
    )
    try:
        stream = evidence_store().open(photo)
    except StorageUnavailable:
        return render(request, "unavailable.html", status=503)
    if stream is None:
        Photo.objects.filter(pk=uid, state=Photo.State.VERIFIED).update(state=Photo.State.MISSING, issue="Evidence is unavailable in storage.")
        raise Http404("The evidence is unavailable.")
    return FileResponse(stream, content_type="image/jpeg", filename="evidence.jpg")
