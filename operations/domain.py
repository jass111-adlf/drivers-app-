from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from .models import Audit, Photo
from .storage import evidence_store

MINIMUM = {"start": 5, "delivery": 2, "end": 5}
MAXIMUM = {"start": 5, "delivery": 3, "end": 5}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
ACTIVE_ATTEMPTS = {Photo.State.PENDING, Photo.State.FAILED}


def expiration_for(day):
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(settings.TIME_ZONE))
    return end.astimezone(UTC) + timedelta(hours=48)


def audit(actor, action, detail, shift=None):
    return Audit.objects.create(
        actor=actor, action=action, detail=detail[:450], shift=shift,
        expires_at=shift.expires_at if shift else expiration_for(timezone.localdate()),
    )


def active_photo(photo, shift):
    return photo.kind == Photo.Kind.DELIVERY or photo.inspection_revision == shift.inspection_revision


def photo_counts(photos):
    verified = sum(photo.state == Photo.State.VERIFIED for photo in photos)
    pending = sum(photo.state == Photo.State.PENDING for photo in photos)
    failed = sum(photo.state == Photo.State.FAILED for photo in photos)
    missing = sum(photo.state == Photo.State.MISSING for photo in photos)
    return {"verified": verified, "pending": pending, "failed": failed, "missing": missing}


def split_photos(photos, shift):
    by_target = {}
    for photo in photos:
        if active_photo(photo, shift):
            by_target.setdefault((photo.kind, photo.stop_id), []).append(photo)
    return by_target


def route_summary(route, by_target):
    stops = [{
        "id": stop.id, "position": stop.position, "label": stop.label,
        **photo_counts(by_target.get(("delivery", stop.id), [])),
    } for stop in route.stops.all()]
    start = photo_counts(by_target.get(("start", None), []))
    end = photo_counts(by_target.get(("end", None), []))
    counts = Counter()
    for item in [start, end, *stops]:
        counts.update({key: item[key] for key in ("verified", "pending", "failed", "missing")})
    complete = sum(stop["verified"] >= MINIMUM["delivery"] for stop in stops)
    ready = (
        bool(stops) and complete == len(stops)
        and start["verified"] >= MINIMUM["start"] and end["verified"] >= MINIMUM["end"]
        and not (counts["pending"] or counts["failed"] or counts["missing"])
    )
    status = "submitted" if route.submitted_at else "ready" if ready else "in-progress" if sum(counts.values()) else "scheduled"
    return {
        "id": route.pk, "name": route.name, "instructions": route.instructions,
        "status": status, "submitted": bool(route.submitted_at), "ready": ready,
        "stops": stops, "complete": complete, "total": len(stops),
        "start": start, "end": end, **counts,
    }


def verified_objects_exist(photos):
    if not photos:
        return False
    store = evidence_store()
    if settings.EVIDENCE_BUCKET:
        with ThreadPoolExecutor(max_workers=8) as pool:
            checks = list(pool.map(store.verified, photos))
    else:
        checks = [store.verified(photo) for photo in photos]
    missing_ids = [photo.pk for photo, exists in zip(photos, checks) if not exists]
    if missing_ids:
        Photo.objects.filter(pk__in=missing_ids, state=Photo.State.VERIFIED).update(
            state=Photo.State.MISSING, issue="Previously verified evidence is unavailable in storage."
        )
    return not missing_ids
