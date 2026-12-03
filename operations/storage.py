import base64
import hashlib
import logging
import os
from functools import lru_cache

from django.conf import settings

logger = logging.getLogger(__name__)


class StorageUnavailable(Exception):
    pass


def checksum(photo):
    return base64.b64encode(bytes.fromhex(photo.sha256)).decode("ascii")


class LocalEvidence:
    def path(self, photo):
        return settings.EVIDENCE_ROOT / photo.object_key

    def put(self, photo, content):
        path = self.path(photo)
        temporary = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with temporary.open("wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        except OSError as exc:
            raise StorageUnavailable from exc

    def verified(self, photo):
        try:
            with self.path(photo).open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest() == photo.sha256
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StorageUnavailable from exc

    def open(self, photo):
        try:
            return self.path(photo).open("rb")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StorageUnavailable from exc

    def check_retention(self):
        pass

    def delete(self, photo):
        path = self.path(photo)
        try:
            path.unlink(missing_ok=True)
            path.with_suffix(".tmp").unlink(missing_ok=True)
        except OSError as exc:
            raise StorageUnavailable from exc


class S3Evidence:
    def __init__(self, bucket):
        import boto3
        from botocore.config import Config
        self.bucket = bucket
        self.client = boto3.client("s3", config=Config(
            connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2},
        ))

    def call(self, operation, **arguments):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return getattr(self.client, operation)(Bucket=self.bucket, **arguments)
        except ClientError as exc:
            if operation in {"head_object", "get_object"} and exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                return None
            logger.warning("Evidence storage request %s failed (%s)", operation, exc.response.get("Error", {}).get("Code"))
            raise StorageUnavailable from exc
        except BotoCoreError as exc:
            logger.warning("Evidence storage request %s failed", operation)
            raise StorageUnavailable from exc

    def put(self, photo, content):
        self.call(
            "put_object", Key=photo.object_key, Body=content, ContentType="image/jpeg",
            ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum(photo), ServerSideEncryption="AES256",
        )

    def verified(self, photo):
        result = self.call("head_object", Key=photo.object_key, ChecksumMode="ENABLED")
        return bool(result and result["ContentLength"] == photo.size and result.get("ChecksumSHA256") == checksum(photo))

    def open(self, photo):
        result = self.call("get_object", Key=photo.object_key)
        return result["Body"] if result else None

    def check_privacy(self):
        result = self.call("get_public_access_block")
        protections = result.get("PublicAccessBlockConfiguration", {})
        required = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
        if not all(protections.get(protection) for protection in required):
            logger.error("Enable all four S3 Block Public Access settings on the evidence bucket.")
            raise StorageUnavailable

    def check_retention(self):
        result = self.call("get_bucket_versioning")
        if result.get("Status") in {"Enabled", "Suspended"}:
            logger.error("Evidence bucket must never have been versioned for object expiration to be permanent.")
            raise StorageUnavailable

    def delete(self, photo):
        self.call("delete_object", Key=photo.object_key)
        if self.call("head_object", Key=photo.object_key) is not None:
            raise StorageUnavailable


@lru_cache(maxsize=1)
def s3_store(bucket):
    store = S3Evidence(bucket)
    store.check_privacy()
    store.check_retention()
    return store


def evidence_store():
    if settings.EVIDENCE_BUCKET:
        return s3_store(settings.EVIDENCE_BUCKET)
    return LocalEvidence()
