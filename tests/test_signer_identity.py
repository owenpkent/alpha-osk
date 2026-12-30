"""Recognising a renewed certificate by the company it was issued to.

``OUR_SUBJECT`` and ``OUR_POLICIES`` are copied from the certificate that
signed the released 2.0.0 build, so the rule is tested against what a CA
really wrote and not against a name assembled here. Both are public: they are
in every signed file.
"""

from __future__ import annotations

import base64

import pytest

from src.signer_identity import is_company_ev_certificate

OUR_SUBJECT = base64.b64decode(
    "MIGzMRAwDgYDVQQFEwc3NDY0NjQ5MRMwEQYLKwYBBAGCNzwCAQMTAlVTMRkwFwYLKwYBBAGCNzwC"
    "AQITCERlbGF3YXJlMR0wGwYDVQQPExRQcml2YXRlIE9yZ2FuaXphdGlvbjELMAkGA1UEBhMCVVMx"
    "ETAPBgNVBAgMCENvbG9yYWRvMRcwFQYDVQQKDA5PSyBTdHVkaW8gSW5jLjEXMBUGA1UEAwwOT0sg"
    "U3R1ZGlvIEluYy4="
)
OUR_POLICIES = base64.b64decode(
    "MEAwNQYMKwYBBAGyMQECAQYBMCUwIwYIKwYBBQUHAgEWF2h0dHBzOi8vc2VjdGlnby5jb20vQ1BTMAcGBWeBDAED"
)
EV_OID = bytes.fromhex("67810c0103")
OV_OID = bytes.fromhex("67810c0104")  # 2.23.140.1.4, organisation validated


def _item(tag: int, content: bytes) -> bytes:
    assert len(content) < 128
    return bytes([tag, len(content)]) + content


def _subject(*fields: tuple[str, str]) -> bytes:
    rdns = b"".join(
        _item(0x31, _item(0x30, _item(0x06, bytes.fromhex(oid)) + _item(0x0C, value.encode())))
        for oid, value in fields
    )
    return b"\x30\x81" + bytes([len(rdns)]) + rdns


CN, ORG, NUMBER = "550403", "55040a", "550405"
STATE, COUNTRY = "2b0601040182373c020102", "2b0601040182373c020103"


def _ours(**changes: str) -> bytes:
    values = {"cn": "OK Studio Inc.", "number": "7464649", "state": "Delaware", "country": "US"}
    values.update(changes)
    return _subject(
        (CN, values["cn"]),
        (NUMBER, values["number"]),
        (STATE, values["state"]),
        (COUNTRY, values["country"]),
    )


def test_the_certificate_in_use_is_recognised() -> None:
    assert is_company_ev_certificate(OUR_SUBJECT, OUR_POLICIES)


@pytest.mark.parametrize("name", ["OK Studio Inc.", "OK Studio, Inc.", "OK STUDIO INC"])
def test_a_ca_may_punctuate_the_name_differently(name: str) -> None:
    assert is_company_ev_certificate(_ours(cn=name), OUR_POLICIES)


@pytest.mark.parametrize(
    "changes",
    [
        {"cn": "OK Studios Inc."},
        {"cn": ""},
        {"number": "74646490"},
        {"number": ""},
        {"state": "Colorado"},
        {"country": "CA"},
    ],
)
def test_any_other_company_is_refused(changes: dict[str, str]) -> None:
    assert not is_company_ev_certificate(_ours(**changes), OUR_POLICIES)


def test_a_field_cannot_be_smuggled_inside_another() -> None:
    """The printed form of this subject contains every field we look for."""
    subject = _subject(
        (CN, "OK Studio Inc."),
        (ORG, "x, SERIALNUMBER=7464649"),
        (STATE, "Delaware"),
        (COUNTRY, "US"),
    )
    assert not is_company_ev_certificate(subject, OUR_POLICIES)


def test_a_repeated_field_is_refused() -> None:
    subject = _subject(
        (CN, "OK Studio Inc."),
        (NUMBER, "1"),
        (NUMBER, "7464649"),
        (STATE, "Delaware"),
        (COUNTRY, "US"),
    )
    assert not is_company_ev_certificate(subject, OUR_POLICIES)


def test_a_field_we_do_not_read_may_repeat() -> None:
    """Certificates with several street address lines exist. The build that
    first ships this rule can never be given another one, so only the four
    fields that say which company this is may refuse a certificate."""
    street = "550409"  # 2.5.4.9, streetAddress
    subject = _subject(
        (CN, "OK Studio Inc."),
        (NUMBER, "7464649"),
        (STATE, "Delaware"),
        (COUNTRY, "US"),
        (street, "Suite 1"),
        (street, "1 Main St"),
    )
    assert is_company_ev_certificate(subject, OUR_POLICIES)


def test_a_field_we_do_not_read_may_be_in_any_encoding() -> None:
    """An organisation name as a BMPString that is not even valid text."""
    odd = _item(0x31, _item(0x30, _item(0x06, bytes.fromhex(ORG)) + _item(0x1E, b"\xd8\x00")))
    body = _ours()[3:] + odd
    subject = b"\x30\x81" + bytes([len(body)]) + body
    assert is_company_ev_certificate(subject, OUR_POLICIES)


@pytest.mark.parametrize("field", [CN, NUMBER, STATE, COUNTRY])
def test_each_field_we_read_is_refused_when_repeated(field: str) -> None:
    values = {CN: "OK Studio Inc.", NUMBER: "7464649", STATE: "Delaware", COUNTRY: "US"}
    pairs = list(values.items()) + [(field, values[field])]
    assert not is_company_ev_certificate(_subject(*pairs), OUR_POLICIES)


def test_without_the_ev_policy_the_company_fields_prove_nothing() -> None:
    assert not is_company_ev_certificate(OUR_SUBJECT, OUR_POLICIES.replace(EV_OID, OV_OID))
    assert not is_company_ev_certificate(OUR_SUBJECT, b"")


def test_every_truncation_is_refused_without_raising() -> None:
    for end in range(len(OUR_SUBJECT)):
        assert not is_company_ev_certificate(OUR_SUBJECT[:end], OUR_POLICIES)
    for end in range(len(OUR_POLICIES)):
        assert not is_company_ev_certificate(OUR_SUBJECT, OUR_POLICIES[:end])
