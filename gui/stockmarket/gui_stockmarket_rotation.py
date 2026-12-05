"""Weekly Stock Market profile rotation (plan D2a, agreed 2026-12-05).

Each Stock Market hub rebuilds its profiles every 7 days, one hub per day.

- The check runs once per app launch, after the cold-start loader finishes.
  No timers.
- Overdue hubs (app was closed) rebuild one after another in that run,
  most overdue first.
- A manual Reset Profiles (or a percentile change rebuild) moves the hub
  to the back of the rotation: due the day after every other hub.
- Builds run in the background with no overlay. Old profiles stay readable
  until the new set swaps in (extract_all_from_db(replace_region=True)),
  then any panel already on screen refreshes.
- Off switch: StockMarketSettings.profile_rotation_enabled.

Due dates live in StockMarketSettings.profile_rotation_due as
{hub_key: "YYYY-MM-DD"}. Settings are only changed on the Tk thread.

Module-level functions taking the StockMarketManager (rather than a mixin)
so gui_stockmarket.py, already over the size limit, needs no edits.
"""

import threading
import time
from datetime import date, timedelta
from typing import Dict, List, Optional

from core.config import TRADE_HUBS, get_hub_config, is_stock_market_hub
from core.tk_queue import submit
from gui.stockmarket.gui_stockmarket_settings import save_settings

ROTATION_DAYS = 7

# First-run seed (days from today). Amarr was rebuilt by hand 2026-12-05, so
# it goes last; the rest fill one day apart. Custom hubs take free days.
SEED_OFFSETS = {"amarr": 7, "jita": 6, "dodixie": 5, "hek": 4, "rens": 3}


def _parse_due(raw) -> Optional[date]:
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _rotation_hubs() -> List[str]:
    return [k for k in TRADE_HUBS if is_stock_market_hub(k)]


def _fill_schedule(due: Dict[str, str], hubs: List[str], today: date) -> bool:
    """Seed an empty schedule and give unscheduled hubs a slot.

    Returns True if `due` changed. Entries for hubs no longer in the
    Stock Market are left alone (harmless; they come back if re-enabled).
    """
    changed = False
    for hub in list(due):
        if _parse_due(due[hub]) is None:
            print(f"[Rotation] Dropping invalid due date for {hub}: {due[hub]!r}")
            del due[hub]
            changed = True

    if not due:
        for hub, offset in SEED_OFFSETS.items():
            if hub in hubs:
                due[hub] = (today + timedelta(days=offset)).isoformat()
                changed = True
        if changed:
            print(f"[Rotation] Seeded schedule: {due}")

    for hub in hubs:
        if hub in due:
            continue
        used = {_parse_due(v) for v in due.values()}
        slot = None
        for d in range(1, ROTATION_DAYS + 1):
            if today + timedelta(days=d) not in used:
                slot = today + timedelta(days=d)
                break
        if slot is None:
            slot = max(used) + timedelta(days=1)
        due[hub] = slot.isoformat()
        changed = True
        print(f"[Rotation] Scheduled new hub {hub} for {due[hub]}")
    return changed


def start_profile_rotation(manager) -> None:
    """Entry point: called from the cold-start worker once loading is done.

    Hops to the Tk thread (settings are Tk-thread owned), then spawns the
    rebuild worker if any hub is due. Runs at most once per process.
    """
    if getattr(manager, "_rotation_checked", False):
        return
    manager._rotation_checked = True
    submit(lambda: _rotation_check(manager))


def _rotation_check(manager) -> None:
    settings = manager.settings
    if not settings.profile_rotation_enabled:
        print("[Rotation] Weekly profile rotation is off — skipping")
        return
    if manager._stock_market_off():
        return

    today = date.today()
    hubs = _rotation_hubs()
    due = settings.profile_rotation_due
    if _fill_schedule(due, hubs, today):
        save_settings(settings)

    overdue = sorted(
        (_parse_due(due[h]), h) for h in hubs if _parse_due(due[h]) <= today
    )
    schedule = ", ".join(f"{h}={due[h]}" for h in sorted(hubs, key=lambda h: due[h]))
    print(f"[Rotation] Schedule: {schedule}")
    if not overdue:
        print("[Rotation] No hub due today")
        return

    print(f"[Rotation] Due now (most overdue first): "
          f"{', '.join(h for _, h in overdue)}")
    threading.Thread(
        target=_rotation_worker,
        args=(manager, [h for _, h in overdue]),
        daemon=True,
        name="ProfileRotation",
    ).start()


def _rotation_worker(manager, hub_keys: List[str]) -> None:
    from history.market_history import get_market_history_db
    db = get_market_history_db()

    for hub_key in hub_keys:
        if manager._stock_market_off():
            print("[Rotation] Stock Market switched off — stopping")
            return
        config = get_hub_config(hub_key)
        if not config:
            continue
        region_id = config["region_id"]
        hub_name = config["name"]

        if not db.get_items_in_region(region_id):
            print(f"[Rotation] {hub_name}: no history for region — skipped, "
                  f"stays due")
            continue

        print(f"[Rotation] === Rebuilding {hub_name} profiles "
              f"(region {region_id}) in background ===")
        submit(lambda n=hub_name: manager.set_status(
            f"[{n}] Weekly profile rebuild running in background…"))
        start = time.time()

        def progress(msg, current, total, _n=hub_name):
            if total > 0 and current % 2000 == 0:
                pct = current * 100 // total
                submit(lambda: manager.set_status(
                    f"[{_n}] Weekly profile rebuild {pct}%…"))

        try:
            success, failed = manager.profiles.extract_all_from_db(
                region_id=region_id,
                market_db=db,
                progress_callback=progress,
                cancel_check=manager._stock_market_off,
                replace_region=True,
                archive_reason="rotation",
            )
        except Exception as e:
            print(f"[Rotation] {hub_name} rebuild failed: {e} — stays due")
            submit(lambda n=hub_name: manager.set_status(
                f"[{n}] Weekly profile rebuild failed (see log)"))
            continue

        elapsed = time.time() - start
        if success <= 0:
            print(f"[Rotation] {hub_name}: nothing built in {elapsed:.0f}s — "
                  f"old profiles kept, stays due")
            continue
        print(f"[Rotation] {hub_name} done: {success:,} ok, {failed} failed "
              f"in {elapsed:.0f}s")
        submit(lambda h=hub_key, n=hub_name, s=success:
               _on_rotation_hub_done(manager, h, n, s))


def _on_rotation_hub_done(manager, hub_key: str, hub_name: str,
                          success: int) -> None:
    """Tk thread: advance the hub's due date and refresh its panel."""
    due = manager.settings.profile_rotation_due
    today = date.today()
    nxt = _parse_due(due.get(hub_key)) or today
    # Step whole weeks from the old due date so each hub keeps its weekday
    # slot, even after a long gap with the app closed.
    while nxt <= today:
        nxt += timedelta(days=ROTATION_DAYS)
    due[hub_key] = nxt.isoformat()
    save_settings(manager.settings)
    print(f"[Rotation] {hub_name} next due {due[hub_key]}")

    manager.set_status(f"[{hub_name}] Weekly rebuild: {success:,} profiles "
                       f"updated")
    panel = manager.hub_panels.get(hub_key)
    if panel and getattr(panel, "_has_rendered_once", False):
        panel.refresh_display_async()
    # Not yet shown: its first tab visit renders from the new profiles.


def move_hub_to_back(manager, hub_key: str) -> None:
    """Tk thread: a manual rebuild puts this hub after every other hub."""
    settings = manager.settings
    due = settings.profile_rotation_due
    if not due:
        # Not seeded yet: hand resets before the first rotation run are
        # expected (plan D2a); the seed happens at the next launch.
        return
    today = date.today()
    others = [
        d for h, v in due.items()
        if h != hub_key and h in _rotation_hubs()
        and (d := _parse_due(v)) is not None
    ]
    nxt = max(others) + timedelta(days=1) if others else today + timedelta(
        days=ROTATION_DAYS)
    if nxt <= today:
        nxt = today + timedelta(days=1)
    due[hub_key] = nxt.isoformat()
    save_settings(settings)
    print(f"[Rotation] {hub_key} rebuilt by hand — moved to back, "
          f"next due {due[hub_key]}")
