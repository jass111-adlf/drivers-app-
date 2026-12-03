import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .domain import audit, expiration_for
from .models import Account, Audit, Photo, Route, Shift, Stop, Van
from .storage import LocalEvidence, StorageUnavailable


class FleetWorkflowTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Account.objects.create_user("test-dispatcher", role=Account.Role.ADMIN)
        cls.driver = Account.objects.create_user("test-driver")
        cls.other_driver = Account.objects.create_user("test-other-driver")
        cls.van = Van.objects.create(code="V-101", registration="TEST-101")
        cls.other_van = Van.objects.create(code="V-102", registration="TEST-102")
        day = timezone.localdate()
        cls.shift = Shift.objects.create(driver=cls.driver, van=cls.van, service_date=day, expires_at=expiration_for(day))
        cls.route = Route.objects.create(shift=cls.shift, name="Main route")
        cls.stop = Stop.objects.create(route=cls.route, position=1, label="Central Market")
        content = BytesIO()
        Image.new("RGB", (32, 32), "#3256a5").save(content, format="JPEG")
        cls.content = content.getvalue()
        cls.sha = hashlib.sha256(cls.content).hexdigest()

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(EVIDENCE_BUCKET=None, EVIDENCE_ROOT=Path(directory.name))
        settings.enable()
        self.addCleanup(settings.disable)
        self.client.force_login(self.driver)

    def metadata(self, kind="delivery", stop=None):
        if stop is None and kind == "delivery":
            stop = self.stop
        return {
            "id": str(uuid4()), "kind": kind, "shift": self.shift.id, "stop": stop.pk if stop else None,
            "revision": 0 if kind == "delivery" else self.shift.inspection_revision,
            "sha256": self.sha, "size": len(self.content),
        }

    def register(self, metadata):
        return self.client.post("/api/driver/uploads/", json.dumps(metadata), content_type="application/json")

    def upload(self, metadata, content=None):
        return self.client.put(
            f"/api/driver/uploads/{metadata['id']}/", self.content if content is None else content, content_type="image/jpeg",
        )

    def store(self, kind="delivery", stop=None):
        metadata = self.metadata(kind, stop)
        self.assertEqual(self.register(metadata).status_code, 201)
        response = self.upload(metadata)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sha256"], self.sha)
        return metadata

    def test_evidence_requires_admin_and_driver_cannot_access_other_assignment(self):
        evidence = self.store()
        self.assertEqual(self.client.get(f"/operations/evidence/{evidence['id']}/").status_code, 403)
        self.assertEqual(self.client.get("/operations/").status_code, 403)
        self.client.force_login(self.other_driver)
        self.assertEqual(self.client.get("/api/driver/day/").json()["assignments"], [])
        self.assertEqual(self.register(self.metadata()).status_code, 404)
        self.assertEqual(self.upload(evidence).status_code, 404)
        self.client.force_login(self.admin)
        response = self.client.get(f"/operations/evidence/{evidence['id']}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(b"".join(response.streaming_content), self.content)
        self.assertEqual(self.client.get("/api/driver/day/").status_code, 403)

    def test_csrf_is_required_for_driver_upload_and_admin_mutations(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.driver)
        self.assertEqual(protected.post("/api/driver/uploads/", self.metadata(), content_type="application/json").status_code, 403)
        protected.force_login(self.admin)
        self.assertEqual(protected.post(f"/operations/routes/{self.route.id}/reopen/", {"reason": "Test"}).status_code, 403)

    def test_checksum_failure_stays_retryable_and_verified_retry_is_idempotent(self):
        metadata = self.metadata()
        self.assertEqual(self.register(metadata).status_code, 201)
        self.assertEqual(self.upload(metadata, b"incorrect JPEG bytes").status_code, 422)
        self.assertEqual(Photo.objects.get(pk=metadata["id"]).state, Photo.State.FAILED)
        self.assertEqual(self.upload(metadata).json()["state"], "verified")
        self.assertEqual(self.register(metadata).json()["state"], "verified")
        self.assertEqual(self.upload(metadata).json()["id"], metadata["id"])
        self.assertEqual(Photo.objects.count(), 1)

    def test_submitting_one_route_cannot_mark_the_day_complete(self):
        second = Route.objects.create(shift=self.shift, name="Second route")
        second_stop = Stop.objects.create(route=second, position=1, label="Second Market")
        submit_path = f"/api/driver/routes/{self.route.pk}/submit/"
        self.assertEqual(self.client.post(submit_path).status_code, 409)
        for kind in ("start", "end"):
            for _ in range(5):
                self.store(kind)
        for _ in range(2):
            self.store()
        self.assertEqual(self.client.post(submit_path).status_code, 200)
        self.assertNotEqual(self.client.get("/api/driver/day/").json()["status"], "complete")
        for _ in range(2):
            self.store(stop=second_stop)
        self.assertEqual(self.client.post(f"/api/driver/routes/{second.pk}/submit/").status_code, 200)
        self.assertEqual(self.client.get("/api/driver/day/").json()["status"], "complete")

        photo = Photo.objects.filter(kind=Photo.Kind.END).first()
        LocalEvidence().delete(photo)
        self.assertEqual(self.client.get("/api/driver/day/").json()["status"], "storage-missing")
        photo.refresh_from_db()
        self.assertEqual(photo.state, Photo.State.MISSING)

    def test_reopening_and_reassigning_a_van_requires_new_inspections(self):
        data = self.store("start")
        self.store()
        Route.objects.filter(pk=self.route.pk).update(submitted_at=timezone.now())
        self.client.force_login(self.admin)
        reopen = f"/operations/routes/{self.route.pk}/reopen/"
        self.assertEqual(self.client.post(reopen, {"reason": ""}).status_code, 200)
        self.assertFalse(Audit.objects.filter(action="Route reopened").exists())
        self.assertEqual(self.client.post(reopen, {"reason": "Correct an inspection."}).status_code, 302)
        self.assertTrue(Audit.objects.filter(action="Route reopened").exists())
        self.assertEqual(self.client.post(f"/operations/routes/{self.route.pk}/reassign/", {
            "driver": self.driver.pk, "van": self.other_van.pk, "reason": "Vehicle maintenance.",
        }).status_code, 302)
        self.client.force_login(self.driver)
        overview = self.client.get("/api/driver/day/").json()["assignments"][0]
        self.assertEqual(overview["start"]["verified"], 0)
        self.assertEqual(overview["routes"][0]["stops"][0]["verified"], 1)
        self.assertEqual(self.register(data).json()["code"], "vehicle_changed")

    def test_retention_hides_expired_rows_and_retries_storage_before_deleting_metadata(self):
        expired = self.store()
        photo = Photo.objects.get(pk=expired["id"])
        deadline = timezone.now() - timedelta(seconds=1)
        self.shift.expires_at = deadline
        self.shift.save(update_fields=["expires_at"])
        audit(self.admin, "Route reopened", "Retention regression check", self.shift)
        self.assertEqual(self.client.get("/api/driver/day/").json()["assignments"], [])
        self.assertEqual(self.register(expired).status_code, 410)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(f"/operations/evidence/{photo.pk}/").status_code, 404)
        with patch.object(LocalEvidence, "delete", side_effect=StorageUnavailable):
            with self.assertRaises(CommandError):
                call_command("expire_operations", "--apply")
        self.assertTrue(Shift.objects.filter(pk=self.shift.pk).exists())
        self.assertTrue(LocalEvidence().verified(photo))
        call_command("expire_operations", "--apply")
        self.assertFalse(Shift.objects.filter(pk=self.shift.pk).exists())
        self.assertFalse(Audit.objects.filter(shift_id=self.shift.pk).exists())
        self.assertFalse(Photo.objects.filter(pk=photo.pk).exists())
        self.assertFalse(LocalEvidence().verified(photo))
        self.assertTrue(Account.objects.filter(pk=self.driver.pk).exists())

    @override_settings(TIME_ZONE="America/New_York")
    def test_retention_is_48_elapsed_hours_even_across_daylight_saving_change(self):
        self.assertEqual(expiration_for(date(2026, 10, 31)), datetime(2026, 11, 3, 4, tzinfo=UTC))

    def test_admin_manages_credentials_and_plans_the_next_day(self):
        self.client.force_login(self.admin)
        password = "A-Test-Passphrase-85-Blue"
        result = self.client.post("/operations/accounts/new/", {
            "username": "Created.Driver", "first_name": "Created",
            "last_name": "Driver", "role": Account.Role.DRIVER, "is_active": "on", "password": password,
        })
        self.assertEqual(result.status_code, 302, result.context["form"].errors if result.status_code == 200 else "")
        driver = Account.objects.get(username="created.driver")
        self.assertTrue(driver.check_password(password))
        result = self.client.post("/operations/vans/new/", {
            "code": "FLEET-203", "registration": "TEST-203", "notes": "Spare van", "active": "on",
        })
        self.assertEqual(result.status_code, 302)
        van = Van.objects.get(code="FLEET-203")
        tomorrow = timezone.localdate() + timedelta(days=1)
        assignment = {
            "service_date": tomorrow.isoformat(), "driver": driver.pk, "van": van.pk,
            "name": "Morning deliveries", "drop_count": 2, "instructions": "Use the receiving door.",
            "stops": "Morning Market",
        }
        self.assertEqual(self.client.post("/operations/assign/", assignment).status_code, 302)
        route = Route.objects.get(name="Morning deliveries")
        self.assertEqual(list(route.stops.values_list("label", flat=True)), ["Morning Market", "Drop 02"])
        self.assertEqual(route.shift.expires_at, expiration_for(tomorrow))
        conflict = {**assignment, "name": "Conflict route", "van": self.other_van.pk}
        self.assertContains(self.client.post("/operations/assign/", conflict), "already has a different assignment")
        self.assertFalse(Route.objects.filter(name="Conflict route").exists())
        driver_browser = Client()
        self.assertEqual(driver_browser.post("/login/", {"username": "CREATED.DRIVER", "password": password}).status_code, 302)
        self.assertEqual(driver_browser.get("/api/driver/day/").json()["status"], "no-assignment")
        self.assertEqual(self.client.post(f"/operations/accounts/{driver.pk}/", {
            "username": driver.username, "first_name": "Created", "last_name": "Driver", "role": Account.Role.DRIVER,
        }).status_code, 302)
        self.assertEqual(driver_browser.get("/api/driver/day/").status_code, 401)
