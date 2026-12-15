"""Unit tests for settings coercion and env overrides (`platform/settings.py`).

Covers ``_coerce`` scalar conversion (bool/null/int/float/string plus the
edge spellings that must stay strings) and ``apply_env_overrides`` nesting,
including scalar-node replacement and non-mutation of the caller's config.
"""

from __future__ import annotations

import pytest

from jarvis_one.platform.settings import _coerce, apply_env_overrides, load_settings


# ── _coerce: parametrized scalar conversion ────────────────────────────────


@pytest.mark.parametrize(
    "raw",
    ["true", "True", "TRUE", " true ", "yes", "YES", "Yes", "on", "On", "ON"],
)
def test_coerce_true_spellings(raw):
    assert _coerce(raw) is True


@pytest.mark.parametrize(
    "raw",
    ["false", "False", "FALSE", " false ", "no", "NO", "No", "off", "Off", "OFF"],
)
def test_coerce_false_spellings(raw):
    assert _coerce(raw) is False


@pytest.mark.parametrize(
    "raw", ["null", "Null", "NULL", " null ", "none", "None", "NONE", "~", " ~ "]
)
def test_coerce_null_spellings(raw):
    assert _coerce(raw) is None


@pytest.mark.parametrize("raw", ["", "   ", "\t\n "])
def test_coerce_empty_stays_empty_string_not_none(raw):
    result = _coerce(raw)
    assert result == ""
    assert type(result) is str


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0", 0),
        ("42", 42),
        ("-7", -7),
        ("+8", 8),
        (" 9000 ", 9000),
        ("8000", 8000),
        ("-0", 0),
    ],
)
def test_coerce_ints(raw, expected):
    result = _coerce(raw)
    assert result == expected
    assert type(result) is int  # distinguishes 0/1 from False/True


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0.8", 0.8),
        ("-1.5", -1.5),
        (".25", 0.25),
        ("2.0", 2.0),
        ("1e3", 1000.0),
        (" 0.5 ", 0.5),
    ],
)
def test_coerce_floats(raw, expected):
    result = _coerce(raw)
    assert result == expected
    assert type(result) is float


@pytest.mark.parametrize(
    "raw",
    [
        "ollama",
        "local_gguf",
        "127.0.0.1",
        "http://localhost:11434",
        "s3cret-token_123",
        "12ab",
        "0x10",
        "y",
        "n",
        "truthy",
        # String passthrough is verbatim: surrounding spaces are preserved.
        " padded value ",
    ],
)
def test_coerce_strings_pass_through(raw):
    result = _coerce(raw)
    assert result == raw
    assert type(result) is str


@pytest.mark.parametrize(
    "raw",
    [
        # Python parses these as non-finite floats; in config they are
        # literal names/tokens, so they must stay strings.
        "nan",
        "NaN",
        "inf",
        "-inf",
        "+Infinity",
        "1e999",  # overflows float -> inf
        # Python int()/float() accept underscore grouping ("1_000" -> 1000);
        # identifiers with underscores must not silently become numbers.
        "1_000",
        "1_0.5",
    ],
)
def test_coerce_borderline_spellings_stay_strings(raw):
    result = _coerce(raw)
    assert result == raw
    assert type(result) is str


@pytest.mark.parametrize(
    "raw", [123, 1.5, True, False, None, ["a"], {"k": 1}]
)
def test_coerce_non_strings_pass_through_unchanged(raw):
    assert _coerce(raw) is raw


# ── apply_env_overrides ────────────────────────────────────────────────────


def test_auth_token_env_lands_at_gateway_auth_token():
    config = {"gateway": {"host": "127.0.0.1", "port": 8000}}
    result = apply_env_overrides(
        config, {"JARVIS__GATEWAY__AUTH_TOKEN": "s3cret-token_123"}
    )
    assert result["gateway"]["auth_token"] == "s3cret-token_123"
    assert result["gateway"]["host"] == "127.0.0.1"
    assert result["gateway"]["port"] == 8000


def test_nested_override_creates_intermediate_mappings():
    result = apply_env_overrides({}, {"JARVIS__A__B__C": "42"})
    assert result == {"a": {"b": {"c": 42}}}


def test_scalar_node_is_replaced_by_mapping():
    result = apply_env_overrides(
        {"gateway": "not-a-mapping"},
        {"JARVIS__GATEWAY__AUTH_TOKEN": "tok123"},
    )
    assert result == {"gateway": {"auth_token": "tok123"}}


def test_scalar_and_list_intermediate_nodes_are_replaced():
    result = apply_env_overrides(
        {"a": {"b": 5}, "items": [1, 2, 3]},
        {"JARVIS__A__B__C": "x", "JARVIS__ITEMS__KEY": "y"},
    )
    assert result["a"] == {"b": {"c": "x"}}
    assert result["items"] == {"key": "y"}


def test_leaf_values_are_coerced():
    result = apply_env_overrides(
        {"gateway": {"port": 8000, "debug": False, "ratio": 1.0, "name": "jarvis"}},
        {
            "JARVIS__GATEWAY__PORT": "9000",
            "JARVIS__GATEWAY__DEBUG": "yes",
            "JARVIS__GATEWAY__RATIO": "0.5",
            "JARVIS__GATEWAY__NAME": "ollama",
        },
    )
    gateway = result["gateway"]
    assert gateway["port"] == 9000 and type(gateway["port"]) is int
    assert gateway["debug"] is True
    assert gateway["ratio"] == 0.5 and type(gateway["ratio"]) is float
    assert gateway["name"] == "ollama"


def test_null_and_empty_overrides_set_leaf_without_dropping_key():
    result = apply_env_overrides(
        {"gateway": {"auth_token": "old", "token2": "old2"}},
        {"JARVIS__GATEWAY__AUTH_TOKEN": "", "JARVIS__GATEWAY__TOKEN2": "null"},
    )
    assert result["gateway"]["auth_token"] == ""
    assert "auth_token" in result["gateway"]
    assert result["gateway"]["token2"] is None
    assert "token2" in result["gateway"]


def test_keys_are_lowercased_and_unrelated_keys_ignored():
    config = {"gateway": {"port": 8000}}
    result = apply_env_overrides(
        config,
        {
            "JARVIS__GATEWAY__Port": "9001",
            "OTHER": "x",
            "JARVIS_GATEWAY_PORT": "1",  # single underscore: not the prefix
            "jarvis__gateway__port": "2",  # prefix is case-sensitive
            "JARVIS__": "3",  # no key parts
            "JARVIS____": "4",  # only empty parts
        },
    )
    assert result == {"gateway": {"port": 9001}}


def test_multiple_overrides_merge_into_same_section():
    result = apply_env_overrides(
        {"gateway": {"host": "127.0.0.1"}},
        {
            "JARVIS__GATEWAY__PORT": "9000",
            "JARVIS__GATEWAY__AUTH_TOKEN": "tok",
        },
    )
    assert result["gateway"] == {
        "host": "127.0.0.1",
        "port": 9000,
        "auth_token": "tok",
    }


def test_input_config_is_not_mutated():
    # Regression: a shallow `dict(config)` copy let overrides mutate the
    # caller's nested dicts in place.
    config = {"gateway": {"host": "127.0.0.1", "port": 8000}}
    result = apply_env_overrides(config, {"JARVIS__GATEWAY__PORT": "9000"})
    assert result["gateway"]["port"] == 9000
    assert config == {"gateway": {"host": "127.0.0.1", "port": 8000}}
    assert result["gateway"] is not config["gateway"]


def test_no_overrides_returns_independent_equal_copy():
    config = {"a": {"b": [1, 2]}}
    result = apply_env_overrides(config, {})
    assert result == config
    assert result is not config
    assert result["a"] is not config["a"]
    assert result["a"]["b"] is not config["a"]["b"]


def test_environ_defaults_to_os_environ(monkeypatch):
    monkeypatch.setenv("JARVIS__WIDGET__COUNT", "7")
    result = apply_env_overrides({})
    assert result["widget"] == {"count": 7}


# ── load_settings integration ──────────────────────────────────────────────


def test_load_settings_applies_env_over_existing_yaml(tmp_path):
    path = tmp_path / "jarvis.yaml"
    path.write_text(
        "gateway:\n  host: 127.0.0.1\n  port: 8000\n", encoding="utf-8"
    )
    settings = load_settings(
        path,
        environ={
            "JARVIS__GATEWAY__AUTH_TOKEN": "s3cret-token_123",
            "JARVIS__GATEWAY__PORT": "9001",
        },
    )
    assert settings["gateway"]["auth_token"] == "s3cret-token_123"
    assert settings["gateway"]["port"] == 9001
    assert settings["gateway"]["host"] == "127.0.0.1"


def test_load_settings_missing_file_starts_from_empty(tmp_path):
    settings = load_settings(
        tmp_path / "absent.yaml",
        environ={"JARVIS__GATEWAY__AUTH_TOKEN": "tok123"},
    )
    assert settings == {"gateway": {"auth_token": "tok123"}}
