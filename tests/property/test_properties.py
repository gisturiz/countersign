import tempfile
from pathlib import Path

from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import JsonValue

from countersign.audit.log import AuditLog, verify
from countersign.domain.money import TWO_DECIMAL, WHOLE_UNITS_ONLY, ZERO_DECIMAL, Money

cents = st.integers(min_value=0, max_value=10**12)
currencies = st.sampled_from(sorted((ZERO_DECIMAL | TWO_DECIMAL) - WHOLE_UNITS_ONLY))
json_values: st.SearchStrategy[JsonValue] = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(), inner, max_size=3),
    max_leaves=8,
)


@given(a=cents, b=cents, currency=currencies)
def test_money_round_trips(a: int, b: int, currency: str) -> None:
    x, y = Money(amount=a, currency=currency), Money(amount=b, currency=currency)
    assert (x + y) - y == x


@settings(max_examples=50, deadline=None)
@given(
    payloads=st.lists(st.dictionaries(st.text(), json_values, max_size=3), min_size=1, max_size=4),
    data=st.data(),
)
def test_any_changed_byte_is_detected(
    payloads: list[dict[str, JsonValue]], data: st.DataObject
) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "audit.jsonl"
        log = AuditLog(path)
        for payload in payloads:
            log.append("tool_result", "T-1", payload)
        assert verify(path).ok
        content = bytearray(path.read_bytes())
        index = data.draw(st.integers(0, len(content) - 1))
        value = data.draw(st.integers(0, 255))
        assume(content[index] != value)
        content[index] = value
        path.write_bytes(content)
        assert not verify(path).ok
