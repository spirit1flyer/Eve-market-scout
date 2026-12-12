"""Scanner order scope: the hub plus high-sec stations within N jumps.

"Hub Only" off = high-sec stations within NEARBY_MAX_JUMPS of the hub,
jumping through high-sec only, across region borders. Orders for systems
outside the hub's region come from those regions' books, fetched through the
normal order cache (ESI expiry honoured). With Hub Only on, no extra regions
are fetched and the scope stays inside the hub's own book.

If the star map isn't available (first run offline), falls back to the old
scope: every high-sec system in the hub's book.
"""

from typing import Callable, Optional

from core.config import get_hub_config, NEARBY_MAX_JUMPS
from core.item_filters import filter_expired_orders


async def scope_orders(
    client,
    hub_key: str,
    hub_orders: list[dict],
    include_nearby: bool,
    update: Optional[Callable[[str, int], None]] = None,
    pct: int = 20,
) -> tuple[list[dict], list[dict]]:
    """Return (all_orders, in_scope_orders) for one hub.

    all_orders = the hub's book plus any extra regions fetched.
    in_scope_orders = orders in high-sec systems within the jump radius
    (or, without a star map, every high-sec system in the hub's book).
    """
    from core import stargate_map

    cfg = get_hub_config(hub_key)
    origin = cfg.get("system_id")
    is_structure = cfg.get("type") == "structure"

    near = {}
    if origin and await stargate_map.ensure_map():
        near = stargate_map.systems_within(origin, NEARBY_MAX_JUMPS)

    if not near:
        print(f"[Scope] {hub_key}: no star map - falling back to high-sec in region")
        return hub_orders, await _region_highsec(client, hub_orders, cfg, update, pct)

    _fill_system_cache(client, near)

    all_orders = list(hub_orders)
    if include_nearby:
        fetched_regions = set() if is_structure else {cfg["region_id"]}
        extra_regions = sorted(
            {stargate_map.region_of(s) for s in near} - fetched_regions - {None}
        )
        for i, region_id in enumerate(extra_regions):
            if update:
                update(f"Fetching nearby region {i + 1}/{len(extra_regions)}...", pct)
            try:
                orders = await client.get_market_orders(region_id)
            except Exception as e:
                print(f"[Scope] {hub_key}: region {region_id} fetch failed ({e}); skipped")
                continue
            orders = filter_expired_orders(orders, context=f"scope:{hub_key}:{region_id}")
            kept = [o for o in orders if o.get("system_id") in near]
            print(f"[Scope] {hub_key}: region {region_id} -> {len(orders)} orders, "
                  f"{len(kept)} within {NEARBY_MAX_JUMPS} HS jumps")
            all_orders.extend(kept)

    in_scope = [o for o in all_orders if o.get("system_id") in near]
    print(f"[Scope] {hub_key}: {len(near)} HS systems within {NEARBY_MAX_JUMPS} jumps; "
          f"{len(in_scope)}/{len(all_orders)} orders in scope "
          f"(nearby regions {'fetched' if include_nearby else 'skipped - Hub Only'})")
    return all_orders, in_scope


def _fill_system_cache(client, system_ids) -> None:
    """Scanners read system names/security from client.system_cache, which the
    old ESI high-sec check used to fill. Fill it from the star map instead."""
    from core import stargate_map
    cache = client.system_cache
    for sid in system_ids:
        if sid not in cache:
            info = stargate_map.system_info(sid)
            if info:
                cache[sid] = info
    client.valid_systems.update(system_ids)


async def _region_highsec(client, orders, cfg, update, pct) -> list[dict]:
    """Old scope: high-sec systems in the hub's book (plus a structure's own system)."""
    if update:
        update("Checking system security...", pct)
    system_ids = list({o.get("system_id") for o in orders if o.get("system_id")})
    await client.build_valid_systems_cache(None, system_ids)
    valid = set(client.valid_systems)
    if cfg.get("type") == "structure" and cfg.get("system_id"):
        valid.add(cfg["system_id"])
    return [o for o in orders if o.get("system_id") in valid]
