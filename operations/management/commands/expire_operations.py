import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, transaction
from django.utils import timezone

from operations.models import Audit, LoginWindow, Shift
from operations.storage import StorageUnavailable, evidence_store

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Remove expired evidence from private storage, then remove the corresponding operational records."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Permanently delete expired data.")
        parser.add_argument("--watch", action="store_true", help="Keep scanning once per minute.")
        parser.add_argument("--heartbeat-file", type=Path, help="Touch this file after each successful scan.")

    def handle(self, *args, **options):
        if options["watch"] and not options["apply"]:
            raise CommandError("--watch requires --apply.")
        heartbeat = options["heartbeat_file"]
        while True:
            try:
                self.expire(options["apply"])
                if heartbeat and options["apply"]:
                    heartbeat.touch()
            except Exception:
                if not options["watch"]:
                    raise
                logger.exception("Retention scan failed. It will retry on the next pass.")
            if not options["watch"]:
                break
            close_old_connections()
            time.sleep(60)

    def expire(self, apply):
        now = timezone.now()
        eligible = Shift.objects.filter(expires_at__lte=now)
        expired_audit = Audit.objects.filter(expires_at__lte=now)
        if not apply:
            self.stdout.write(f"Eligible for deletion: {eligible.count()} assignments and {expired_audit.count()} audit entries.")
            return
        expired_audit.delete()
        ids = list(eligible.order_by("expires_at").values_list("id", flat=True))
        store = evidence_store()
        failures = 0
        removed = 0
        if ids:
            store.check_retention()
        for pk in ids:
            try:
                with transaction.atomic():
                    shift = eligible.select_for_update().filter(pk=pk).first()
                    if not shift:
                        continue
                    photos = list(shift.photos.all())
                    if settings.EVIDENCE_BUCKET and photos:
                        with ThreadPoolExecutor(max_workers=8) as pool:
                            list(pool.map(store.delete, photos))
                    else:
                        for photo in photos:
                            store.delete(photo)
                    shift.delete()
                    removed += 1
            except StorageUnavailable:
                failures += 1
                logger.warning("Retention deletion failed for assignment %s. The records will be retried.", pk)
        LoginWindow.objects.filter(opens_at__lt=now - timedelta(days=1)).delete()
        Session.objects.filter(expire_date__lte=now).delete()
        if removed:
            self.stdout.write(f"Expired {removed} assignments and their evidence.")
        if failures:
            raise CommandError(f"{failures} assignments still require storage cleanup.")
