"""The approval commands, with the live gateway swapped for one over the fake."""

from collections.abc import Callable

import pytest

from countersign import cli
from countersign.gateway.gateway import ToolGateway
from countersign.stripe_client.fake import FakeStripe
from tests.conftest import Desk, refund
from tests.fakes import TEST_RESTRICTED

type Run = Callable[..., tuple[int, str]]


@pytest.fixture
def run(desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Run:
    def gateway(*_: object) -> ToolGateway:
        return desk.gateway

    monkeypatch.setattr(cli, "live_gateway", gateway)
    monkeypatch.setenv("STRIPE_API_KEY", TEST_RESTRICTED)
    monkeypatch.setenv("COUNTERSIGN_LEDGER", str(desk.folder / "ledger.sqlite"))

    def call(*argv: str) -> tuple[int, str]:
        code = cli.main(argv)
        return code, "".join(capsys.readouterr())

    return call


def test_list_approve_and_replay(run: Run, desk: Desk) -> None:
    assert run("approvals", "list") == (0, "Nothing is waiting for approval.\n")
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    (item,) = desk.gateway.desk.queue.all()
    _, listed = run("approvals", "list")
    assert item.id in listed
    assert "250.00 USD" in listed
    code, output = run("approvals", "approve", item.id, "--by", "Sam")
    assert code == 0
    assert "Refunded 250.00 USD" in output
    code, output = run("approvals", "approve", item.id, "--by", "Sam")
    assert code == 1
    assert "APPROVAL_USED" in output
    assert "executed" in run("approvals", "list", "--all")[1]


def test_reject(run: Run, desk: Desk) -> None:
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    (item,) = desk.gateway.desk.queue.all()
    assert run("approvals", "reject", item.id, "--by", "Sam")[0] == 0
    assert run("approvals", "list") == (0, "Nothing is waiting for approval.\n")


def test_unclear_then_recover(run: Run, desk: Desk, fake: FakeStripe) -> None:
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    (item,) = desk.gateway.desk.queue.all()
    fake.lose_replies(4)
    code, output = run("approvals", "approve", item.id, "--by", "Sam")
    assert code == 1
    assert "UNCLEAR" in output
    assert run("recover") == (0, "Nothing is unfinished.\n")
    assert "executed" in run("approvals", "list", "--all")[1]


def test_approver_must_be_named(run: Run) -> None:
    with pytest.raises(SystemExit):
        run("approvals", "approve", "apr_1")
    with pytest.raises(SystemExit):
        run("approvals", "approve", "apr_1", "--by", "x\nforged")
