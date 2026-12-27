"""Private OSS media, with separate service and browser endpoints."""

import io
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import alibabacloud_oss_v2 as oss

_BINARY = "application/octet-stream"
_PART_TTL = timedelta(minutes=10)
_READ_TTL = timedelta(minutes=5)


class StorageError(Exception):
    """Safe to report without leaking SDK request details or signed URLs."""


class StorageConflict(StorageError):
    """An existing object must not be overwritten."""


class UploadNotFound(StorageError):
    """The multipart session is no longer available."""


@dataclass(frozen=True)
class Part:
    number: int
    size: int
    etag: str


@dataclass(frozen=True)
class ObjectInfo:
    size: int
    etag: str
    last_modified: datetime


@contextmanager
def _guard(*, missing_ok=False):
    try:
        yield
    except StorageError:
        raise
    except Exception as exc:
        while isinstance(
            exc,
            (
                oss.exceptions.OperationError,
                oss.exceptions.RequestError,
                oss.exceptions.ResponseError,
            ),
        ):
            exc = exc.unwrap()
        if isinstance(exc, oss.exceptions.ServiceError):
            if exc.code == "NoSuchUpload":
                raise UploadNotFound("OSS 分片任务不存在或已结束") from None
            if missing_ok and exc.status_code == 404 and exc.code != "NoSuchBucket":
                return
            if exc.code in ("FileAlreadyExists", "ObjectAlreadyExists") or exc.status_code == 409:
                raise StorageConflict("OSS 对象已存在，未覆盖") from None
        raise StorageError("OSS 操作失败，请检查存储服务、网络和授权") from None


def _provider():
    role = os.environ.get("FY_OSS_RAM_ROLE", "").strip()
    if not role:
        # Reads OSS_ACCESS_KEY_ID, OSS_ACCESS_KEY_SECRET and optional OSS_SESSION_TOKEN.
        return oss.credentials.EnvironmentVariableCredentialsProvider()

    from alibabacloud_credentials.client import Client
    from alibabacloud_credentials.models import Config

    client = Client(Config(type="ecs_ram_role", role_name=role, disable_imds_v1=True))

    def refresh():
        current = client.get_credential()
        return oss.Credentials(
            current.access_key_id, current.access_key_secret, current.security_token
        )

    return oss.credentials.CredentialsProviderFunc(refresh)


def _check_path(path):
    if (
        not isinstance(path, str)
        or not path
        or any(
            segment in ("", ".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", segment)
            for segment in path.split("/")
        )
    ):
        raise StorageError("OSS 对象路径无效")


class _ObjectReader(io.RawIOBase):
    """Adapt SDK iter_bytes to bounded reads without buffering the entire video."""

    def __init__(self, body):
        self._body = body
        self._chunks = iter(body.iter_bytes(block_size=128 * 1024))
        self._pending = memoryview(b"")

    def readable(self):
        return True

    def readinto(self, buf):
        with _guard():
            while not self._pending:
                piece = next(self._chunks, None)
                if piece is None:
                    return 0
                self._pending = memoryview(piece)
            size = min(len(buf), len(self._pending))
            buf[:size] = self._pending[:size]
            self._pending = self._pending[size:]
            return size

    def close(self):
        if not self.closed:
            try:
                with _guard():
                    self._body.close()
            finally:
                super().close()


class _SeekableReader(io.RawIOBase):
    """Expose SDK range reads to media decoders without exposing OSS paths or errors."""

    def __init__(self, source):
        self._source = source

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        with _guard():
            return self._source.seek(offset, whence)

    def readinto(self, buf):
        with _guard():
            return self._source.readinto(buf)

    def close(self):
        if not self.closed:
            try:
                with _guard():
                    self._source.close()
            finally:
                super().close()


class OSSStorage:
    """Use a private, unversioned bucket with a distinct prefix per site."""

    @classmethod
    def from_env(cls):
        with _guard():
            return cls(
                bucket=os.environ["FY_OSS_BUCKET"].strip(),
                region=os.environ["FY_OSS_REGION"].strip(),
                prefix=os.environ.get("FY_OSS_PREFIX", "fangyu").strip("/"),
                internal=os.environ.get("FY_OSS_INTERNAL", "").lower() in {"1", "true", "yes"},
                provider=_provider(),
            )

    def __init__(self, *, bucket, region, prefix, internal, provider):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise StorageError("OSS Bucket 名称无效")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", region) or region.startswith("oss-"):
            raise StorageError("OSS 地域无效")
        _check_path(prefix)
        self.location = f"{bucket}/{prefix}"
        self._bucket = bucket
        self._prefix = prefix
        self._region = region
        self._provider = provider
        self._origin = f"https://{bucket}.oss-{region}.aliyuncs.com"

        def client(suffix):
            return oss.Client(
                oss.Config(
                    region=region,
                    endpoint=f"https://oss-{region}{suffix}.aliyuncs.com",
                    signature_version="v4",
                    credentials_provider=provider,
                    connect_timeout=6,
                    readwrite_timeout=90,
                    retry_max_attempts=3,
                )
            )

        self._public = client("")
        self._client = client("-internal") if internal else self._public

    def _key(self, key):
        _check_path(key)
        path = f"{self._prefix}/{key}"
        if len(path) > 1023:
            raise StorageError("OSS 对象路径过长")
        return path

    def initiate(self, key, content_type=_BINARY):
        with _guard():
            response = self._client.initiate_multipart_upload(
                oss.InitiateMultipartUploadRequest(
                    bucket=self._bucket,
                    key=self._key(key),
                    content_type=content_type,
                    forbid_overwrite=True,
                )
            )
            if not response.upload_id:
                raise StorageError("OSS 未返回分片任务编号")
            return response.upload_id

    def sign_part(self, key, upload_id, number, size):
        if (
            not isinstance(upload_id, str)
            or not upload_id
            or type(number) is not int
            or not 1 <= number <= 10000
            or type(size) is not int
            or not 1 <= size <= 4 * 1024 * 1024
        ):
            raise StorageError("OSS 分片参数无效")
        full_key = self._key(key)
        query = urlencode({"partNumber": number, "uploadId": upload_id}, quote_via=quote)
        # SDK 1.4.2 Client.presign does not pass Config.additional_headers to
        # SigningContext. Use the SDK's V4 signer directly to bind Content-Length.
        with _guard():
            request = oss.HttpRequest(
                method="PUT",
                url=f"{self._origin}/{full_key}?{query}",
                headers={"Content-Type": _BINARY, "Content-Length": str(size)},
            )
            now = datetime.now(timezone.utc)
            context = oss.SigningContext(
                product="oss",
                region=self._region,
                bucket=self._bucket,
                key=full_key,
                request=request,
                credentials=self._provider.get_credentials(),
                signing_time=now,
                additional_headers={"content-length"},
            )
            context.auth_method_query = True
            context.expiration_time = now + _PART_TTL
            oss.signer.SignerV4().sign(context)
            # Browsers compute the length from the Blob and forbid setting it manually.
            return {"url": request.url, "headers": {"Content-Type": _BINARY}}

    def list_parts(self, key, upload_id):
        full_key = self._key(key)
        parts = []
        marker = 0
        with _guard():
            while True:
                result = self._client.list_parts(
                    oss.ListPartsRequest(
                        bucket=self._bucket,
                        key=full_key,
                        upload_id=upload_id,
                        part_number_marker=marker,
                        max_parts=1000,
                    )
                )
                parts.extend(Part(p.part_number, p.size, p.etag) for p in result.parts or ())
                if not result.is_truncated:
                    return parts
                if not marker < result.next_part_number_marker <= 10000:
                    raise StorageError("OSS 分片列表分页异常")
                marker = result.next_part_number_marker

    def complete(self, key, upload_id, parts):
        if not parts or any(i != part.number or not part.etag for i, part in enumerate(parts, 1)):
            raise StorageError("OSS 分片不完整")
        with _guard():
            self._client.complete_multipart_upload(
                oss.CompleteMultipartUploadRequest(
                    bucket=self._bucket,
                    key=self._key(key),
                    upload_id=upload_id,
                    forbid_overwrite=True,
                    complete_multipart_upload=oss.CompleteMultipartUpload(
                        parts=[oss.UploadPart(part_number=p.number, etag=p.etag) for p in parts]
                    ),
                )
            )

    def abort(self, key, upload_id):
        with _guard():
            self._client.abort_multipart_upload(
                oss.AbortMultipartUploadRequest(
                    bucket=self._bucket, key=self._key(key), upload_id=upload_id
                )
            )

    def head(self, key):
        with _guard(missing_ok=True):
            obj = self._client.head_object(
                oss.HeadObjectRequest(bucket=self._bucket, key=self._key(key))
            )
            return ObjectInfo(obj.content_length, obj.etag, obj.last_modified)
        return None

    def upload(self, key, path, content_type=_BINARY):
        # PutObject streams from disk and supports up to 5 GiB (site limit: 2 GiB).
        with _guard():
            self._client.put_object_from_file(
                oss.PutObjectRequest(
                    bucket=self._bucket,
                    key=self._key(key),
                    content_type=content_type,
                    forbid_overwrite=True,
                ),
                str(path),
            )

    def download(self, key, path):
        """Download with SDK CRC64 checks into a caller-owned temporary file."""
        with _guard():
            self._client.get_object_to_file(
                oss.GetObjectRequest(bucket=self._bucket, key=self._key(key)), str(path)
            )

    def open_for_inspection(self, key, size):
        # Read container metadata and the first frame without staging a whole movie.
        with _guard():
            source = self._client.open_file(self._bucket, self._key(key))
            try:
                if source.seek(0, os.SEEK_END) != size:
                    raise StorageError("文件长度校验未通过")
                source.seek(0)
                return io.BufferedReader(_SeekableReader(source), buffer_size=128 * 1024)
            except Exception:
                source.close()
                raise

    def open_stream(self, key, start=None, end=None):
        """Read a full object or an inclusive byte interval. The caller must close the stream."""
        byte_range = None
        if start is not None or end is not None:
            start = 0 if start is None else start
            if start < 0 or (end is not None and end < start):
                raise StorageError("OSS 读取范围无效")
            byte_range = f"bytes={start}-{'' if end is None else end}"
        with _guard():
            response = self._client.get_object(
                oss.GetObjectRequest(
                    bucket=self._bucket,
                    key=self._key(key),
                    range_header=byte_range,
                    range_behavior="standard" if byte_range else None,
                )
            )
            if byte_range and response.status_code != 206:
                response.body.close()
                raise StorageError("OSS 未按指定范围返回内容")
            return io.BufferedReader(_ObjectReader(response.body), buffer_size=128 * 1024)

    def sign_get(self, key, content_type=None, disposition=None):
        if any(re.search(r"[\x00-\x1f\x7f]", h) for h in (content_type, disposition) if h):
            raise StorageError("OSS 响应头无效")
        with _guard():
            result = self._public.presign(
                oss.GetObjectRequest(
                    bucket=self._bucket,
                    key=self._key(key),
                    response_content_type=content_type,
                    response_content_disposition=disposition,
                    response_cache_control="private, no-store",
                ),
                expires=_READ_TTL,
            )
            return result.url
