from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from .domain import ACTIVE_ATTEMPTS, audit, route_summary, split_photos
from .models import Account, Photo, Route, RouteInspectionArchive, Shift, Stop, Van


class RouteUpdateError(ValueError):
    pass


def resize_stops(route, count, positions):
    removed = route.stops.filter(position__gt=count)
    if any(position > count for position in positions):
        evidence = Photo.objects.filter(stop__in=removed)
        evidence.filter(state__in=ACTIVE_ATTEMPTS).update(
            state=Photo.State.CANCELLED, issue="The drop was removed from the route.",
        )
        previous_position = Stop.objects.filter(pk=OuterRef("stop_id")).values("position")[:1]
        evidence.update(removed_from=route, removed_position=Subquery(previous_position), stop=None)
        removed.delete()
    Stop.objects.bulk_create([
        Stop(route=route, position=position, label=f"{position:02d}")
        for position in range(1, count + 1) if position not in positions
    ])


def change_shift(route, shift, target, driver, van, now):
    driver_changed = driver.pk != shift.driver_id
    van_changed = van.pk != shift.van_id
    if not driver_changed and not van_changed:
        return shift

    if target is None and not shift.routes.exclude(pk=route.pk).exists():
        if driver_changed:
            shift.photos.filter(state__in=ACTIVE_ATTEMPTS).update(
                state=Photo.State.CANCELLED, issue="The driver assignment changed.",
            )
        elif van_changed:
            shift.photos.filter(kind__in=[Photo.Kind.START, Photo.Kind.END], state__in=ACTIVE_ATTEMPTS).update(
                state=Photo.State.CANCELLED, issue="The assigned van changed.",
            )
        if van_changed:
            shift.inspection_revision += 1
        shift.driver, shift.van = driver, van
        shift.save(update_fields=["driver", "van", "inspection_revision"])
        return shift

    if target is None:
        target = Shift.objects.create(
            service_date=shift.service_date, expires_at=shift.expires_at, driver=driver, van=van,
        )
    RouteInspectionArchive.objects.update_or_create(
        route=route, shift=shift, defaults={"captured_through": now},
    )
    evidence = shift.photos.filter(Q(stop__route=route) | Q(removed_from=route))
    if driver_changed:
        evidence.filter(state__in=ACTIVE_ATTEMPTS).update(
            state=Photo.State.CANCELLED, issue="The driver assignment changed.",
        )
    # Evidence stays at its original object key when the route moves.
    evidence.filter(storage_shift_id__isnull=True).update(storage_shift_id=F("shift_id"))
    evidence.update(shift=target)
    route.shift = target
    route.save(update_fields=["shift"])
    return target


@transaction.atomic
def update_route(route, *, driver, van, drop_count, actor):
    original = route.shift
    # Assignment creation takes these resource locks in the same order.
    driver = Account.objects.select_for_update().get(pk=driver.pk)
    van = Van.objects.select_for_update().get(pk=van.pk)
    target_id = Shift.objects.filter(
        service_date=original.service_date, driver=driver, van=van,
    ).values_list("pk", flat=True).first()
    shift_ids = {original.pk, target_id} - {None}
    locked = {shift.pk: shift for shift in Shift.objects.select_for_update().filter(pk__in=shift_ids).order_by("pk")}
    now = timezone.now()
    shift = locked.get(original.pk)
    if not shift or shift.expires_at <= now:
        raise RouteUpdateError("This assignment’s retention window has ended.")
    route = shift.routes.filter(pk=route.pk).first()
    if not route:
        raise RouteUpdateError("The assignment changed. Reopen the route to apply your update.")
    target = locked.get(target_id)
    if target_id and (
        target is None or target.driver_id != driver.pk or target.van_id != van.pk or target.expires_at <= now
    ):
        raise RouteUpdateError("The driver and van assignment changed. Reopen the route to try again.")
    if (driver.pk != shift.driver_id and not driver.is_active) or (van.pk != shift.van_id and not van.active):
        raise RouteUpdateError("Select an active driver and van.")

    positions = set(route.stops.values_list("position", flat=True))
    previous_driver, previous_van = shift.driver.label, shift.van.code
    if positions == set(range(1, drop_count + 1)) and driver.pk == shift.driver_id and van.pk == shift.van_id:
        return False

    destination = change_shift(route, shift, target, driver, van, now)
    resize_stops(route, drop_count, positions)
    reopened = route.submitted_at and not route_summary(
        route, split_photos(destination.photos.all(), destination),
    )["ready"]
    if reopened:
        route.submitted_at = None
        route.save(update_fields=["submitted_at"])

    detail = (
        f"{route.name} · {len(positions)} → {drop_count} drops · "
        f"{previous_driver[:45]} / {previous_van} → {driver.label[:45]} / {van.code}"
    )
    if reopened:
        detail += " · Reopened for required proof"
    audit(actor, "Route updated", detail, destination)
    return True
