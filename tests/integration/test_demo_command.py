"""`countersign demo` is what the README shows a new reader, so its story must hold."""

from countersign.demo import run_demo


def test_demo_tells_the_story_it_promises() -> None:
    lines: list[str] = []
    assert run_demo(lines.append) == 0
    text = "\n".join(lines)
    for expected in (
        "Policy: allow. Refunded 45.00 USD.",
        "deny (OPEN_DISPUTE)",
        "Re-checked, then refunded 20,000 JPY.",
        "Refused: APPROVAL_USED",
        "Refunded 100.00 USD.\n  Proposed: refund 99.00 USD of",
        "Refused: APPROVAL_STALE",
        "deny (OBJECT_NOT_OWNED)",
        "(TAINTED_TICKET)",
        "chain intact: True",
        "chain intact: False",
    ):
        assert expected in text, expected
    assert text.count("Refunded") + text.count("refunded 20,000") == 3
