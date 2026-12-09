"""Who gets this conversation? Pure function (DECISIONS D5/D6/D8). The invariant it protects:
every decision names an accountable human or the supervisor queue — never nobody."""

from __future__ import annotations

from leads_agent.core.models import Alliance, Decision, Executive


def choose_handler(
    alliance: Alliance | None,
    execs: dict[str, Executive],
    loads: dict[str, int],
    *,
    unknown_code: bool = False,
    overflow_enabled: bool = True,
    hot: bool = False,
    blocked_statuses: tuple[str, ...] = ("paused", "ended"),
) -> Decision:
    """`loads[exec_id]` = open chats the executive holds right now.

    `hot` = a known customer continuing an existing relationship with their executive (Héctor, A15).
    That chat already exists on the executive's side, so it does not wait for a free slot.
    """
    if alliance is None:
        return Decision("supervisor", None, "unknown_code" if unknown_code else "unmatched")
    if alliance.status in blocked_statuses:
        return Decision("supervisor", None, f"alliance_{alliance.status}")

    owner = execs.get(alliance.owner_exec_id)
    if owner is not None and owner.active:
        if hot or loads.get(owner.exec_id, 0) < owner.max_concurrent_chats:
            return Decision("exec", owner.exec_id, "owner")
        # Owner is full: overflow to the least-loaded active colleague of the same market.
        if overflow_enabled:
            helper = _least_loaded(execs, loads, alliance.market, exclude=owner.exec_id)
            if helper:
                return Decision("exec", helper.exec_id, "overflow", overflowed=True)
        # Nobody has a slot: wait in the owner's FIFO. The owner stays the accountable human.
        return Decision("exec_waiting", owner.exec_id, "capacity")

    # The alliance owner left the company: any active colleague of the market takes it, else supervisor.
    helper = _least_loaded(execs, loads, alliance.market, exclude=None)
    if helper:
        return Decision("exec", helper.exec_id, "owner_inactive", overflowed=True)
    return Decision("supervisor", None, "no_active_executive")


def _least_loaded(
    execs: dict[str, Executive], loads: dict[str, int], market: str, exclude: str | None
) -> Executive | None:
    free = [
        e for e in execs.values()
        if e.active and e.market == market and e.exec_id != exclude
        and loads.get(e.exec_id, 0) < e.max_concurrent_chats
    ]
    # Least loaded first, exec_id as the deterministic tie-break (replay must be reproducible).
    return min(free, key=lambda e: (loads.get(e.exec_id, 0), e.exec_id), default=None)
