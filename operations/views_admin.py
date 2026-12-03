from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from .domain import ACTIVE_ATTEMPTS, MINIMUM, active_photo, audit, expiration_for, route_summary, split_photos
from .forms import AccountForm, AssignmentForm, ReassignForm, ReasonForm, RouteDetailsForm, VanForm
from .http import role_required
from .models import Account, Audit, Photo, Route, Shift, Stop, Van
from .storage import StorageUnavailable, evidence_store

admin_required = role_required(Account.Role.ADMIN)


def live_routes():
    return Route.objects.filter(shift__expires_at__gt=timezone.now()).select_related("shift__driver", "shift__van")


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
    upload_choices = {"missing": "Missing required photos", "pending": "Pending upload", "failed": "Failed upload", "verified": "Requirements verified"}
    filters = {key: request.GET.get(key, "").strip() for key in ("driver", "van", "route", "stop", "status", "upload")}
    visible = []
    for row in rows:
        route = row["route"]
        missing_required = (
            row["complete"] < row["total"] or row["start"]["verified"] < MINIMUM["start"]
            or row["end"]["verified"] < MINIMUM["end"]
        )
        matches_upload = {
            "missing": missing_required or row["missing"],
            "pending": row["pending"], "failed": row["failed"],
            "verified": row["ready"] and not row["missing"],
        }
        if filters["driver"] and filters["driver"] != str(route.shift.driver_id):
            continue
        if filters["van"] and filters["van"] != str(route.shift.van_id):
            continue
        if filters["route"] and filters["route"].casefold() not in route.name.casefold():
            continue
        stop_query = filters["stop"].casefold()
        if stop_query and not any(stop_query == str(stop["position"]) or stop_query in stop["label"].casefold() for stop in row["stops"]):
            continue
        if filters["status"] and filters["status"] != row["status"]:
            continue
        if filters["upload"] and not matches_upload.get(filters["upload"]):
            continue
        row["status_label"] = status_choices[row["status"]]
        visible.append(row)

    photos = [photo for targets in photos_by_shift.values() for entries in targets.values() for photo in entries]
    start_ready = sum(sum(photo.state == Photo.State.VERIFIED for photo in targets.get(("start", None), [])) >= MINIMUM["start"] for targets in photos_by_shift.values())
    end_ready = sum(sum(photo.state == Photo.State.VERIFIED for photo in targets.get(("end", None), [])) >= MINIMUM["end"] for targets in photos_by_shift.values())
    context = {
        "day": selected_day, "today": now, "tomorrow": now + timedelta(days=1),
        "previous_day": selected_day - timedelta(days=1) if selected_day > date.min else selected_day,
        "next_day": selected_day + timedelta(days=1) if selected_day < date.max else selected_day,
        "filters": filters, "status_choices": status_choices, "upload_choices": upload_choices,
        "drivers": Account.objects.filter(role=Account.Role.DRIVER).order_by("first_name", "username"),
        "vans": Van.objects.all(), "rows": visible,
        "route_count": len(rows), "shift_count": len(photos_by_shift),
        "submitted": sum(row["submitted"] for row in rows),
        "stops_complete": sum(row["complete"] for row in rows),
        "stops_total": sum(row["total"] for row in rows),
        "verified_photos": sum(photo.state == Photo.State.VERIFIED for photo in photos),
        "pending_photos": sum(photo.state == Photo.State.PENDING for photo in photos),
        "failed_photos": sum(photo.state in {Photo.State.FAILED, Photo.State.MISSING} for photo in photos),
        "start_ready": start_ready, "end_ready": end_ready,
    }
    return render(request, "dashboard.html", context)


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
                # Both assignment creation and reassignment use the same resource lock order.
                driver = Account.objects.select_for_update().get(pk=driver.pk, is_active=True)
                van = Van.objects.select_for_update().get(pk=van.pk, active=True)
                shift, _ = Shift.objects.select_for_update().get_or_create(
                    service_date=day, driver=driver, van=van, defaults={"expires_at": expiration_for(day)},
                )
                route = Route.objects.create(shift=shift, name=values["name"], instructions=values["instructions"])
                labels = values["labels"]
                Stop.objects.bulk_create([
                    Stop(route=route, position=position, label=labels[position - 1] if position <= len(labels) else f"Drop {position:02d}")
                    for position in range(1, values["drop_count"] + 1)
                ])
                audit(request.user, "Route assigned", f"{route.name} · {driver.label} · {van.code} · {values['drop_count']} drops", shift)
            messages.success(request, f"{route.name} assigned to {driver.label}.")
            return redirect("route-detail", pk=route.pk)
        except (Account.DoesNotExist, Van.DoesNotExist):
            form.add_error(None, "The driver or van is no longer active. Select an active assignment.")
        except IntegrityError:
            form.add_error(None, "That driver or van already has a different assignment for the selected date. Open the existing assignment to make changes.")
    return render(request, "form.html", {
        "form": form, "title": "New assignment", "description": "Choose the driver, van and delivery drops for this route.",
        "action": "Create assignment", "back": reverse("dashboard"),
    })


@admin_required
@require_GET
def route_detail(request, pk):
    route = get_object_or_404(live_routes().prefetch_related("stops"), pk=pk)
    shift = route.shift
    photos = list(shift.photos.select_related("van", "uploader").order_by("created_at"))
    targets = split_photos(photos, shift)
    summary = route_summary(route, targets)
    sections = [{
        "title": "Start inspection", "required": MINIMUM["start"],
        "items": targets.get(("start", None), []), "counts": summary["start"], "expanded": True,
    }]
    for stop in summary["stops"]:
        sections.append({
            "title": f'{stop["position"]:02d} · {stop["label"]}', "required": MINIMUM["delivery"],
            "items": targets.get(("delivery", stop["id"]), []), "counts": stop,
        })
    sections.append({
        "title": "End inspection", "required": MINIMUM["end"],
        "items": targets.get(("end", None), []), "counts": summary["end"],
    })
    superseded = [photo for photo in photos if not active_photo(photo, shift)]
    return render(request, "route_detail.html", {
        "route": route, "shift": shift, "summary": summary, "sections": sections,
        "superseded": superseded, "events": shift.audit.select_related("actor").all(),
    })


def route_form_context(route, form, title, action, description):
    return {
        "route": route, "form": form, "title": title, "action": action, "description": description,
        "back": reverse("route-detail", kwargs={"pk": route.id}),
    }


@admin_required
@require_http_methods(["GET", "POST"])
def edit_route(request, pk):
    route = get_object_or_404(live_routes(), pk=pk)
    form = RouteDetailsForm(request.POST or None, instance=route)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            get_object_or_404(Shift.objects.select_for_update(), pk=route.shift_id, expires_at__gt=timezone.now())
            Route.objects.filter(pk=route.pk).update(
                name=form.cleaned_data["name"], instructions=form.cleaned_data["instructions"],
            )
            audit(request.user, "Route details updated", form.cleaned_data["name"], route.shift)
        messages.success(request, "Route details updated.")
        return redirect("route-detail", pk=pk)
    return render(request, "form.html", route_form_context(
        route, form, "Edit route details", "Save route", "Update the route title and instructions shown to the driver.",
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def reassign(request, pk):
    route = get_object_or_404(live_routes(), pk=pk)
    original = route.shift
    form = ReassignForm(request.POST or None, shift=original, initial={"driver": original.driver, "van": original.van})
    if request.method == "POST" and form.is_valid():
        values = form.cleaned_data
        try:
            with transaction.atomic():
                driver = Account.objects.select_for_update().get(pk=values["driver"].pk)
                van = Van.objects.select_for_update().get(pk=values["van"].pk)
                shift = get_object_or_404(Shift.objects.select_for_update(), pk=original.id, expires_at__gt=timezone.now())
                if (driver.pk == shift.driver_id and van.pk == shift.van_id):
                    form.add_error(None, "Choose a different driver or van.")
                elif (driver.pk != shift.driver_id and not driver.is_active) or (van.pk != shift.van_id and not van.active):
                    form.add_error(None, "Select an active driver and van.")
                else:
                    previous_driver, previous_van = shift.driver.label, shift.van.code
                    if driver.pk != shift.driver_id:
                        shift.photos.filter(state__in=ACTIVE_ATTEMPTS).update(
                            state=Photo.State.CANCELLED, issue="The driver assignment changed.",
                        )
                    if van.pk != shift.van_id:
                        shift.photos.filter(inspection_revision=shift.inspection_revision, state__in=ACTIVE_ATTEMPTS).update(
                            state=Photo.State.CANCELLED, issue="The assigned van changed.",
                        )
                        shift.inspection_revision += 1
                        reopened = shift.routes.filter(submitted_at__isnull=False).update(submitted_at=None)
                        if reopened:
                            audit(request.user, "Routes reopened after van change", f"{reopened} submitted routes. {values['reason']}", shift)
                    shift.driver, shift.van = driver, van
                    shift.save(update_fields=["driver", "van", "inspection_revision"])
                    audit(request.user, "Assignment changed",
                          f"{previous_driver} / {previous_van} → {driver.label} / {van.code}. {values['reason']}", shift)
            if not form.errors:
                messages.success(request, "Assignment updated.")
                return redirect("route-detail", pk=pk)
        except IntegrityError:
            form.add_error(None, "The selected driver or van is assigned to a different shift on this date.")
    return render(request, "form.html", route_form_context(
        route, form, "Reassign driver or van", "Save assignment",
        "Changes apply to all routes in this assignment. A different van requires fresh inspections and reopens submitted routes.",
    ))


@admin_required
@require_http_methods(["GET", "POST"])
def reopen(request, pk):
    route = get_object_or_404(live_routes(), pk=pk)
    form = ReasonForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            get_object_or_404(Shift.objects.select_for_update(), pk=route.shift_id, expires_at__gt=timezone.now())
            current = get_object_or_404(Route.objects.select_for_update(), pk=pk)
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
