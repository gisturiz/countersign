"""What LiveTransport puts on the wire, checked against a local stub. No network is used."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from countersign.config import StripeTestKey
from countersign.stripe_client.live import LiveTransport
from countersign.stripe_client.transport import HttpError
from tests.fakes import BODY, TEST_RESTRICTED


class Stub(HTTPServer):
    status = 200
    body: dict[str, Any] = {"id": "ch_1"}  # noqa: RUF012

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.seen: list[tuple[str, str, dict[str, str], dict[str, list[str]]]] = []


class Handler(BaseHTTPRequestHandler):
    server: Stub  # pyright: ignore[reportIncompatibleVariableOverride]

    def _reply(self) -> None:
        url = urlsplit(self.path)
        sent = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        headers = {name.lower(): value for name, value in self.headers.items()}
        self.server.seen.append((self.command, url.path, headers, parse_qs(sent or url.query)))
        data = json.dumps(self.server.body).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _reply

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def stub() -> Iterator[Stub]:
    with Stub() as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def live(stub: Stub) -> LiveTransport:
    key = StripeTestKey(TEST_RESTRICTED)
    return LiveTransport(key, api_base=f"http://127.0.0.1:{stub.server_port}")


def test_read(stub: Stub, live: LiveTransport) -> None:
    result = live.request("get", "/v1/payouts", {"limit": 2}, account="acct_1")
    assert result == {"id": "ch_1"}
    ((method, path, headers, params),) = stub.seen
    assert (method, path, params) == ("GET", "/v1/payouts", {"limit": ["2"]})
    assert headers["stripe-account"] == "acct_1"
    # Pinned by the SDK. If an upgrade changes it, read the changelog before updating this.
    assert headers["stripe-version"] == "2026-11-18.endive"
    assert TEST_RESTRICTED in headers["authorization"]


def test_write(stub: Stub, live: LiveTransport) -> None:
    body = {"amount": 5, "confirm": True, "metadata": {"a": "b"}, "types": ["card"]}
    live.request("post", "/v1/payment_intents", body, idempotency_key="key-1")
    ((method, _, headers, params),) = stub.seen
    assert method == "POST"
    assert headers["idempotency-key"] == "key-1"
    assert params == {
        "amount": ["5"],
        "confirm": ["true"],
        "metadata[a]": ["b"],
        "types[0]": ["card"],
    }


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 409, 429, 500, 503])
def test_errors_keep_codes_but_not_messages(stub: Stub, live: LiveTransport, status: int) -> None:
    stub.status = status
    stub.body = {
        "error": {
            "type": "invalid_request_error",
            "code": "some_code",
            "param": "some_field",
            "message": f"Key {TEST_RESTRICTED} for jane@example.com needs 'rak_charge_read'.",
        }
    }
    with pytest.raises(HttpError) as caught:
        live.request("get", "/v1/charges/ch_1")
    error = caught.value
    assert (error.status, error.code) == (status, "some_code")
    assert error.permission == "rak_charge_read"
    assert error.param == "some_field"
    assert BODY not in str(error)
    assert "jane" not in str(error)
    assert error.__suppress_context__
    assert len(stub.seen) == 1  # the SDK's own retries are off


def test_no_response_has_no_status(stub: Stub) -> None:
    port = stub.server_port
    stub.shutdown()
    stub.server_close()
    live = LiveTransport(StripeTestKey(TEST_RESTRICTED), api_base=f"http://127.0.0.1:{port}")
    with pytest.raises(HttpError) as caught:
        live.request("get", "/v1/charges/ch_1")
    assert caught.value.status is None
