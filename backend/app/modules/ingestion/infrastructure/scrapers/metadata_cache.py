"""Short-lived, loop-local metadata cache. Never stores product prices."""

import asyncio
from copy import deepcopy
from time import monotonic
from weakref import WeakKeyDictionary

_states = WeakKeyDictionary()


async def cached_metadata(key: tuple, fetch, *, ttl: float = 120):
    loop = asyncio.get_running_loop()
    entries, pending = _states.setdefault(loop, ({}, {}))
    now = monotonic()
    if key in entries:
        expires, value = entries[key]
        if expires > now:
            return deepcopy(value)
        entries.pop(key, None)
    if key not in pending:

        async def load():
            value = await fetch()
            if len(entries) >= 64:
                entries.pop(next(iter(entries)))
            entries[key] = (monotonic() + ttl, deepcopy(value))
            return value

        task = loop.create_task(load())
        pending[key] = task

        def finished(completed):
            pending.pop(key, None)
            if not completed.cancelled():
                completed.exception()  # Retrieve failures even if all callers were cancelled.

        task.add_done_callback(finished)
    return deepcopy(await asyncio.shield(pending[key]))


def invalidate_metadata(prefix: tuple) -> None:
    state = _states.get(asyncio.get_running_loop())
    if state:
        entries, _ = state
        for key in list(entries):
            if key[: len(prefix)] == prefix:
                entries.pop(key, None)
