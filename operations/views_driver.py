import hashlib
import hmac
import json
import re
from io import BytesIO
from uuid import UUID

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from PIL import Image, UnidentifiedImageError

from .domain import MAX_IMAGE_BYTES, MAXIMUM, MINIMUM, audit, photo_counts, route_summary, split_photos, verified_objects_exist
from .http import role_required
from .models import Account, Photo, Route, Shift, Stop
from .storage import StorageUnavailable, evidence_store

driver_required = role_required(Account.Role.DRIVER)
driver_api = role_required(Account.Role.DRIVER, api=True)


class UploadError(Exception):
    def __init__(self, message, code, status):
        self.message = message
        self.code = code
        self.status = status

    def response(self):
        return JsonResponse({"error": self.message, "code": self.code}, status=self.status)


def fail(message, code, status=409):
    raise UploadError(message, code, status)


@driver_required
@require_GET
def driver(request):
    return render(request, "driver.html")


@require_GET
def driver_shell(request):
    return render(request, "driver.html")


@require_GET
def worker(request):
    response = FileResponse(
        (settings.BASE_DIR / "static/fleet/sw.js").open("rb"), content_type="text/javascript; charset=utf-8",
    )
    response.headers["Cache-Control"] = "no-cache"
    return response


def shift_payload(shift):
    routes = list(shift.routes.all())
    photos = list(shift.photos.all())
    targets = split_photos(photos, shift)
    return {
        "id": shift.pk, "date": shift.service_date.isoformat(), "expires_at": shift.expires_at.isoformat(),
        "inspection_revision": shift.inspection_revision,
        "van": shift.van.code, "registration": shift.van.registration,
        "start": photo_counts(targets.get(("start", None), [])),
        "end": photo_counts(targets.get(("end", None), [])),
        "routes": [route_summary(route, targets) for route in routes],
    }


@driver_api
@require_GET
def day(request):
    today = timezone.localdate()
    shifts = list(
        Shift.objects.filter(driver=request.user, expires_at__gt=timezone.now(), service_date__lte=today, routes__isnull=False)
        .filter(Q(service_date=today) | Q(routes__submitted_at__isnull=True))
        .distinct().select_related("van")
        .prefetch_related("routes__stops", "photos").order_by("-service_date")
    )
    assignments = [shift_payload(shift) for shift in shifts]
    current_routes = [route for shift in assignments if shift["date"] == today.isoformat() for route in shift["routes"]]
    status = "no-assignment"
    if current_routes:
        status = "incomplete"
        if all(route["submitted"] and route["ready"] for route in current_routes):
            today_shifts = [shift for shift in shifts if shift.service_date == today]
            current_photos = [
                photo for shift in today_shifts
                for photos in split_photos(shift.photos.all(), shift).values()
                for photo in photos if photo.state == Photo.State.VERIFIED
            ]
            try:
                status = "complete" if verified_objects_exist(current_photos) else "storage-missing"
            except StorageUnavailable:
                status = "verification-unavailable"
            if status == "storage-missing":
                for shift in today_shifts:
                    shift.refresh_from_db()
                assignments = [shift_payload(shift) for shift in shifts]
        elif any(route["submitted"] and route["missing"] for route in current_routes):
            status = "storage-missing"
        elif all(route["ready"] for route in current_routes):
            status = "ready"
    return JsonResponse({
        "user": {"id": request.user.id, "name": request.user.label},
        "date": today.isoformat(), "time_zone": settings.TIME_ZONE, "status": status,
        "assignments": assignments, "required": MINIMUM, "maximum": MAXIMUM,
        "max_bytes": MAX_IMAGE_BYTES, "csrf": get_token(request),
        "session_expires_at": request.session.get_expiry_date().isoformat(),
    })


def locked_shift(request, shift_id):
    shift = Shift.objects.select_for_update().filter(pk=shift_id, driver=request.user).first()
    if not shift:
        fail("This assignment is no longer available to your account.", "assignment", 404)
    if shift.expires_at <= timezone.now():
        fail("This assignment’s retention window has ended.", "expired", 410)
    if shift.service_date > timezone.localdate():
        fail("Photo capture opens on the assignment day.", "future")
    return shift


def open_target(shift, kind, stop):
    if kind == Photo.Kind.DELIVERY:
        if stop.route.submitted_at:
            fail("This route has been submitted. An administrator can reopen it.", "submitted")
    elif not shift.routes.filter(submitted_at__isnull=True).exists():
        fail("This assignment has been submitted. An administrator can reopen a route.", "submitted")


def target_photos(shift, kind, stop):
    revision = shift.inspection_revision if kind != Photo.Kind.DELIVERY else 0
    return shift.photos.filter(kind=kind, stop=stop, inspection_revision=revision)


def parse_registration(request):
    try:
        if len(request.body) > 2048:
            raise ValueError
        body = json.loads(request.body)
        uid = UUID(body["id"])
        shift_id, stop_id = body["shift"], body.get("stop")
        kind, sha, size = body["kind"], body["sha256"], body["size"]
        revision = body.get("revision", 0)
        if not (type(shift_id) is int and 0 < shift_id < 2**63 and type(size) is int and 0 < size <= MAX_IMAGE_BYTES):
            raise ValueError
        if kind not in MAXIMUM or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError
        if kind == Photo.Kind.DELIVERY:
            if type(stop_id) is not int or not 0 < stop_id < 2**63 or revision != 0:
                raise ValueError
        elif stop_id is not None or type(revision) is not int or not 1 <= revision < 2**31:
            raise ValueError
        return uid, shift_id, kind, stop_id, revision, sha, size
    except (KeyError, TypeError, ValueError, AttributeError, RequestDataTooBig):
        fail("The photo upload metadata was invalid.", "invalid", 400)


def receipt(photo):
    return JsonResponse({
        "id": str(photo.pk), "sha256": photo.sha256, "state": "verified", "verified_at": photo.verified_at.isoformat(),
    })


def receipt_if_stored(photo):
    if photo.state != Photo.State.VERIFIED:
        return None
    if evidence_store().verified(photo):
        return receipt(photo)
    photo.state = Photo.State.MISSING
    photo.issue = "Previously verified evidence is unavailable in storage."
    photo.save(update_fields=["state", "issue"])
    return JsonResponse({"error": "Evidence needs to be uploaded again. Retry this photo.", "code": "restore"}, status=409)


@driver_api
@require_POST
def register(request):
    try:
        uid, shift_id, kind, stop_id, revision, sha, size = parse_registration(request)
        with transaction.atomic():
            if stop_id is not None:
                # A retained drop keeps its identity when an administrator moves its route.
                current_shift = Stop.objects.filter(pk=stop_id, route__shift__driver=request.user).values_list("route__shift_id", flat=True).first()
                if current_shift is None:
                    fail("This drop was removed or reassigned to another driver.", "assignment", 404)
                shift_id = current_shift
            shift = locked_shift(request, shift_id)
            stop = None
            if stop_id is not None:
                stop = Stop.objects.select_related("route").filter(pk=stop_id, route__shift=shift).first()
                if not stop:
                    fail("This drop does not belong to your assignment.", "assignment", 404)
            if kind != Photo.Kind.DELIVERY and revision != shift.inspection_revision:
                fail("The assigned van changed. This inspection belongs to the previous van.", "vehicle_changed")
            existing = Photo.objects.filter(pk=uid).first()
            if existing:
                if (
                    existing.uploader_id != request.user.pk or existing.shift_id != shift.pk or existing.kind != kind
                    or existing.stop_id != stop_id or existing.inspection_revision != revision
                    or existing.sha256 != sha or existing.size != size
                ):
                    fail("The photo identifier could not be accepted.", "identity")
                if existing.state in {Photo.State.CANCELLED, Photo.State.REPLACED}:
                    fail("This upload was closed. Contact your administrator.", "assignment")
                response = receipt_if_stored(existing)
                if response:
                    return response
                open_target(shift, kind, stop)
                return JsonResponse({"id": str(uid), "state": existing.state})
            open_target(shift, kind, stop)
            target = target_photos(shift, kind, stop)
            if target.filter(state=Photo.State.VERIFIED).count() >= MAXIMUM[kind]:
                fail("This section has the maximum number of verified photos.", "limit")
            if target.filter(state__in=[Photo.State.VERIFIED, Photo.State.PENDING, Photo.State.FAILED]).count() >= MAXIMUM[kind]:
                fail("There are already photos awaiting upload for this section. Retry those uploads first.", "limit")
            Photo.objects.create(
                pk=uid, shift=shift, stop=stop, van=shift.van, uploader=request.user, kind=kind,
                inspection_revision=revision, sha256=sha, size=size,
            )
            return JsonResponse({"id": str(uid), "state": "pending"}, status=201)
    except UploadError as exc:
        return exc.response()
    except IntegrityError:
        return JsonResponse({"error": "The photo identifier could not be accepted.", "code": "identity"}, status=409)
    except StorageUnavailable:
        return JsonResponse({"error": "Photo storage is temporarily unavailable.", "code": "storage"}, status=503)


def validate_image(request, photo):
    try:
        content = request.body
        if request.content_type != "image/jpeg" or not 0 < len(content) <= MAX_IMAGE_BYTES:
            raise ValueError("Use a JPEG of at most 5 MB.")
        sha = hashlib.sha256(content).hexdigest()
        if len(content) != photo.size or not hmac.compare_digest(sha, photo.sha256):
            raise ValueError("The photo did not match its SHA-256 checksum.")
        with Image.open(BytesIO(content)) as image:
            if image.format != "JPEG" or image.width * image.height > 24_000_000:
                raise ValueError("This is not a supported JPEG.")
            image.load()
        return content, None
    except (RequestDataTooBig, Image.DecompressionBombError, UnidentifiedImageError, OSError):
        return None, "The JPEG could not be read or exceeded the size limit."
    except ValueError as exc:
        return None, str(exc)


@driver_api
@require_http_methods(["PUT"])
def upload(request, uid):
    row = Photo.objects.filter(pk=uid, uploader=request.user, shift__driver=request.user).first()
    if not row:
        return JsonResponse({"error": "Register this photo again to continue.", "code": "register"}, status=404)
    content, validation_error = validate_image(request, row)
    try:
        with transaction.atomic():
            shift = locked_shift(request, row.shift_id)
            photo = shift.photos.select_related("stop__route").filter(pk=uid, uploader=request.user).first()
            if not photo or photo.state in {Photo.State.CANCELLED, Photo.State.REPLACED}:
                fail("This upload was closed. Contact your administrator.", "assignment")
            if photo.kind == Photo.Kind.DELIVERY and photo.stop_id is None:
                fail("This drop was removed from the route.", "assignment")
            if photo.kind != Photo.Kind.DELIVERY and photo.inspection_revision != shift.inspection_revision:
                fail("The van assignment changed. Capture a new inspection for the current van.", "vehicle_changed")
            already_saved = receipt_if_stored(photo)
            if already_saved and photo.state == Photo.State.VERIFIED:
                return already_saved
            open_target(shift, photo.kind, photo.stop)
            target = target_photos(shift, photo.kind, photo.stop)
            if target.filter(state=Photo.State.VERIFIED).count() >= MAXIMUM[photo.kind]:
                fail("This section has the maximum number of verified photos.", "limit")
            if validation_error:
                photo.state, photo.issue = Photo.State.FAILED, validation_error
                photo.save(update_fields=["state", "issue"])
                return JsonResponse({"error": validation_error, "code": "integrity"}, status=422)
            store = evidence_store()
            try:
                store.put(photo, content)
                if not store.verified(photo):
                    raise StorageUnavailable
            except StorageUnavailable:
                photo.state, photo.issue = Photo.State.FAILED, "Storage has not confirmed the photo. Retry the upload."
                photo.save(update_fields=["state", "issue"])
                return JsonResponse({"error": photo.issue, "code": "storage"}, status=503)
            if photo.state != Photo.State.MISSING:
                replaced = target.filter(state=Photo.State.MISSING).order_by("created_at").first()
                if replaced:
                    replaced.state = Photo.State.REPLACED
                    replaced.save(update_fields=["state"])
            photo.state, photo.verified_at, photo.issue = Photo.State.VERIFIED, timezone.now(), ""
            photo.save(update_fields=["state", "verified_at", "issue"])
            return receipt(photo)
    except UploadError as exc:
        return exc.response()
    except StorageUnavailable:
        return JsonResponse({"error": "Photo storage is temporarily unavailable.", "code": "storage"}, status=503)


@driver_api
@require_POST
def submit(request, pk):
    route = Route.objects.filter(pk=pk, shift__driver=request.user).first()
    if not route:
        return JsonResponse({"error": "This route is unavailable to your account.", "code": "assignment"}, status=404)
    try:
        with transaction.atomic():
            shift = locked_shift(request, route.shift_id)
            route = shift.routes.prefetch_related("stops").filter(pk=pk).first()
            if route is None:
                fail("The route assignment changed. Refresh your assigned routes.", "assignment", 404)
            targets = split_photos(shift.photos.all(), shift)
            summary = route_summary(route, targets)
            if not summary["ready"]:
                fail("Complete both inspections and verify all uploads for this route before submitting.", "incomplete")
            stop_ids = {item["id"] for item in summary["stops"]}
            photos = [
                photo for (kind, stop), entries in targets.items()
                if kind != Photo.Kind.DELIVERY or stop in stop_ids
                for photo in entries if photo.state == Photo.State.VERIFIED
            ]
            if not verified_objects_exist(photos):
                return JsonResponse({"error": "Some evidence is unavailable in storage. Refresh the assignment to review it.",
                                     "code": "storage_missing"}, status=409)
            if not route.submitted_at:
                route.submitted_at = timezone.now()
                route.save(update_fields=["submitted_at"])
                audit(request.user, "Route submitted", route.name, shift)
            return JsonResponse({"id": route.pk, "status": "submitted"})
    except UploadError as exc:
        return exc.response()
    except StorageUnavailable:
        return JsonResponse({"error": "The server could not verify storage. Try again shortly.", "code": "storage"}, status=503)
