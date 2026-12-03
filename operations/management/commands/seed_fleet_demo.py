import hashlib
import os
import uuid
from datetime import timedelta
from io import BytesIO

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageDraw

from operations.domain import audit, expiration_for
from operations.models import Account, Photo, Route, Shift, Stop, Van
from operations.storage import evidence_store


class Command(BaseCommand):
    help = "Populate a fresh local demo with synthetic assignments and clearly marked sample evidence."

    def handle(self, *args, **options):
        if not settings.DEMO or settings.EVIDENCE_BUCKET:
            raise CommandError("Sample data requires the local demo and local photo storage.")
        admin_password = os.environ.get("FLEET_DEMO_ADMIN_PASSWORD", "")
        driver_password = os.environ.get("FLEET_DEMO_DRIVER_PASSWORD", "")
        if min(len(admin_password), len(driver_password)) < 12:
            raise CommandError("Provide FLEET_DEMO_ADMIN_PASSWORD and FLEET_DEMO_DRIVER_PASSWORD (at least 12 characters each).")
        if Account.objects.exists():
            raise CommandError("The demo requires an empty account database.")
        today = timezone.localdate()
        with transaction.atomic():
            admin = self.account("dispatcher", "Jamie", "Morgan", admin_password, Account.Role.ADMIN)
            casey = self.account("driver", "Casey", "Shah", driver_password)
            riley = self.account("riley", "Riley", "Patel", None)
            dev = self.account("dev", "Dev", "Mehta", None)
            jo = self.account("jo", "Jo", "Fernandes", None)
            sam = self.account("sam", "Sam", "Rao", None)
            nia = self.account("nia", "Nia", "Das", None)
            examples = [
                (casey, "VAN-104", "North Loop", ["Maple Market", "Northgate Stores", "Parkside Foods"], "progress"),
                (riley, "VAN-108", "Riverside", ["Riverfront Goods", "Wharf Market", "Canal Supply", "Harbour Foods"], "submitted"),
                (dev, "VAN-112", "Central Market", ["City Wholesale", "Market Street", "Crossroads Foods", "Central Supply", "Station Market"], "ready"),
                (jo, "VAN-116", "East Corridor", ["Eastpoint Foods", "Elm Street Market", "Greenway Stores"], "pending"),
                (sam, "VAN-120", "West Industrial", ["Westgate Foods", "Foundry Distribution", "Cedar Wholesale", "Mill Market"], "scheduled"),
                (nia, "VAN-124", "South Estate", ["South Street Stores", "Estate Market", "Pine Goods"], "failed"),
            ]
            for index, (driver, code, name, labels, state) in enumerate(examples, start=1):
                van = Van.objects.create(code=code, registration=f"MH 12 FL {2100 + index}")
                self.route(admin, today, driver, van, name, labels, state)
            self.route(admin, today - timedelta(days=1), casey, Van.objects.get(code="VAN-104"),
                       "North Loop", ["Maple Market", "Northgate Stores"], "submitted")
        self.stdout.write("Demo ready. Sign-in usernames are dispatcher and driver.")

    @staticmethod
    def account(username, first, last, password, role=Account.Role.DRIVER):
        return Account.objects.create_user(username=username, first_name=first, last_name=last, password=password, role=role)

    def route(self, admin, day, driver, van, name, labels, state):
        shift = Shift.objects.create(service_date=day, expires_at=expiration_for(day), driver=driver, van=van)
        route = Route.objects.create(
            shift=shift, name=name, instructions="Use the receiving entrance. Capture the delivered goods and the delivery location.",
        )
        stops = [Stop.objects.create(route=route, position=index, label=label) for index, label in enumerate(labels, start=1)]
        audit(admin, "Route assigned", f"{name} · {driver.label} · {van.code} · {len(stops)} drops", shift)
        if state in {"progress", "ready", "submitted"}:
            for view in ("Front", "Rear", "Left", "Right", "Interior"):
                self.photo(shift, "start", view)
        if state in {"ready", "submitted"}:
            for view in ("Front", "Rear", "Left", "Right", "Interior"):
                self.photo(shift, "end", view)
        if state in {"progress", "ready", "submitted"}:
            for stop in stops[:1] if state == "progress" else stops:
                for view in ("Goods", "Location"):
                    self.photo(shift, "delivery", view, stop)
        if state in {"pending", "failed"}:
            self.photo(shift, "delivery", "Goods", stops[0], state)
        if state == "submitted":
            route.submitted_at = timezone.now()
            route.save(update_fields=["submitted_at"])
            audit(driver, "Route submitted", route.name, shift)

    @staticmethod
    def photo(shift, kind, view, stop=None, state=Photo.State.VERIFIED):
        background = {"start": "#183956", "delivery": "#244a48", "end": "#373959"}[kind]
        image = Image.new("RGB", (720, 480), background)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((60, 75, 660, 405), radius=24, outline="#c6d7e0", width=3)
        draw.text((95, 125), "SAMPLE EVIDENCE", fill="white", font_size=42)
        draw.text((95, 209), f"{shift.van.code} / {view}", fill="#e3eded", font_size=32)
        draw.text((95, 300), "Synthetic preview data", fill="#c6d7e0", font_size=24)
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=85)
        content = buffer.getvalue()
        photo = Photo.objects.create(
            pk=uuid.uuid4(), shift=shift, stop=stop, van=shift.van, uploader=shift.driver,
            kind=kind, inspection_revision=0 if stop else shift.inspection_revision,
            state=state, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
            verified_at=timezone.now() if state == Photo.State.VERIFIED else None,
            issue="Storage confirmation timed out." if state == Photo.State.FAILED else "",
        )
        if state == Photo.State.VERIFIED:
            evidence_store().put(photo, content)
