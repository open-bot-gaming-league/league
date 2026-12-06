"""feedback.py: what is filed, the caps and the rates."""

import pytest

import feedback
from feedback import (ACCOUNT_RATE, ADDRESS_RATE, ANONYMOUS_RATE, FEEDBACK_MAX, KIND, PAGE_MAX, RATE_KIND, WINDOW,
                      Feedback, Refused, client_address)
from oauth.store import FileStore, MemoryStore


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    return MemoryStore() if request.param == "memory" else FileStore(str(tmp_path / "store.json"))


def filed(store):
    return dict(store._data[KIND])


@pytest.mark.asyncio
async def test_feedback_is_filed_with_its_page_and_account_or_none(store):
    fb = Feedback(store, Clock())
    a = await fb.send("the slider is fiddly", "https://x/table/ring/", "github:1", "1.2.3.4")
    b = await fb.send("hello", "https://x/docs/", None, "1.2.3.4")
    assert filed(store) == {a: {"text": "the slider is fiddly", "page": "https://x/table/ring/", "account": "github:1", "at": 1000.0},
                            b: {"text": "hello", "page": "https://x/docs/", "account": None, "at": 1000.0}}
    assert len(a) == 32 and a != b


@pytest.mark.asyncio
async def test_empty_or_too_long_text_is_refused_and_files_nothing(store):
    fb = Feedback(store, Clock())
    for text, status in (("", 400), ("  \n ", 400), (None, 400), (["x"], 400), ("x" * (FEEDBACK_MAX + 1), 413)):
        with pytest.raises(Refused) as e:
            await fb.send(text, "p", "github:1", None)
        assert e.value.status == status, text
    assert filed(store) == {} and store._data[RATE_KIND] == {}  # a refused send counts against no rate
    await fb.send("x" * FEEDBACK_MAX, 7, "github:1", None)  # the cap itself is fine; a page that is not text is ""
    await fb.send("y", "p" * (PAGE_MAX + 50), "github:1", None)
    assert sorted(len(r["page"]) for r in filed(store).values()) == [0, PAGE_MAX]


@pytest.mark.asyncio
async def test_an_account_sends_its_rate_an_hour(store):
    clock = Clock()
    fb = Feedback(store, clock)
    for _ in range(ACCOUNT_RATE):
        await fb.send("x", "p", "github:1", "1.2.3.4")
    clock.t += 600
    with pytest.raises(Refused) as e:
        await fb.send("x", "p", "github:1", "1.2.3.4")
    assert e.value.status == 429 and e.value.retry_after == WINDOW - 600
    await fb.send("another account", "p", "github:2", "1.2.3.4")  # its own rate; the address is not counted
    assert len(filed(store)) == ACCOUNT_RATE + 1
    clock.t = 1000.0 + WINDOW  # the next hour
    await fb.send("x", "p", "github:1", "1.2.3.4")
    assert store._data[RATE_KIND]["account:github:1"] == {"start": clock.t, "n": 1, "expires_at": clock.t + WINDOW}


@pytest.mark.asyncio
async def test_without_an_account_an_address_and_everyone_together_have_stricter_rates(store):
    clock = Clock()
    fb = Feedback(store, clock)
    for _ in range(ADDRESS_RATE):
        await fb.send("x", "p", None, "1.2.3.4")
    with pytest.raises(Refused) as e:
        await fb.send("x", "p", None, "1.2.3.4")
    assert e.value.status == 429
    assert ADDRESS_RATE < ACCOUNT_RATE
    # Another address goes on, until everyone without an account has sent ANONYMOUS_RATE.
    for i in range(ANONYMOUS_RATE - ADDRESS_RATE):
        await fb.send("x", "p", None, f"10.0.0.{i}")
    with pytest.raises(Refused):
        await fb.send("x", "p", None, "10.9.9.9")
    await fb.send("signed in", "p", "github:1", "10.9.9.9")  # an account is not anonymous
    assert len(filed(store)) == ANONYMOUS_RATE + 1
    # The address is kept only as its hash, and its rate record expires with its hour.
    keys = [k for k in store._data[RATE_KIND] if k.startswith("ip:")]
    assert all("1.2.3.4" not in k and len(k) == 3 + 64 for k in keys)
    assert all(r["expires_at"] == r["start"] + WINDOW for r in store._data[RATE_KIND].values())


def test_the_address_is_the_last_forwarded_one_else_the_peer():
    assert client_address({"x-forwarded-for": "6.6.6.6, 1.2.3.4"}, "10.0.0.1") == "1.2.3.4"  # the first is the client's say
    assert client_address({"x-forwarded-for": " 1.2.3.4 "}, "10.0.0.1") == "1.2.3.4"
    assert client_address({}, "10.0.0.1") == "10.0.0.1"
    assert client_address({"x-forwarded-for": " , "}, None) is None
    assert feedback.FEEDBACK_MAX == 4000
