"""How long ``ArtifactStore.upload_bytes`` keeps trying to write a file.

These tests run the real ``google.cloud.storage`` upload code against a
simulated HTTP connection and a simulated clock, so they model slow and
stalled networks without waiting. Every Stage 12 artifact is written through
``upload_bytes``: the simulation workers' input and output files, for API v2
simulation runs and for the comparison path alike, and the
coordinators' aggregate and comparison files.

The production failures they reproduce are in issue #1145: two reform
workers whose output file write failed with ``RetryError ... Timeout of
120.0s exceeded, last exception: ('Connection aborted.', TimeoutError('The
write operation timed out'))`` after two of its requests stalled for 60 s
each. The issue also has the upload times the rates here are set against:
the slowest production write without a stalled request sent 8.3 MB at
332 KB/s, and the slowest request that finished after a stall about
136 KB/s. The tests send files at 100 KB/s and 200 KB/s, and stall a
connection for five minutes.
"""

import base64
import hashlib
import json
import math
from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import google_crc32c
import pytest
import requests
from google.api_core.exceptions import RetryError
from google.api_core.retry import retry_base, retry_unary
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage
from policyengine_simulation_executor.artifact_store import ArtifactStore
from policyengine_simulation_executor.stage12_timeouts import (
    ARTIFACT_WRITE_SECONDS,
    UPLOAD_REQUEST_TIMEOUT_SECONDS,
)
from requests.structures import CaseInsensitiveDict

BUCKET_NAME = "stage12-artifacts"
OUTPUT_PATH = "stage-12-runs/production/2026/11/evaluation/simulations/reform.parquet"
PARQUET_MEDIA_TYPE = "application/vnd.apache.parquet"
RESUMABLE_SESSION_URL = "https://storage.simulated/upload/session?upload_id=1"

# Output file sizes from the production artifact bucket. Up to 8 MiB, the
# storage library sends a file in one multipart request; above it, as a
# resumable upload: one request that opens the upload, then one that sends
# the file.
# A US national file (populace_us_2024).
US_NATIONAL_OUTPUT_BYTES = 6_511_791
# A UK national file (microcosm_uk_2024_25).
UK_NATIONAL_OUTPUT_BYTES = 8_307_693
# The largest file: US local areas (populace_us_2024_acs_local).
LARGEST_OUTPUT_BYTES = 17_921_840

# What requests raises when a socket write times out while urllib3 sends a
# request body, as in both production failures.
WRITE_TIMED_OUT = ("Connection aborted.", TimeoutError("The write operation timed out"))
RESPONSE_LOST = (
    "Connection aborted.",
    ConnectionResetError("Connection reset by peer"),
)


@dataclass
class SimulatedClock:
    """Seconds since the test started, moved only by requests and retry sleeps."""

    now: float = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@dataclass(frozen=True)
class SentRequest:
    """One request the simulated connection received, and whether it finished."""

    method: str
    url: str
    timeout: float
    started_at: float
    finished: bool

    @property
    def query(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.url).query)


@dataclass
class SimulatedStorageConnection:
    """A requests-style session answering Cloud Storage uploads on a simulated clock.

    Sending a request body takes ``len(body) / bytes_per_second`` simulated
    seconds. A request started before ``stalled_until`` makes no progress at
    all, as on a connection that has stopped carrying data, and so does every
    request sending a resumable upload's file when ``file_requests_stall``
    is set. A request whose
    body isn't sent when its timeout runs out fails the way a socket write
    timeout does in production. The connection holds one object: an upload
    with ``ifGenerationMatch=0`` once it exists is refused with HTTP 412, and
    a request to a finished resumable upload session gets the stored object
    back, as Cloud Storage answers it. ``lose_first_response`` stores the
    object but drops the response to the request that completed it, as a
    reset connection does.
    """

    clock: SimulatedClock
    bytes_per_second: float
    stalled_until: float = 0.0
    file_requests_stall: bool = False
    lose_first_response: bool = False
    requests: list[SentRequest] = field(default_factory=list)
    object_exists: bool = False
    # The storage client reads this to choose between its API base URLs.
    is_mtls: bool = False
    _resumable_body: bytearray = field(default_factory=bytearray)
    _resumable_query: dict[str, list[str]] = field(default_factory=dict)
    _finished_session_object: dict[str, str] | None = None

    def request(self, method, url, data=None, headers=None, timeout=None, **options):
        body = data.encode() if isinstance(data, str) else (data or b"")
        # urllib3 applies the connect timeout while it sends a request body.
        send_timeout = timeout[0] if isinstance(timeout, tuple) else timeout
        started_at = self.clock.now
        send_seconds = len(body) / self.bytes_per_second
        stalled = started_at < self.stalled_until or (
            self.file_requests_stall and method == "PUT"
        )
        if stalled or send_seconds > send_timeout:
            self.clock.now += send_timeout
            self.requests.append(
                SentRequest(method, url, send_timeout, started_at, finished=False)
            )
            raise requests.ConnectionError(WRITE_TIMED_OUT)
        self.clock.now += send_seconds
        self.requests.append(
            SentRequest(method, url, send_timeout, started_at, finished=True)
        )
        return self._answer(method, url, body, CaseInsensitiveDict(headers or {}))

    def upload_requests(self) -> list[SentRequest]:
        """Return the requests that carry the upload's preconditions (not file data)."""
        return [sent for sent in self.requests if sent.method == "POST"]

    def _answer(self, method, url, body, headers):
        query = parse_qs(urlsplit(url).query)
        upload_type = query.get("uploadType")
        if method == "POST" and upload_type == ["multipart"]:
            return self._complete_object(method, url, query, payload=None)
        if method == "POST" and upload_type == ["resumable"]:
            if self._precondition_fails(query):
                return _precondition_failed(method, url)
            self._resumable_query = query
            return _response(
                method, url, 200, headers={"Location": RESUMABLE_SESSION_URL}
            )
        if method == "PUT" and url == RESUMABLE_SESSION_URL:
            if self._finished_session_object is not None:
                return _response(
                    method, url, 200, payload=self._finished_session_object
                )
            first_byte, last_byte, total_bytes = _content_range(
                headers["Content-Range"]
            )
            self._resumable_body[first_byte : last_byte + 1] = body
            if last_byte + 1 < total_bytes:
                return _response(
                    method, url, 308, headers={"Range": f"bytes=0-{last_byte}"}
                )
            return self._complete_object(
                method, url, self._resumable_query, payload=bytes(self._resumable_body)
            )
        msg = f"unexpected request: {method} {url}"
        raise AssertionError(msg)

    def _precondition_fails(self, query) -> bool:
        return query.get("ifGenerationMatch") == ["0"] and self.object_exists

    def _complete_object(self, method, url, query, *, payload):
        """Store the object; ``payload`` is the file of a resumable upload."""
        if self._precondition_fails(query):
            return _precondition_failed(method, url)
        self.object_exists = True
        resource = {"bucket": BUCKET_NAME, "name": OUTPUT_PATH, "generation": "1"}
        if payload is not None:
            resource |= {
                "size": str(len(payload)),
                "crc32c": _base64(google_crc32c.Checksum(payload).digest()),
                "md5Hash": _base64(hashlib.md5(payload).digest()),  # noqa: S324  # Cloud Storage reports MD5 checksums
            }
            self._finished_session_object = resource
        if self.lose_first_response:
            self.lose_first_response = False
            raise requests.ConnectionError(RESPONSE_LOST)
        return _response(method, url, 200, payload=resource)


def _base64(digest: bytes) -> str:
    return base64.b64encode(digest).decode()


def _content_range(header: str) -> tuple[int, int, int]:
    byte_range, _, total = header.removeprefix("bytes ").partition("/")
    first, _, last = byte_range.partition("-")
    return int(first), int(last), int(total)


def _response(method, url, status_code, *, payload=None, headers=None):
    response = requests.Response()
    response.status_code = status_code
    response.headers = CaseInsensitiveDict(headers or {})
    response._content = b"" if payload is None else json.dumps(payload).encode()
    response.request = requests.Request(method, url).prepare()
    return response


def _precondition_failed(method, url):
    return _response(
        method,
        url,
        412,
        payload={"error": {"code": 412, "message": "conditionNotMet"}},
    )


@pytest.fixture
def clock(monkeypatch):
    simulated = SimulatedClock()
    # api_core's retry measures its deadline and sleeps through these modules.
    simulated_time = SimpleNamespace(
        monotonic=simulated.monotonic, sleep=simulated.sleep
    )
    monkeypatch.setattr(retry_unary, "time", simulated_time)
    monkeypatch.setattr(retry_base, "time", simulated_time)
    return simulated


def _store(connection: SimulatedStorageConnection) -> ArtifactStore:
    client = storage.Client(
        project="simulated-project",
        credentials=AnonymousCredentials(),
        _http=connection,
    )
    return ArtifactStore(BUCKET_NAME, client=client)


def _upload(connection: SimulatedStorageConnection, size_bytes: int) -> bool:
    return _store(connection).upload_bytes(
        OUTPUT_PATH, bytes(size_bytes), content_type=PARQUET_MEDIA_TYPE
    )


def _every_upload_is_write_once(connection: SimulatedStorageConnection) -> bool:
    return all(
        sent.query.get("ifGenerationMatch") == ["0"]
        for sent in connection.upload_requests()
    )


def test_us_national_output_file_sent_at_100_kb_per_second_is_written(clock):
    # 6.5 MB at 100 KB/s: 65 s for the one multipart request.
    connection = SimulatedStorageConnection(clock, bytes_per_second=100_000)

    assert _upload(connection, US_NATIONAL_OUTPUT_BYTES) is True

    assert connection.object_exists
    assert [sent.finished for sent in connection.requests] == [True]
    assert _every_upload_is_write_once(connection)


def test_uk_national_output_file_sent_at_100_kb_per_second_is_written(clock):
    # 8.3 MB at 100 KB/s: 83 s for the one multipart request.
    connection = SimulatedStorageConnection(clock, bytes_per_second=100_000)

    assert _upload(connection, UK_NATIONAL_OUTPUT_BYTES) is True

    assert connection.object_exists
    assert [sent.finished for sent in connection.requests] == [True]
    assert _every_upload_is_write_once(connection)


def test_largest_output_file_sent_at_200_kb_per_second_is_written(clock):
    # 17.9 MB at 200 KB/s: 90 s for the request that sends the file.
    connection = SimulatedStorageConnection(clock, bytes_per_second=200_000)

    assert _upload(connection, LARGEST_OUTPUT_BYTES) is True

    assert connection.object_exists
    assert [(sent.method, sent.finished) for sent in connection.requests] == [
        ("POST", True),
        ("PUT", True),
    ]
    assert _every_upload_is_write_once(connection)


def test_output_file_is_written_after_the_connection_stalls_for_five_minutes(clock):
    connection = SimulatedStorageConnection(
        clock, bytes_per_second=5_000_000, stalled_until=300.0
    )

    assert _upload(connection, UK_NATIONAL_OUTPUT_BYTES) is True

    assert connection.object_exists
    assert [sent.finished for sent in connection.requests][-1] is True
    assert _every_upload_is_write_once(connection)


def test_retry_after_a_lost_response_finds_the_file_already_written(clock):
    connection = SimulatedStorageConnection(
        clock, bytes_per_second=5_000_000, lose_first_response=True
    )

    # The retried request is refused because the first one stored the object,
    # which ``upload_bytes`` reports as an existing object, not a failure.
    assert _upload(connection, UK_NATIONAL_OUTPUT_BYTES) is False

    assert connection.object_exists
    assert len(connection.upload_requests()) == 2
    assert _every_upload_is_write_once(connection)


def test_retry_after_a_lost_response_on_a_resumable_upload_gets_the_stored_file(
    clock,
):
    connection = SimulatedStorageConnection(
        clock, bytes_per_second=5_000_000, lose_first_response=True
    )

    # The retried request goes to the finished upload session, which answers
    # with the stored object, so the write reports that it created it.
    assert _upload(connection, LARGEST_OUTPUT_BYTES) is True

    assert [(sent.method, sent.finished) for sent in connection.requests] == [
        ("POST", True),
        ("PUT", True),
        ("PUT", True),
    ]
    assert _every_upload_is_write_once(connection)


def _every_request_has_the_upload_timeout(
    connection: SimulatedStorageConnection,
) -> bool:
    return all(
        sent.timeout == UPLOAD_REQUEST_TIMEOUT_SECONDS for sent in connection.requests
    )


def test_upload_on_a_dead_connection_fails_within_the_longest_write_time(clock):
    # stage12_timeouts budgets a write of up to 8 MiB whose requests all stall
    # while sending at ARTIFACT_WRITE_SECONDS; the Modal timeouts rest on it.
    connection = SimulatedStorageConnection(
        clock, bytes_per_second=5_000_000, stalled_until=math.inf
    )

    with pytest.raises(RetryError):
        _upload(connection, UK_NATIONAL_OUTPUT_BYTES)

    assert clock.now <= ARTIFACT_WRITE_SECONDS
    assert len(connection.requests) == 4
    assert _every_request_has_the_upload_timeout(connection)


def test_resumable_upload_whose_file_requests_stall_fails_within_two_write_times(
    clock,
):
    # The request that opens the upload stalls three times and then succeeds;
    # every request sending the file stalls. Each gets the retry deadline, so
    # the write takes longer than one write time but no more than two.
    connection = SimulatedStorageConnection(
        clock,
        bytes_per_second=5_000_000,
        stalled_until=360.0,
        file_requests_stall=True,
    )

    with pytest.raises(RetryError):
        _upload(connection, LARGEST_OUTPUT_BYTES)

    assert ARTIFACT_WRITE_SECONDS < clock.now <= 2 * ARTIFACT_WRITE_SECONDS
    assert [sent.method for sent in connection.requests] == ["POST"] * 4 + ["PUT"] * 4
    assert _every_request_has_the_upload_timeout(connection)
