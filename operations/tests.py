import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .domain import audit, expiration_for
from .models import Account, Audit, Photo, Route, Shift, Stop, Van
from .storage import LocalEvidence, StorageUnavailable


class DeploymentHealthTest(TestCase):
    def test_health_response_detects_database_outage_without_exposing_details(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        with patch("operations.http.connection.cursor", side_effect=DatabaseError("Private connection details")):
            response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"unavailable\n")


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

    def test_reopening_and_updating_a_van_requires_new_inspections(self):
        data = self.store("start")
        self.store()
        Route.objects.filter(pk=self.route.pk).update(submitted_at=timezone.now())
        self.client.force_login(self.admin)
        reopen = f"/operations/routes/{self.route.pk}/reopen/"
        self.assertEqual(self.client.post(reopen, {"reason": ""}).status_code, 200)
        self.assertFalse(Audit.objects.filter(action="Route reopened").exists())
        self.assertEqual(self.client.post(reopen, {"reason": "Correct an inspection."}).status_code, 302)
        self.assertTrue(Audit.objects.filter(action="Route reopened").exists())
        self.assertEqual(self.client.post(f"/operations/routes/{self.route.pk}/update/", {
            "driver": self.driver.pk, "van": self.other_van.pk, "drop_count": 1,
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
        self.assertFalse(Audit.objects.filter(shift=self.shift).exists())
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
            "name": "Morning deliveries", "drop_count": 2,
        }
        self.assertEqual(self.client.post("/operations/assign/", assignment).status_code, 302)
        route = Route.objects.get(name="Morning deliveries")
        self.assertEqual(list(route.stops.values_list("position", flat=True)), [1, 2])
        self.assertEqual(route.instructions, "")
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

    def test_admin_pages_and_upload_classes(self):
        Route.objects.filter(pk=self.route.pk).update(instructions="Legacy receiver instructions")
        self.client.force_login(self.admin)
        dashboard = self.client.get("/operations/")
        self.assertNotContains(dashboard, "Vehicle inspections")
        self.assertContains(dashboard, "upload-unattempted")
        self.assertContains(dashboard, "Download day")
        self.assertNotContains(self.client.get("/operations/?upload=attempted"), self.route.name)
        detail = self.client.get(f"/operations/routes/{self.route.pk}/")
        self.assertContains(detail, "Drop 01")
        self.assertContains(detail, "Update route")
        for text in ("Central Market", "Legacy receiver instructions", "Assignment activity", "Edit route", "Reassign"):
            self.assertNotContains(detail, text)
        assign = self.client.get("/operations/assign/")
        self.assertEqual(list(assign.context["form"].fields), ["service_date", "driver", "van", "name", "drop_count"])
        update = self.client.get(f"/operations/routes/{self.route.pk}/update/")
        self.assertEqual(list(update.context["form"].fields), ["drop_count", "driver", "van"])
        self.client.force_login(self.driver)
        self.assertEqual(self.register(self.metadata()).status_code, 201)
        self.client.force_login(self.admin)
        attempted = self.client.get("/operations/?upload=attempted")
        self.assertContains(attempted, self.route.name)
        self.assertContains(attempted, "upload-attempted")

    def test_drop_allows_five_verified_photos_and_reserves_the_last_place(self):
        day = self.client.get("/api/driver/day/").json()
        self.assertEqual(day["required"]["delivery"], 2)
        self.assertEqual(day["maximum"]["delivery"], 5)
        for _ in range(4):
            self.store()
        fifth = self.metadata()
        self.assertEqual(self.register(fifth).status_code, 201)
        self.assertEqual(self.register(self.metadata()).json()["code"], "limit")
        self.assertEqual(self.upload(fifth).status_code, 200)
        self.assertEqual(self.register(self.metadata()).json()["code"], "limit")
        self.assertEqual(Photo.objects.filter(stop=self.stop, state=Photo.State.VERIFIED).count(), 5)

    def test_reducing_drops_preserves_proof_in_the_day_download(self):
        removed = Stop.objects.create(route=self.route, position=2, label="Legacy point")
        another = Route.objects.create(shift=self.shift, name="Also on this date")
        Stop.objects.create(route=another, position=1, label="Other location")
        evidence = self.store(stop=removed)
        pending = self.metadata(stop=removed)
        self.assertEqual(self.register(pending).status_code, 201)
        photo = Photo.objects.get(pk=evidence["id"])
        key = photo.object_key

        self.assertEqual(self.client.get("/operations/download/").status_code, 403)
        self.client.force_login(self.admin)
        change = self.client.post(f"/operations/routes/{self.route.pk}/update/", {
            "driver": self.driver.pk, "van": self.van.pk, "drop_count": 1,
        })
        self.assertEqual(change.status_code, 302)
        self.assertEqual(list(self.route.stops.values_list("position", flat=True)), [1])
        self.assertFalse(Stop.objects.filter(pk=removed.pk).exists())
        photo.refresh_from_db()
        self.assertIsNone(photo.stop_id)
        self.assertEqual((photo.removed_from_id, photo.removed_position), (self.route.id, 2))
        self.assertEqual(photo.object_key, key)
        self.assertTrue(LocalEvidence().verified(photo))
        self.assertEqual(Photo.objects.get(pk=pending["id"]).state, Photo.State.CANCELLED)
        event = Audit.objects.get(action="Route updated")
        self.assertEqual(event.expires_at, expiration_for(self.shift.service_date))
        self.assertIn("2 → 1 drops", event.detail)
        admin_detail = self.client.get(f"/operations/routes/{self.route.pk}/")
        self.assertContains(admin_detail, "Removed drop 02")
        self.assertContains(admin_detail, "upload-submitted")

        download = self.client.get("/operations/download/", {"date": self.shift.service_date.isoformat(), "route": self.route.name})
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertIn("no-store", download.headers["Cache-Control"])
        with ZipFile(BytesIO(b"".join(download.streaming_content))) as archive:
            root = f"{self.shift.service_date}/"
            selected = f"{root}route-{self.route.id:04d}-main-route/"
            elsewhere = f"{root}route-{another.id:04d}-also-on-this-date/"
            self.assertIn(selected + "drops/01/", archive.namelist())
            self.assertNotIn(selected + "drops/02/", archive.namelist())
            self.assertIn(elsewhere + "drops/01/", archive.namelist())
            self.assertEqual(archive.read(selected + f"removed-drops/02/{photo.id}.jpg"), self.content)
            self.assertIsNone(archive.testzip())

        self.client.force_login(self.driver)
        self.assertEqual(self.register(pending).status_code, 404)
        self.assertEqual(self.upload(evidence).json()["code"], "assignment")

    def test_updating_one_route_moves_its_proof_and_keeps_the_other_route(self):
        sibling = Route.objects.create(shift=self.shift, name="Remains with original driver")
        Stop.objects.create(route=sibling, position=1, label="Sibling")
        start = self.store("start")
        proof = self.store()
        pending = self.metadata()
        self.assertEqual(self.register(pending).status_code, 201)
        photo = Photo.objects.get(pk=proof["id"])
        key = photo.object_key
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(f"/operations/routes/{self.route.pk}/update/", {
            "driver": self.other_driver.pk, "van": self.van.pk, "drop_count": 2,
        }).status_code, 302)
        self.route.refresh_from_db()
        sibling.refresh_from_db()
        self.assertEqual(sibling.shift_id, self.shift.id)
        self.assertEqual(self.route.shift.driver_id, self.other_driver.id)
        self.assertEqual(list(self.route.stops.values_list("position", flat=True)), [1, 2])
        photo.refresh_from_db()
        self.assertEqual(photo.shift_id, self.route.shift_id)
        self.assertEqual(photo.object_key, key)
        self.assertTrue(LocalEvidence().verified(photo))
        self.assertEqual(Photo.objects.get(pk=pending["id"]).state, Photo.State.CANCELLED)
        self.assertContains(self.client.get(f"/operations/routes/{self.route.pk}/"), start["id"])
        self.client.force_login(self.driver)
        old_day = self.client.get("/api/driver/day/").json()
        self.assertEqual([route["id"] for route in old_day["assignments"][0]["routes"]], [sibling.id])
        self.assertEqual(self.register(self.metadata()).status_code, 404)
        self.client.force_login(self.other_driver)
        new_day = self.client.get("/api/driver/day/").json()
        moved_route = new_day["assignments"][0]["routes"][0]
        self.assertEqual((moved_route["id"], moved_route["stops"][0]["verified"]), (self.route.id, 1))

    def test_a_pending_delivery_can_sync_after_van_change_for_the_same_driver(self):
        Route.objects.create(shift=self.shift, name="Sibling route")
        pending = self.metadata()
        self.assertEqual(self.register(pending).status_code, 201)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(f"/operations/routes/{self.route.pk}/update/", {
            "driver": self.driver.pk, "van": self.other_van.pk, "drop_count": 1,
        }).status_code, 302)
        self.client.force_login(self.driver)
        self.assertEqual(self.register(pending).status_code, 200)
        self.assertEqual(self.upload(pending).status_code, 200)
        self.assertEqual(len(self.client.get("/api/driver/day/").json()["assignments"]), 2)

    def test_day_download_reports_unreadable_verified_photos(self):
        evidence = self.store()
        LocalEvidence().delete(Photo.objects.get(pk=evidence["id"]))
        self.client.force_login(self.admin)
        download = self.client.get("/operations/download/")
        with ZipFile(BytesIO(b"".join(download.streaming_content))) as archive:
            report = archive.read(f"{self.shift.service_date}/download-issues.txt").decode()
            self.assertIn(f"{evidence['id']}.jpg", report)
            self.assertFalse(any(member.endswith(".jpg") for member in archive.namelist()))
            self.assertIsNone(archive.testzip())
