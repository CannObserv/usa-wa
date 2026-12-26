"""One request, two readings (#599, #760): a failure caught for a gate to read, then replayed."""

import pytest

from usa_wa_adapter_legislature.attempts import attempt, replay


async def test_an_answer_is_replayed_without_a_second_request() -> None:
    calls = []

    async def fetch() -> str:
        calls.append(1)
        return "wire"

    payload, failure = await attempt(fetch)
    assert (payload, failure) == ("wire", None)
    assert await replay(payload, failure)() == "wire"
    assert calls == [1]


async def test_a_failure_is_caught_then_raised_again_as_it_was() -> None:
    async def fetch() -> str:
        raise ConnectionError("timed out")

    payload, failure = await attempt(fetch)
    assert payload is None
    with pytest.raises(ConnectionError) as raised:
        await replay(payload, failure)()
    assert raised.value is failure
