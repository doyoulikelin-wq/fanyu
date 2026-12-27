"""Exercise the official SDK's serializer and signer without contacting OSS."""

import io
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from server.oss_storage import OSSStorage, Part, StorageConflict, StorageError, UploadNotFound

KEY = "media/" + "a" * 40
PUBLIC = "fy-assets.oss-ap-southeast-1.aliyuncs.com"


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setenv("FY_OSS_BUCKET", "fy-assets")
    monkeypatch.setenv("FY_OSS_REGION", "ap-southeast-1")
    monkeypatch.setenv("FY_OSS_INTERNAL", "1")
    monkeypatch.setenv("FY_OSS_PREFIX", "private/site/")
    monkeypatch.delenv("FY_OSS_RAM_ROLE", raising=False)
    monkeypatch.setenv("OSS_ACCESS_KEY_ID", "sample-id")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "example-value-for-testing")
    monkeypatch.setenv("OSS_SESSION_TOKEN", "sample-session")
    return OSSStorage.from_env()


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    calls, replies = [], []

    def fake_request(session, method, url, **options):
        parsed = urlsplit(url)
        assert parsed.scheme == "https"
        assert parsed.netloc == "fy-assets.oss-ap-southeast-1-internal.aliyuncs.com"
        assert options["verify"] and not options["allow_redirects"]
        calls.append((method, parsed, options["headers"]))
        status, data, headers = replies.pop(0)
        response = requests.Response()
        response.url = url
        response.status_code = status
        response.headers.update(
            {"Content-Length": str(len(data)), "Date": "Mon, 01 Dec 2025 12:00:00 GMT", **headers}
        )
        response.raw = io.BytesIO(data)
        return response

    monkeypatch.setattr(requests.Session, "request", fake_request)
    return calls, replies


def test_presign_scopes_and_binds_the_browser_upload(store, transport):
    calls, _ = transport
    assert store.location == "fy-assets/private/site"
    part = store.sign_part(KEY, "id+/=", 7, 2048)
    assert part["headers"] == {"Content-Type": "application/octet-stream"}
    url = urlsplit(part["url"])
    assert url.scheme == "https" and url.netloc == PUBLIC
    assert url.path == f"/private/site/{KEY}"
    query = parse_qs(url.query)
    assert query["x-oss-expires"] == ["600"]
    assert query["x-oss-additional-headers"] == ["content-length"]
    assert query["x-oss-security-token"] == ["sample-session"]
    assert query["x-oss-signature-version"] == ["OSS4-HMAC-SHA256"]
    assert query["partNumber"] == ["7"] and query["uploadId"] == ["id+/="]
    assert "example-value-for-testing" not in part["url"]
    different = store.sign_part(KEY, "id+/=", 7, 2049)
    assert parse_qs(urlsplit(different["url"]).query)["x-oss-signature"] != query["x-oss-signature"]
    read = urlsplit(store.sign_get(KEY, "video/mp4", "inline"))
    query = parse_qs(read.query)
    assert read.netloc == PUBLIC
    assert query["response-content-type"] == ["video/mp4"]
    assert query["response-content-disposition"] == ["inline"]
    assert 0 < int(query["x-oss-expires"][0]) <= 300
    assert not calls


def test_role_uses_refreshable_credentials_with_imdsv2(store, monkeypatch):
    from alibabacloud_credentials import client

    tokens = iter(("one", "two"))

    class Role:
        def __init__(self, config):
            assert config.type == "ecs_ram_role"
            assert config.role_name == "fy-media"
            assert config.disable_imds_v1

        def get_credential(self):
            return SimpleNamespace(
                access_key_id="role-id", access_key_secret="example", security_token=next(tokens)
            )

    monkeypatch.setattr(client, "Client", Role)
    monkeypatch.setenv("FY_OSS_RAM_ROLE", "fy-media")
    role = OSSStorage.from_env()
    for number, token in enumerate(("one", "two"), 1):
        part = role.sign_part(KEY, "id", number, 20)
        assert parse_qs(urlsplit(part["url"]).query)["x-oss-security-token"] == [token]


def test_sign_get_rejects_injected_response_headers(store):
    with pytest.raises(StorageError):
        store.sign_get(KEY, disposition="inline\r\nSet-Cookie: bad")


@pytest.mark.parametrize("key", ["", "../a", "a//b", "/test", "prefix/b?query", "%2e%2e"])
def test_reject_noncanonical_keys(store, key):
    with pytest.raises(StorageError):
        store.sign_get(key)


@pytest.mark.parametrize("number,size", [(0, 10), (1, 0), (1, 4194305), (True, 2), (1, 3.5)])
def test_invalid_part_parameters(store, number, size):
    with pytest.raises(StorageError):
        store.sign_part(KEY, "id", number, size)


def test_sdk_multipart_pagination_and_no_overwrite(store, transport):
    calls, replies = transport
    replies.append(
        (
            200,
            b"<InitiateMultipartUploadResult><UploadId>task</UploadId></InitiateMultipartUploadResult>",
            {},
        )
    )
    assert store.initiate(KEY) == "task"
    assert calls[-1][2]["x-oss-forbid-overwrite"] == "true"
    for n, more in ((1, "true"), (2, "false")):
        body = (
            f"<ListPartsResult><IsTruncated>{more}</IsTruncated>"
            f"<NextPartNumberMarker>{n}</NextPartNumberMarker>"
            f"<Part><PartNumber>{n}</PartNumber><Size>200000</Size>"
            f"<ETag>etag{n}</ETag></Part></ListPartsResult>"
        )
        replies.append((200, body.encode(), {}))
    parts = store.list_parts(KEY, "task")
    assert parts == [Part(1, 200000, "etag1"), Part(2, 200000, "etag2")]
    assert parse_qs(calls[-1][1].query)["part-number-marker"] == ["1"]
    with pytest.raises(StorageError):
        store.complete(KEY, "task", [parts[1]])
    replies.append(
        (
            200,
            b"<CompleteMultipartUploadResult><ETag>end</ETag></CompleteMultipartUploadResult>",
            {},
        )
    )
    store.complete(KEY, "task", parts)
    assert calls[-1][0] == "POST"
    assert calls[-1][2]["x-oss-forbid-overwrite"] == "true"
    assert all(path.path == f"/private/site/{KEY}" for _, path, _ in calls)


def test_abort_applies_only_to_the_multipart_session(store, transport):
    calls, replies = transport
    replies.append((204, b"", {}))
    store.abort(KEY, "task")
    method, target, _ = calls[-1]
    assert method == "DELETE" and parse_qs(target.query) == {"uploadId": ["task"]}


def test_conflicts_expired_sessions_and_private_errors(store, transport, tmp_path):
    calls, replies = transport
    conflict = (409, b"<Error><Code>FileAlreadyExists</Code></Error>", {})
    replies.extend([conflict, conflict])
    with pytest.raises(StorageConflict):
        store.complete(KEY, "task", [Part(1, 4, "tag")])
    source = tmp_path / "sample"
    source.write_bytes(b"test")
    with pytest.raises(StorageConflict):
        store.upload(KEY, source)
    assert calls[-1][2]["x-oss-forbid-overwrite"] == "true"
    replies.append((404, b"<Error><Code>NoSuchUpload</Code></Error>", {}))
    with pytest.raises(UploadNotFound):
        store.list_parts(KEY, "task")
    replies.append((404, b"", {}))
    assert store.head(KEY) is None
    replies.append(
        (403, b"<Error><Code>AccessDenied</Code><Message>sensitive</Message></Error>", {})
    )
    with pytest.raises(StorageError) as error:
        store.head(KEY)
    assert "sensitive" not in str(error.value) and KEY not in str(error.value)
    assert error.value.__suppress_context__


def test_head_download_and_range_reads(store, transport, tmp_path):
    calls, replies = transport
    headers = {
        "ETag": "tag",
        "Content-Length": "6",
        "Last-Modified": "Mon, 01 Dec 2025 12:00:00 GMT",
    }
    replies.append((200, b"", headers))
    info = store.head(KEY)
    assert info.size == 6 and info.etag == "tag"
    assert info.last_modified == datetime(2025, 12, 1, 12, tzinfo=timezone.utc)
    replies.append((206, b"bcd", {"Content-Range": "bytes 1-3/6"}))
    with store.open_stream(KEY, 1, 3) as stream:
        assert stream.read(1) == b"b"
        assert stream.read(2) == b"cd"
        assert stream.read(1) == b""
    assert stream.closed
    assert calls[-1][2]["Range"] == "bytes=1-3"
    assert calls[-1][2]["x-oss-range-behavior"] == "standard"
    replies.append((200, b"abcdef", {}))
    with pytest.raises(StorageError):
        store.open_stream(KEY, 2)
    replies.append((200, b"abcdef", {}))
    target = tmp_path / "download"
    store.download(KEY, target)
    assert target.read_bytes() == b"abcdef"


def test_inspection_seeks_without_downloading_entire_object(store, transport):
    calls, replies = transport
    size = 2 * 1024**3
    meta = {"ETag": "tag", "Last-Modified": "Mon, 01 Dec 2025 12:00:00 GMT"}
    header = (200, b"", {**meta, "Content-Length": str(size)})
    replies.extend(
        [
            header,
            (
                206,
                b"start" + bytes(128 * 1024),
                {
                    **meta,
                    "Content-Range": f"bytes 0-{size - 1}/{size}",
                },
            ),
            (206, b"tail", {**meta, "Content-Range": f"bytes {size - 4}-{size - 1}/{size}"}),
        ]
    )
    with store.open_for_inspection(KEY, size) as src:
        assert src.seekable() and src.read(5) == b"start"
        assert src.seek(-4, io.SEEK_END) == size - 4
        assert src.read(4) == b"tail"
    assert src.closed
    assert [call[0] for call in calls] == ["HEAD", "GET", "GET"]
    assert calls[-1][2]["Range"] == f"bytes={size - 4}-"
    replies.append(header)
    with pytest.raises(StorageError):
        store.open_for_inspection(KEY, size - 1)
