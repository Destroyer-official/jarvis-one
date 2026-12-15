"""Tests for ScopePolicy.scan_arguments widening + host normalization.

Heuristic spec (string values under ANY key, not just target-like keys):
a whole string produces a ScopeDecision only when it confidently looks like
a host/URL target:

* ``scheme://host...`` with a valid scheme token (length >= 2) — any scheme,
  so ``ftp://evil.com`` is denied by the scheme allowlist in check_url;
* ``//host...`` scheme-relative URLs whose host part is IP/localhost/dotted;
* bare ``host[:port][/path][?query]`` where the host is a valid IPv4/IPv6
  literal, ``localhost``/``*.localhost``, or a dotted DNS name with valid
  labels and an alphabetic TLD of length >= 2. A purely bare ``name.<ext>``
  token whose final label is a common file extension (``report.pdf``) is
  treated as a filename unless a scheme/port/path disambiguates it.

No decision (benign, must not be flagged): prose with whitespace, e-mail
shaped values (``@`` without a scheme), file paths (leading ``/``/``.``/``~``,
drive letters, backslashes), single words, version/decimal numbers, and
values with characters outside DNS labels (``_`` etc.). Embedded bare hosts
in prose are likewise not extracted — only absolute http(s) URLs are, via
the pre-existing regex path. Target-like keys keep the looser check_text
path unchanged.
"""

from __future__ import annotations

import pytest

from jarvis_one.platform.security_scope import ScopePolicy


def make_policy(**overrides) -> ScopePolicy:
    payload = {
        "version": 1,
        "allowed_schemes": ["http", "https"],
        "allow_private_networks": True,
        "allowed_hosts": [
            "localhost",
            "127.0.0.1",
            "::1",
            "*.lab.example.test",
            "staging.example.com",
        ],
    }
    payload.update(overrides)
    return ScopePolicy.from_mapping(payload)


def hosts_and_scope(policy: ScopePolicy, args) -> list[tuple[str | None, bool]]:
    return [(d.host, d.in_scope) for d in policy.scan_arguments(args)]


# ── adversarial corpus: bare hosts/URLs under arbitrary keys ────────────────

# (arguments, expected_host, expected_in_scope)
ADVERSARIAL_CASES = [
    ({"callback": "evil.com"}, "evil.com", False),
    ({"callback": "evil.com:8443/hook"}, "evil.com", False),
    ({"callback_url": "https://evil.com/hook"}, "evil.com", False),
    ({"redirect_uri": "evil.com/login?next=/x"}, "evil.com", False),
    ({"next": "//evil.com/x"}, "evil.com", False),
    ({"next": "//user@evil.com/x"}, "evil.com", False),
    ({"cb": "https://user:pass@evil.com:8080/x"}, "evil.com", False),
    ({"cb": "ftp://evil.com/x"}, "evil.com", False),
    ({"ref": "10.0.0.5:8080"}, "10.0.0.5", False),
    ({"ref": "192.168.1.1"}, "192.168.1.1", False),
    ({"cb": "[2001:db8::1]:8443/path"}, "2001:db8::1", False),
    ({"cb": "2001:db8::1"}, "2001:db8::1", False),
    ({"cb": "sub.evil.example.com"}, "sub.evil.example.com", False),
    ({"cb": "metadata.google.internal"}, "metadata.google.internal", False),
    ({"cb": "EVIL.COM."}, "evil.com", False),
    ({"cb": "evil.pdf:8443"}, "evil.pdf", False),  # port disambiguates filename shape
    ({"cb": "evil.sh/path"}, "evil.sh", False),  # path disambiguates filename shape
    ({"a": {"b": {"c": "evil.org"}}}, "evil.org", False),
    ({"headers": {"Host": "evil.com"}}, "evil.com", False),
    # in-scope bare values still produce (allowing) decisions
    ({"callback": "staging.example.com"}, "staging.example.com", True),
    ({"cb": "Staging.Example.Com."}, "staging.example.com", True),
    ({"cb": "localhost:3000"}, "localhost", True),
    ({"cb": "[::1]:9000/x"}, "::1", True),
    ({"cb": "::1"}, "::1", True),
    ({"cb": "app.lab.example.test"}, "app.lab.example.test", True),
    ({"cb": "lab.example.test"}, "lab.example.test", False),  # wildcard apex denied
]


@pytest.mark.parametrize("args,host,in_scope", ADVERSARIAL_CASES)
def test_scan_flags_bare_host_under_any_key(args, host, in_scope):
    policy = make_policy()
    decisions = policy.scan_arguments(args)
    assert (host, in_scope) in hosts_and_scope(policy, args)
    assert any(d.host == host and d.in_scope is in_scope for d in decisions)


def test_scan_flags_bare_hosts_in_lists_under_any_key():
    policy = make_policy()
    args = {"callbacks": ["staging.example.com", "evil.com", "hello world"]}
    found = dict(hosts_and_scope(policy, args))
    assert found == {"staging.example.com": True, "evil.com": False}


def test_scan_top_level_string_and_dedupe():
    policy = make_policy()
    assert hosts_and_scope(policy, "evil.com") == [("evil.com", False)]
    # Same target via a target key and an arbitrary key dedupes to one decision.
    args = {"url": "https://evil.com/a", "callback": "evil.com"}
    assert hosts_and_scope(policy, args) == [("evil.com", False)]


def test_scan_target_key_matching_strips_key_whitespace():
    policy = make_policy()
    assert ("evil.com", False) in hosts_and_scope(policy, {" URL ": "evil.com"})


def test_scan_embedded_url_in_prose_still_flagged():
    policy = make_policy()
    args = {"notes": "see https://staging.example.com/a and https://evil.example.com/b"}
    found = dict(hosts_and_scope(policy, args))
    assert found == {"staging.example.com": True, "evil.example.com": False}


def test_scan_handles_cyclic_payloads():
    policy = make_policy()
    payload: dict = {"callback": "evil.com"}
    payload["self"] = payload
    assert ("evil.com", False) in hosts_and_scope(policy, payload)


# ── benign corpus: must produce NO decision ─────────────────────────────────

BENIGN_VALUES = [
    "hello world",
    "hello",
    "just some prose about evil.com things",  # bare host embedded in prose
    "alice@example.com",
    "user+tag@sub.example.co.uk",
    "mailto:alice@example.com",
    "/usr/local/bin/tool",
    "/tmp/report.pdf",
    r"C:\Users\alice\report.pdf",
    "data/output.json",
    "./config.yaml",
    "../etc/hosts",
    "~/notes.txt",
    "report.pdf",  # bare filename shape (common extension, no port/path)
    "archive.tar.gz",
    "config.yaml",
    "script.py",
    "notes.md",
    "my_report_final.docx",  # underscore is not a DNS label char
    "v1.2.3",
    "1.2.3",
    "3.14159",
    "release.2024",
    "--verbose",
    "key:value",
    "12:30:45",  # time, not an IPv6 literal
    "aa:bb:cc:dd:ee:ff",  # MAC address, not an IPv6 literal
    "singlelabel",
    "my-host",
    ".evil.com",  # leading dot: cookie-domain/path shape, not a bare host value
    "//intranet/share",  # single-label host in scheme-relative form
    "a=b.com",
    "evil..com",  # malformed (empty label)
]


@pytest.mark.parametrize("value", BENIGN_VALUES)
def test_scan_benign_values_not_flagged(value):
    policy = make_policy()
    assert policy.scan_arguments({"k": value}) == []


def test_scan_benign_non_string_values_not_flagged():
    policy = make_policy()
    assert policy.scan_arguments({"count": 42, "flag": True, "x": None, "n": 1.5}) == []


def test_scan_dict_keys_are_not_targets():
    policy = make_policy()
    assert policy.scan_arguments({"evil.com": "hello"}) == []


# ── IP / port / bracket normalization branches ──────────────────────────────


def test_check_host_normalizes_ports_brackets_case_and_trailing_dot():
    policy = make_policy()
    assert policy.check_host("localhost:8080").in_scope
    assert policy.check_host("LOCALHOST.").in_scope
    assert policy.check_host("127.0.0.1:8080").in_scope
    bracketed = policy.check_host("[::1]")
    assert bracketed.in_scope and bracketed.host == "::1"
    assert policy.check_host("[::1]:9000").host == "::1"
    assert policy.check_host("::1").in_scope
    assert policy.check_host("staging.example.com.:443").in_scope
    denied = policy.check_host("evil.com:8080")
    assert not denied.in_scope and denied.host == "evil.com"
    # Trailing junk after a bracketed literal must not become the literal.
    assert not policy.check_host("[::1]junk").in_scope
    # Non-numeric port is not stripped, so it cannot match an allowed host.
    assert not policy.check_host("localhost:abc").in_scope


def test_check_url_ipv6_port_userinfo_and_malformed():
    policy = make_policy()
    v6 = policy.check_url("https://[::1]:9000/x")
    assert v6.in_scope and v6.host == "::1" and v6.scheme == "https"
    userinfo = policy.check_url("http://user:pass@127.0.0.1:8000/admin")
    assert userinfo.in_scope and userinfo.host == "127.0.0.1"
    assert not policy.check_url("https://evil.com.:8443/").in_scope
    assert not policy.check_url("ftp://staging.example.com/").in_scope
    malformed = policy.check_url("https://[::1")
    assert not malformed.in_scope and "malformed" in malformed.reason


def test_allowlist_entries_normalized_on_load():
    policy = ScopePolicy.from_mapping(
        {
            "allowed_hosts": [
                "LOCALHOST:3000",
                "[::1]:9000",
                "*.Lab.Example.Test.:8443",
                "Staging.Example.Com.",
            ],
            "allowed_schemes": ["http", "https"],
        }
    )
    assert policy.check_host("localhost").in_scope
    assert policy.check_host("::1").in_scope
    assert policy.check_host("app.lab.example.test").in_scope
    assert not policy.check_host("lab.example.test").in_scope
    assert policy.check_host("staging.example.com").in_scope


def test_private_network_gate_covers_ipv6_and_v4_literals():
    policy = make_policy(
        allow_private_networks=False,
        allowed_hosts=["::1", "10.0.0.5", "8.8.8.8", "localhost"],
    )
    assert not policy.check_host("[::1]:9000").in_scope
    assert not policy.check_host("10.0.0.5").in_scope
    assert not policy.check_host("localhost").in_scope
    assert policy.check_host("8.8.8.8").in_scope
