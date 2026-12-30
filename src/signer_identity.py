"""Is this code-signing certificate one of ours, after a renewal?

``src/updater.py`` pins the thumbprint of the certificate in use. A renewed
certificate has a new thumbprint, so a build that knew only the thumbprint
would refuse every update signed after the renewal, on every machine, for
good. What survives a renewal is who the certificate was issued to: an EV
certificate names the company's registration number and the state it is
registered in, and a public CA has to check both before issuing one.

The fields are read out of the certificate's own DER, not the text Windows
prints for it. That text renders these two fields as raw OID numbers, which
a future Windows is free to change, and it would need a quote-aware parser to
stop a value containing a comma from posing as another field.

Everything here fails closed: malformed or unexpected input is not us.
"""

from __future__ import annotations

# DER-encoded object identifiers (the content bytes, without tag and length).
_OID_COMMON_NAME = bytes.fromhex("550403")  # 2.5.4.3
_OID_SERIAL_NUMBER = bytes.fromhex("550405")  # 2.5.4.5
_OID_JURISDICTION_STATE = bytes.fromhex("2b0601040182373c020102")  # 1.3.6.1.4.1.311.60.2.1.2
_OID_JURISDICTION_COUNTRY = bytes.fromhex("2b0601040182373c020103")  # 1.3.6.1.4.1.311.60.2.1.3
# CA/Browser Forum: "issued under the EV code signing rules" (2.23.140.1.3).
# Without it the registration fields are only something the CA was told.
_OID_EV_CODE_SIGNING = bytes.fromhex("67810c0103")

_TAG_OID = 0x06
_TAG_SEQUENCE = 0x30
_TAG_SET = 0x31
_STRING_TAGS = {0x0C: "utf-8", 0x13: "ascii", 0x16: "ascii"}

# OK Studio Inc., as registered in Delaware. The number is the company's, not
# the certificate's, so it is the same on every EV certificate it is issued.
_COMPANY_NAME = "okstudioinc"
_REGISTRATION_NUMBER = "7464649"
_REGISTRATION_STATE = "delaware"
_REGISTRATION_COUNTRY = "us"

# The only subject fields that are read.  Nothing else in a subject can make
# a certificate "not us": a CA is free to add, repeat or encode the rest as
# it likes (several street address lines, for one), and the release that
# first carries this rule can never be taught a different one for the
# certificate it has to accept.
_COMPARED_FIELDS = frozenset(
    {_OID_COMMON_NAME, _OID_SERIAL_NUMBER, _OID_JURISDICTION_STATE, _OID_JURISDICTION_COUNTRY}
)


def _der_items(data: bytes) -> list[tuple[int, bytes]]:
    """Split *data* into its (tag, content) items, or raise ValueError."""
    items: list[tuple[int, bytes]] = []
    pos = 0
    while pos < len(data):
        if pos + 2 > len(data):
            raise ValueError("truncated DER header")
        tag, length = data[pos], data[pos + 1]
        pos += 2
        if length & 0x80:
            size = length & 0x7F
            if not 1 <= size <= 3 or pos + size > len(data):
                raise ValueError("unsupported DER length")
            length = int.from_bytes(data[pos : pos + size], "big")
            pos += size
        if pos + length > len(data):
            raise ValueError("truncated DER content")
        items.append((tag, data[pos : pos + length]))
        pos += length
    return items


def _sole_content(data: bytes, tag: int) -> bytes:
    """The content of *data*, which must be exactly one item of type *tag*."""
    items = _der_items(data)
    if len(items) != 1 or items[0][0] != tag:
        raise ValueError("unexpected DER structure")
    return items[0][1]


def _subject_fields(subject: bytes) -> dict[bytes, str]:
    """Map each compared field OID in a DER subject name to its text."""
    fields: dict[bytes, str] = {}
    for set_tag, rdn in _der_items(_sole_content(subject, _TAG_SEQUENCE)):
        if set_tag != _TAG_SET:
            raise ValueError("unexpected DER structure")
        for seq_tag, attribute in _der_items(rdn):
            parts = _der_items(attribute)
            if seq_tag != _TAG_SEQUENCE or len(parts) != 2 or parts[0][0] != _TAG_OID:
                raise ValueError("unexpected DER structure")
            oid, (value_tag, value) = parts[0][1], parts[1]
            if oid not in _COMPARED_FIELDS:
                continue
            if oid in fields:
                # Two answers to "which company is this" is not an answer.
                raise ValueError("repeated subject field")
            encoding = _STRING_TAGS.get(value_tag)
            fields[oid] = value.decode(encoding) if encoding else ""
    return fields


def _policy_oids(policies: bytes) -> set[bytes]:
    """The policy OIDs in a DER certificate policies extension."""
    oids: set[bytes] = set()
    for tag, info in _der_items(_sole_content(policies, _TAG_SEQUENCE)):
        parts = _der_items(info)
        if tag != _TAG_SEQUENCE or not parts or parts[0][0] != _TAG_OID:
            raise ValueError("unexpected DER structure")
        oids.add(parts[0][1])
    return oids


def is_company_ev_certificate(subject: bytes, policies: bytes) -> bool:
    """True if a certificate is an EV code-signing one issued to OK Studio Inc.

    *subject* and *policies* are the raw DER of the certificate's subject name
    and certificate policies extension. This says nothing about whether the
    signature is valid or the issuer trusted: the caller checks both.
    """
    try:
        fields = _subject_fields(subject)
        is_ev = _OID_EV_CODE_SIGNING in _policy_oids(policies)
    except (ValueError, UnicodeDecodeError):
        return False
    # Letters and digits only, because CAs differ on the punctuation of a
    # company name ("OK Studio, Inc."), and a comma must not strand everyone.
    name = "".join(ch for ch in fields.get(_OID_COMMON_NAME, "").casefold() if ch.isalnum())
    return (
        is_ev
        and name == _COMPANY_NAME
        and fields.get(_OID_SERIAL_NUMBER, "").strip() == _REGISTRATION_NUMBER
        and fields.get(_OID_JURISDICTION_STATE, "").strip().casefold() == _REGISTRATION_STATE
        and fields.get(_OID_JURISDICTION_COUNTRY, "").strip().casefold() == _REGISTRATION_COUNTRY
    )
