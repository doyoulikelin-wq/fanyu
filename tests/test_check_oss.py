"""Offline CLI checks. Both the direct HTTP transport and SDK calls are replaced."""

import io
from unittest.mock import Mock

import pytest
import requests

from server import check_oss
from server.oss_storage import OSSStorage, Part

ORIGIN = "https://media.example.org"
ARGS = ["--origin", ORIGIN]
ENDPOINT = "https://fy-assets.oss-ap-southeast-1.aliyuncs.com/private/site/"
SECRET = "must-never-be-printed"


def reply(status=200, **headers):
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO()
    response.headers.update(
        {
            "Access-Control-Allow-Origin": ORIGIN,
            "Access-Control-Allow-Methods": "GET, PUT",
            "Access-Control-Allow-Headers": "content-type, x-test",
            "ETag": '"verified"',
            **headers,
        }
    )
    return response


@pytest.fixture(autouse=True)
def offline(monkeypatch, capsys):
    monkeypatch.setenv("FY_OSS_BUCKET", "fy-assets")
    monkeypatch.setenv("FY_OSS_REGION", "ap-southeast-1")
    monkeypatch.setenv("FY_OSS_PREFIX", "private/site/")
    monkeypatch.setenv("FY_OSS_INTERNAL", "1")
    for name in (
        "FY_OSS_RAM_ROLE",
        "OSS_ACCESS_KEY_ID",
        "OSS_ACCESS_KEY_SECRET",
        "OSS_SESSION_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    calls = Mock(side_effect=[reply(), reply()])
    monkeypatch.setattr(requests.Session, "request", calls)
    store = Mock(spec=OSSStorage)
    store.head.return_value = None
    store.initiate.return_value = "this-probe"
    store.sign_part.side_effect = lambda key, *_: {
        "url": ENDPOINT + key + "?x-oss-signature=" + SECRET,
        "headers": {"Content-Type": "application/octet-stream"},
    }
    store.list_parts.return_value = [Part(1, 128 * 1024, "verified")]
    build = Mock(return_value=store)
    monkeypatch.setattr(OSSStorage, "from_env", build)
    yield calls, store, build
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err
    store.complete.assert_not_called()
    store.upload.assert_not_called()


def test_anonymous_preflight(offline):
    http, store, build = offline
    assert check_oss.main(["--origin", ORIGIN + ":443/"]) == 0
    build.assert_not_called()
    assert not store.mock_calls
    assert http.call_count == 1
    method, url = http.call_args.args
    assert method == "OPTIONS" and url.startswith(ENDPOINT + "media/") and "?" not in url
    kwargs = http.call_args.kwargs
    assert kwargs["headers"] == {
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "content-type",
    }
    assert kwargs["allow_redirects"] is False and kwargs["data"] is None


@pytest.mark.parametrize(
    "response",
    [
        reply(302),
        reply(403),
        reply(500),
        reply(**{"Access-Control-Allow-Origin": "*"}),
        reply(**{"Access-Control-Allow-Origin": "https://other.example.org"}),
        reply(**{"Access-Control-Allow-Methods": "GET,PUTTING"}),
        reply(**{"Access-Control-Allow-Headers": "x-content-type"}),
    ],
)
def test_bad_preflight_never_starts_upload(offline, response):
    http, _, build = offline
    http.side_effect = [response]
    assert check_oss.main([*ARGS, "--probe"]) == 1
    build.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["--origin", "http://example.org"],
        ["--origin", ORIGIN + "/fy/"],
        ["--origin", "https://user:password@example.org"],
        [*ARGS, "--pr"],
    ],
)
def test_invalid_origin_or_abbreviated_probe(offline, args):
    with pytest.raises(SystemExit) as failure:
        check_oss.main(args)
    assert failure.value.code == 2
    offline[0].assert_not_called()


def test_probe_uploads_one_synthetic_part_and_aborts(offline):
    http, store, _ = offline
    assert check_oss.main([*ARGS, "--probe"]) == 0
    key = store.head.call_args.args[0]
    assert key.startswith("media/") and len(key.split("/")[1]) == 40
    store.initiate.assert_called_once_with(key)
    store.sign_part.assert_called_once_with(key, "this-probe", 1, 128 * 1024)
    store.list_parts.assert_called_once_with(key, "this-probe")
    store.abort.assert_called_once_with(key, "this-probe")
    assert http.call_count == 2 and http.call_args.args[0] == "PUT"
    assert http.call_args.kwargs["allow_redirects"] is False
    assert http.call_args.kwargs["headers"]["Origin"] == ORIGIN
    assert http.call_args.kwargs["data"] == bytes(128 * 1024)


@pytest.mark.parametrize("stage", ["sign", "put", "redirect", "list", "size", "etag", "abort"])
def test_probe_failure_aborts_only_its_own_upload(offline, stage):
    http, store, _ = offline
    if stage == "sign":
        store.sign_part.side_effect = ValueError(SECRET)
    elif stage == "put":
        http.side_effect = [reply(), requests.ConnectionError(SECRET)]
    elif stage == "redirect":
        http.side_effect = [reply(), reply(307)]
    elif stage == "list":
        store.list_parts.side_effect = RuntimeError(SECRET)
    elif stage == "size":
        store.list_parts.return_value = [Part(1, 1, "verified")]
    elif stage == "etag":
        store.list_parts.return_value = [Part(1, 128 * 1024, "other")]
    else:
        store.abort.side_effect = RuntimeError(SECRET)
    assert check_oss.main([*ARGS, "--probe"]) == 1
    store.abort.assert_called_once_with(store.initiate.call_args.args[0], "this-probe")


def test_object_collision_stops_before_upload(offline):
    _, store, _ = offline
    store.head.return_value = object()
    assert check_oss.main([*ARGS, "--probe"]) == 1
    store.initiate.assert_not_called()
    store.abort.assert_not_called()
