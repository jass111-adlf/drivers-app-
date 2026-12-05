import hashlib
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

from botocore.exceptions import BotoCoreError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from PIL import Image

from operations.storage import StorageUnavailable, evidence_store


class Command(BaseCommand):
    help = "Verify the production database schema and private evidence storage."

    def handle(self, *args, **options):
        if settings.DEMO:
            raise CommandError("Set production configuration before running the deployment check.")
        executor = MigrationExecutor(connection)
        if executor.migration_plan(executor.loader.graph.leaf_nodes()):
            raise CommandError("Apply database migrations before starting the web and retention services.")

        buffer = BytesIO()
        Image.new("RGB", (8, 8)).save(buffer, format="JPEG")
        content = buffer.getvalue()
        probe = SimpleNamespace(
            object_key=f"evidence/deployment-check/{uuid4()}.jpg",
            sha256=hashlib.sha256(content).hexdigest(),
            size=len(content),
        )
        try:
            store = evidence_store()
            try:
                store.put(probe, content)
                if not store.verified(probe):
                    raise StorageUnavailable
                stream = store.open(probe)
                if stream is None:
                    raise StorageUnavailable
                with closing(stream):
                    if stream.read(probe.size + 1) != content:
                        raise StorageUnavailable
            finally:
                store.delete(probe)
        except (StorageUnavailable, BotoCoreError, OSError) as exc:
            raise CommandError(
                "The private evidence storage probe failed. Check the bucket settings, workload permissions, and connectivity. "
                f"If cleanup failed, inspect the synthetic object {probe.object_key}."
            ) from exc

        self.stdout.write(self.style.SUCCESS("Database schema and private evidence storage are ready."))
