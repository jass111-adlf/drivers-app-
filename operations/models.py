from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower


class UploadStatus(models.TextChoices):
    UNATTEMPTED = "unattempted", "Unattempted"
    ATTEMPTED = "attempted", "Attempted"
    SUBMITTED = "submitted", "Submitted"


class Account(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", "Administrator"
        DRIVER = "driver", "Driver"

    role = models.CharField(max_length=8, choices=Role, default=Role.DRIVER)

    class Meta:
        constraints = [models.UniqueConstraint(Lower("username"), name="account_username_ci")]

    @property
    def label(self):
        return self.get_full_name() or self.username


class Van(models.Model):
    code = models.CharField(max_length=24, unique=True)
    registration = models.CharField(max_length=32, unique=True)
    notes = models.CharField(max_length=180, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]


class Shift(models.Model):
    service_date = models.DateField(db_index=True)
    driver = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="shifts")
    van = models.ForeignKey(Van, on_delete=models.PROTECT, related_name="shifts")
    expires_at = models.DateTimeField(db_index=True)
    inspection_revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["service_date", "driver", "van"], name="unique_shift_driver_van_day"),
        ]


class Route(models.Model):
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="routes")
    name = models.CharField(max_length=80)
    instructions = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class Stop(models.Model):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="stops")
    position = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=120)

    class Meta:
        ordering = ["position"]
        constraints = [models.UniqueConstraint(fields=["route", "position"], name="unique_stop_position")]


class RouteInspectionArchive(models.Model):
    route = models.ForeignKey(Route, on_delete=models.CASCADE, related_name="inspection_archive")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE)
    captured_through = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["route", "shift"], name="unique_archived_route_shift")]


class Photo(models.Model):
    class Kind(models.TextChoices):
        START = "start", "Start inspection"
        DELIVERY = "delivery", "Delivery proof"
        END = "end", "End inspection"

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        FAILED = "failed", "Failed"
        VERIFIED = "verified", "Verified"
        MISSING = "missing", "Missing from storage"
        REPLACED = "replaced", "Replaced after storage loss"
        CANCELLED = "cancelled", "Cancelled on reassignment"

    id = models.UUIDField(primary_key=True)
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="photos")
    stop = models.ForeignKey(Stop, on_delete=models.CASCADE, null=True, blank=True, related_name="photos")
    removed_from = models.ForeignKey(Route, on_delete=models.CASCADE, null=True, blank=True, related_name="removed_stop_photos")
    removed_position = models.PositiveSmallIntegerField(null=True, blank=True)
    storage_shift_id = models.PositiveBigIntegerField(null=True, blank=True)
    van = models.ForeignKey(Van, on_delete=models.PROTECT)
    uploader = models.ForeignKey(Account, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=Kind)
    state = models.CharField(max_length=10, choices=State, default=State.PENDING)
    inspection_revision = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64)
    size = models.PositiveIntegerField()
    issue = models.CharField(max_length=180, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["shift", "kind", "state"], name="photo_shift_kind_state")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(kind="delivery", stop__isnull=False, inspection_revision=0,
                             removed_from__isnull=True, removed_position__isnull=True)
                    | models.Q(kind="delivery", stop__isnull=True, inspection_revision=0,
                               removed_from__isnull=False, removed_position__isnull=False, removed_position__gt=0)
                    | models.Q(kind__in=["start", "end"], stop__isnull=True, inspection_revision__gt=0,
                               removed_from__isnull=True, removed_position__isnull=True)
                ),
                name="photo_target_matches_kind",
            ),
        ]

    @property
    def object_key(self):
        return f"evidence/{self.storage_shift_id or self.shift_id}/{self.pk}.jpg"

    @property
    def upload_status(self):
        return UploadStatus.SUBMITTED if self.state == self.State.VERIFIED else UploadStatus.ATTEMPTED


class Audit(models.Model):
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, null=True, blank=True, related_name="audit")
    actor = models.ForeignKey(Account, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    detail = models.CharField(max_length=450)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class LoginWindow(models.Model):
    key = models.CharField(max_length=64)
    opens_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "opens_at"], name="unique_login_window")]
