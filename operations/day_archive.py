import hashlib
from contextlib import closing
from zipfile import ZIP_STORED, ZipFile

from botocore.exceptions import BotoCoreError
from django.utils import timezone
from django.utils.text import slugify

from .domain import MAX_IMAGE_BYTES, archived_route_evidence, split_photos
from .models import Photo
from .storage import StorageUnavailable


class ZipOutput:
    """An unseekable sink that hands completed ZIP bytes back to the response."""

    def __init__(self):
        self.chunks = []

    def write(self, data):
        if data:
            self.chunks.append(data)
        return len(data)

    def flush(self):
        pass

    def drain(self):
        chunks, self.chunks = self.chunks, []
        return chunks


def route_folders(route):
    targets = split_photos(route.shift.photos.all(), route.shift)
    earlier, removed = archived_route_evidence(route)
    yield "start-inspection/", targets.get((Photo.Kind.START, None), [])
    yield "drops/", []
    for stop in route.stops.all():
        yield f"drops/{stop.position:02d}/", targets.get((Photo.Kind.DELIVERY, stop.pk), [])
    yield "end-inspection/", targets.get((Photo.Kind.END, None), [])
    if removed:
        yield "removed-drops/", []
        for position, photos in removed:
            yield f"removed-drops/{position:02d}/", photos
    if earlier:
        yield "earlier-inspections/", []
        for kind in (Photo.Kind.START, Photo.Kind.END):
            yield f"earlier-inspections/{kind}/", [photo for photo in earlier if photo.kind == kind]


def stream_day_archive(day, routes, store):
    output = ZipOutput()
    issues = []
    root = f"{day.isoformat()}/"
    with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=True) as archive:
        archive.mkdir(root)
        yield from output.drain()
        for route in routes:
            suffix = slugify(route.name) or "route"
            folder = f"{root}route-{route.pk:04d}-{suffix}/"
            if route.shift.expires_at <= timezone.now():
                issues.append(f"{folder} — assignment expired during download")
                continue
            archive.mkdir(folder)
            yield from output.drain()
            for relative_path, photos in route_folders(route):
                archive.mkdir(folder + relative_path)
                yield from output.drain()
                for photo in photos:
                    if photo.state != Photo.State.VERIFIED:
                        continue
                    name = f"{folder}{relative_path}{photo.pk}.jpg"
                    if route.shift.expires_at <= timezone.now():
                        issues.append(f"{name} — assignment expired during download")
                        continue
                    try:
                        if not 0 < photo.size <= MAX_IMAGE_BYTES:
                            raise StorageUnavailable
                        source = store.open(photo)
                        if source is None:
                            raise StorageUnavailable
                        with closing(source):
                            content = source.read(photo.size + 1)
                        if len(content) != photo.size or hashlib.sha256(content).hexdigest() != photo.sha256:
                            raise StorageUnavailable
                    except (OSError, BotoCoreError, StorageUnavailable):
                        issues.append(f"{name} — verified photo unavailable or unreadable")
                        continue
                    archive.writestr(name, content)
                    yield from output.drain()
        if issues:
            archive.writestr(root + "download-issues.txt", "\n".join(issues) + "\n")
    yield from output.drain()
