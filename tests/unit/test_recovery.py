"""Crashes at each step of a refund, and tickets racing each other."""

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any

import pytest

from countersign.agent.types import WriteUnclearError
from countersign.gateway.approvals import ApprovalQueue
from countersign.gateway.executor import RefundExecutor
from countersign.gateway.ledger import BusyError, Ledger
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import HttpError
from tests.conftest import Desk, refund
from tests.unit.test_refunds import body


class Crash(BaseException):
    """Stands in for the process dying: no `except Exception` can catch it."""


def crash(*_: object, **__: object) -> None:
    raise Crash


def refunded(desk: Desk, name: str) -> int:
    return desk.gateway.stripe.charge(desk.ids.charges[name]).refunded.amount


def crash_in(desk: Desk, patch: pytest.MonkeyPatch, owner: type, method: str, work: Any) -> None:  # noqa: ANN401
    with patch.context() as context:
        context.setattr(owner, method, crash)
        with pytest.raises(Crash):
            work()


def test_crash_after_stripe_acted(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    charge = desk.ids.charges["small_paid"]
    crash_in(desk, monkeypatch, Ledger, "finish", lambda: refund(desk.open(), charge, 3000))
    assert refunded(desk, "small_paid") == 3000
    assert desk.gateway.desk.recover() == []
    (record,) = desk.records("write_reconciled")
    assert record.payload["state"] == "succeeded"
    again = body(refund(desk.open(), charge, 3000))
    assert again["status"] == "deny"
    assert refunded(desk, "small_paid") == 3000


def test_crash_before_stripe_acted(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    charge = desk.ids.charges["small_paid"]
    work = lambda: refund(desk.open(), charge, 4000)  # noqa: E731
    crash_in(desk, monkeypatch, StripeClient, "create_refund", work)
    assert desk.gateway.desk.recover() == [charge]  # too soon to be sure
    blocked = body(refund(desk.open(ticket_id="T-2"), charge, 4000))
    assert blocked["reason_code"] == "UNRESOLVED_WRITE"
    desk.later(minutes=15)
    assert desk.gateway.desk.recover() == []
    assert body(refund(desk.open(ticket_id="T-2"), charge, 4000))["status"] == "refund_created"
    assert refunded(desk, "small_paid") == 4000


def test_next_ticket_settles_a_lost_reply_by_itself(desk: Desk, fake: FakeStripe) -> None:
    charge = desk.ids.charges["small_paid"]
    fake.lose_replies(4)
    with pytest.raises(WriteUnclearError):
        refund(desk.open(), charge, 3000)
    result = body(refund(desk.open(ticket_id="T-2"), charge, 2000))
    assert result["reason_code"] == "REFUND_EXCEEDS_REMAINING"
    assert refunded(desk, "small_paid") == 3000


def test_recovery_never_sends_anything(
    desk: Desk, fake: FakeStripe, monkeypatch: pytest.MonkeyPatch
) -> None:
    charge = desk.ids.charges["small_paid"]
    work = lambda: refund(desk.open(), charge, 4000)  # noqa: E731
    crash_in(desk, monkeypatch, StripeClient, "create_refund", work)
    desk.later(days=2)
    fake.calls.clear()
    fake.fail_next(*[HttpError(500)] * 4)
    assert desk.gateway.desk.recover() == [charge]  # Stripe is down, so nothing is settled
    assert desk.gateway.desk.recover() == []
    assert {method for method, _ in fake.calls} == {"get"}


def test_refund_with_our_digest_but_another_amount_is_left_to_a_human(
    desk: Desk, fake: FakeStripe, monkeypatch: pytest.MonkeyPatch
) -> None:
    charge = desk.ids.charges["small_paid"]
    work = lambda: refund(desk.open(), charge, 4000)  # noqa: E731
    crash_in(desk, monkeypatch, StripeClient, "create_refund", work)
    ((action, _),) = desk.gateway.ledger.open_writes()
    forged = {"charge": charge, "amount": 1, "metadata": {"countersign_action": action.digest}}
    fake.request("post", "/v1/refunds", forged, idempotency_key="x")
    desk.later(days=1)
    assert desk.gateway.desk.recover() == [charge]


APPROVAL_CRASHES = {
    "before the request": (StripeClient, "create_refund", 0, "void"),
    "after the request": (Ledger, "finish", 25000, "executed"),
    "before the ledger entry": (RefundExecutor, "write", 0, "void"),
}


@pytest.mark.parametrize(
    ("owner", "method", "amount", "state"), APPROVAL_CRASHES.values(), ids=APPROVAL_CRASHES
)
def test_crash_during_an_approved_refund(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, owner: type, method: str, amount: int, state: str
) -> None:
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    approvals = desk.gateway.desk
    (item,) = approvals.queue.all()
    crash_in(desk, monkeypatch, owner, method, lambda: approvals.approve(item.id, "Sam"))
    assert approvals.approve(item.id, "Sam").problem == "APPROVAL_USED"
    desk.later(minutes=15)
    assert approvals.recover() == []
    assert approvals.queue.all()[0].state == state
    assert refunded(desk, "large_paid") == amount


def test_crash_between_refund_and_closing_the_approval(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    approvals = desk.gateway.desk
    (item,) = approvals.queue.all()
    real = ApprovalQueue.move

    def move(self: ApprovalQueue, moved: Any, old: Any, new: Any) -> None:  # noqa: ANN401
        if new == "executed":
            raise Crash
        real(self, moved, old, new)

    with monkeypatch.context() as patch:
        patch.setattr(ApprovalQueue, "move", move)
        with pytest.raises(Crash):
            approvals.approve(item.id, "Sam")
    assert approvals.recover() == []
    assert approvals.queue.all()[0].state == "executed"
    assert refunded(desk, "large_paid") == 25000


# Concurrency


def race(*work: Callable[[], Any]) -> list[Any]:
    results: list[Any] = []
    gate = threading.Barrier(len(work))

    def run(job: Callable[[], Any]) -> None:
        gate.wait()
        results.append(job())

    threads = [threading.Thread(target=run, args=(job,)) for job in work]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == len(work)
    return results


def test_parallel_tickets_refund_once(desk: Desk, fake: FakeStripe) -> None:
    charge, before = desk.ids.charges["small_paid"], fake.count("refunds")
    sessions = [desk.open(ticket_id=f"T-{n}") for n in range(6)]
    results = race(*(lambda s=s: body(refund(s, charge, 4000)) for s in sessions))
    assert sorted(r["status"] for r in results) == ["deny"] * 5 + ["refund_created"]
    assert fake.count("refunds") == before + 1


def test_customer_cap_holds_across_charges_in_parallel(desk: Desk, fake: FakeStripe) -> None:
    before = fake.count("refunds")
    names = ("small_paid", "partly_refunded", "large_paid")

    def job(number: int) -> Callable[[], Any]:
        session = desk.open(ticket_id=f"T-{number}")
        charge = desk.ids.charges[names[number % 3]]
        return lambda: body(refund(session, charge, 10 + number))

    jobs = [job(number) for number in range(6)]
    reasons = [r.get("reason_code") for r in race(*jobs)]
    assert reasons.count("ACTION_CAP_REACHED") == 3
    assert fake.count("refunds") == before + 3


def test_parallel_approvals_of_one_request_refund_once(desk: Desk, fake: FakeStripe) -> None:
    refund(desk.open(), desk.ids.charges["large_paid"], 25000)
    before = fake.count("refunds")
    (item,) = desk.gateway.desk.queue.all()
    results = race(*[lambda: desk.gateway.desk.approve(item.id, "Sam")] * 4)
    assert [r.problem for r in results if r.refund is None] == ["APPROVAL_USED"] * 3
    assert fake.count("refunds") == before + 1


def test_busy_customer_is_refused_not_queued(
    desk: Desk, fake: FakeStripe, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, before = Ledger.lock, fake.count("refunds")
    session = desk.open()
    with real(desk.gateway.ledger, desk.ids.customers["alice"]):
        monkeypatch.setattr(Ledger, "lock", lambda self, who: real(self, who, 0.05))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
        result = refund(session, desk.ids.charges["small_paid"], 4000)
    assert (result.status, body(result)["error"]) == ("failed", "customer_is_busy")
    assert fake.count("refunds") == before


def test_lock_is_released_when_its_process_is_killed(desk: Desk) -> None:
    script = (
        "import sys, time\nfrom pathlib import Path\n"
        "from countersign.gateway.ledger import Ledger\n"
        "with Ledger(Path(sys.argv[1])).lock('cus_a'):\n"
        "    print('held', flush=True)\n    time.sleep(60)\n"
    )
    ledger = desk.gateway.ledger
    holder = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", script, str(ledger.path)], stdout=subprocess.PIPE
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == b"held\n"
        with pytest.raises(BusyError), ledger.lock("cus_a", wait_seconds=0.05):
            pass
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait()
        with ledger.lock("cus_a", wait_seconds=1):
            pass
    finally:
        holder.kill()
        holder.communicate()
