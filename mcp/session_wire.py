"""A session's records on their way from the runner to the store: one
Pub/Sub message per thing the runner writes, signed with the session's own
secret. This is the Python half of the contract between the two sides
(the Go half is the runner's PubSubSink).

A message is its data (the body: exactly the bytes session.Dir writes for
the same thing) and its attributes:

    v         "1"
    kind      plan | record | hands | result | job
    session   the session id
    attempt   the delivery attempt of the plan message this run is playing,
              from 1: a run that died is played again by a later execution,
              and its messages carry a higher attempt
    started   the execution's start, unix ns: with attempt, orders runs
              (attempt first; started breaks a tie)
    plan_sha  sha256 of the plan's JSON (plan.json)
    table     record, hands: the table
    seq       record: the record's own count (TableRecord.Seq, from 1);
              hands: the chunk's number, from 0, contiguous per table;
              plan, result, job: "0"
    first     hands: the hand number of the chunk's first line
    lines     hands: how many lines the chunk holds
    hmac      hex HMAC-SHA256 keyed with the session's secret as its ASCII
              bytes (the 64 hex characters, not decoded) over DOMAIN, then each other attribute as
              "name=value\\n" in name order, then "\\n", then the body

A hands body is the gzip of the chunk's hand lines, each ending in "\\n".
"""

from __future__ import annotations

import hashlib
import hmac as _hmac
from collections.abc import Mapping

VERSION = "1"
KINDS = ("plan", "record", "hands", "result", "job")
DOMAIN = b"obgl-session-v1\n"


def mac(secret: str, attributes: Mapping[str, str], body: bytes) -> str:
    """The hmac attribute for these attributes (any hmac among them left
    out) and body, keyed with the secret's ASCII bytes as given (the runner's
    PubSubSink does the same). Raises ValueError on an empty or non-ASCII
    secret, or an attribute that cannot be signed."""
    if not secret or not secret.isascii():
        raise ValueError("a session secret is a non-empty ASCII string")
    m = _hmac.new(secret.encode("ascii"), DOMAIN, hashlib.sha256)
    for name in sorted(attributes):
        if name == "hmac":
            continue
        name_b, value_b = name.encode(), str(attributes[name]).encode()
        if b"=" in name_b or b"\n" in name_b or b"\n" in value_b:
            raise ValueError(f"attribute {name!r}: no '=' in a name, no newline in either")
        m.update(name_b + b"=" + value_b + b"\n")
    m.update(b"\n")
    m.update(body)
    return m.hexdigest()


def signed(secret: str, attributes: Mapping[str, str], body: bytes) -> dict[str, str]:
    """The attributes with their hmac added (a Python publisher's, and the tests')."""
    out = {k: str(v) for k, v in attributes.items() if k != "hmac"}
    out["hmac"] = mac(secret, out, body)
    return out


def verify(secret: str, attributes: Mapping[str, str], body: bytes) -> bool:
    """Whether the message's hmac is the one its secret gives."""
    given = attributes.get("hmac", "")
    try:
        want = mac(secret, attributes, body)
    except ValueError:
        return False
    return _hmac.compare_digest(given.encode(), want.encode())
