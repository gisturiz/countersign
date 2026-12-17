from pathlib import Path

import pytest

from countersign.cli import main
from countersign.config import ConfigError, StripeTestKey, load_settings, load_stripe_key
from tests.fakes import BODY, LIVE_RESTRICTED, LIVE_SECRET, TEST_RESTRICTED, TEST_SECRET

BAD_KEYS = [
    "",
    LIVE_SECRET,
    LIVE_RESTRICTED,
    " " + LIVE_SECRET,
    "sk_" + "org_test_" + BODY,
    "pk_" + "test_" + BODY,
    "sk_" + "test_",
    TEST_SECRET + "\n",
    " " + TEST_SECRET,
    f'"{TEST_SECRET}"',
    TEST_SECRET.upper(),
    TEST_SECRET + " " + LIVE_SECRET,
    "hello",
]


@pytest.mark.parametrize("key", BAD_KEYS)
def test_unsafe_keys_refuse_to_start_without_leaking(
    key: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STRIPE_API_KEY", key)
    assert main(["check-config"]) == 2
    output = "".join(capsys.readouterr())
    assert "Refusing to start" in output
    assert BODY not in output
    assert BODY.upper() not in output


def test_missing_key_refuses_to_start() -> None:
    with pytest.raises(ConfigError, match="not set"):
        load_stripe_key({})


def test_live_key_error_says_so() -> None:
    with pytest.raises(ConfigError, match="LIVE"):
        StripeTestKey(LIVE_RESTRICTED)


@pytest.mark.parametrize(
    ("key", "kind"), [(TEST_RESTRICTED, "restricted"), (TEST_SECRET, "unrestricted")]
)
def test_test_keys_are_accepted_and_hidden(key: str, kind: str) -> None:
    loaded = load_stripe_key({"STRIPE_API_KEY": key})
    assert loaded.kind == kind
    assert loaded.reveal() == key
    assert BODY not in repr(loaded)
    assert BODY not in str(loaded)


def test_live_key_is_refused_even_for_the_fake() -> None:
    assert load_settings({}).model == "claude-opus-5-5"
    with pytest.raises(ConfigError, match="LIVE"):
        load_settings({"STRIPE_API_KEY": LIVE_SECRET})


def test_bad_policy_refuses_to_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text("version: 1\ninvariants: []\nrules: []\napprovals: {expiry_minutes: 240}\n")
    monkeypatch.setenv("STRIPE_API_KEY", TEST_RESTRICTED)
    monkeypatch.setenv("COUNTERSIGN_POLICY", str(policy))
    assert main(["check-config"]) == 2
    assert "missing invariants" in capsys.readouterr().err


def test_unrestricted_key_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STRIPE_API_KEY", TEST_SECRET)
    assert main(["check-config"]) == 0
    assert "Warning" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "", "unlimited", "1e9", "9999999999"])
def test_bad_limits_refuse_to_start(value: str) -> None:
    with pytest.raises(ConfigError, match="COUNTERSIGN_MAX_STEPS"):
        load_settings({"STRIPE_API_KEY": TEST_RESTRICTED, "COUNTERSIGN_MAX_STEPS": value})


def test_agent_refuses_to_start_if_it_can_see_the_seeding_key() -> None:
    with pytest.raises(ConfigError, match="STRIPE_SEED_KEY"):
        load_settings({"STRIPE_API_KEY": TEST_RESTRICTED, "STRIPE_SEED_KEY": TEST_SECRET})


def test_limits_can_be_set() -> None:
    settings = load_settings({"STRIPE_API_KEY": TEST_RESTRICTED, "COUNTERSIGN_MAX_STEPS": "3"})
    assert settings.limits.max_steps == 3
