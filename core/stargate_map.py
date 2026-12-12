"""High-sec jump radius from Fuzzwork's static star map. No ESI calls.

The scanner's "nearby" scope (Hub Only off) is every high-sec system within
NEARBY_MAX_JUMPS of the hub, counting only jumps through high-sec, across
region borders (Amarr is 1-2 jumps from neighbouring regions). The stargate
graph is static, so it comes from two small Fuzzwork CSVs, cached to
%APPDATA%/EVEMarketScout/stargate_map.json and re-downloaded after
MAP_MAX_AGE_DAYS. A failed refresh keeps the old file; with no file at all,
callers fall back to the old "high-sec in the hub's region" scope.

Replaces the original jump filter (ESI /universe/stargates walk in
core/api.py get_system_info, no longer called).
"""

import json
import threading
import time
from collections import deque
from typing import Dict, Optional

from core.sound_manager import get_data_dir

FUZZWORK_BASE = "https://www.fuzzwork.co.uk/dump/latest/csv"
JUMPS_URL = f"{FUZZWORK_BASE}/mapSolarSystemJumps.csv"
SYSTEMS_URL = f"{FUZZWORK_BASE}/mapSolarSystems.csv"
MAP_FILE = get_data_dir() / "stargate_map.json"
MAP_MAX_AGE_DAYS = 90

_lock = threading.Lock()
_map: Optional[dict] = None  # {"fetched": epoch, "systems": {sid: [region, sec, name]}, "gates": {sid: [sid,...]}}
_last_failed_at = 0.0
_RETRY_AFTER_FAILURE_S = 3600


def _parse(systems_csv: str, jumps_csv: str) -> dict:
    import csv
    import io
    systems: Dict[int, list] = {}
    for row in csv.DictReader(io.StringIO(systems_csv)):
        systems[int(row["solarSystemID"])] = [
            int(row["regionID"]), float(row["security"]),
            row.get("solarSystemName") or f"System {row['solarSystemID']}",
        ]
    gates: Dict[int, list] = {}
    for row in csv.DictReader(io.StringIO(jumps_csv)):
        gates.setdefault(int(row["fromSolarSystemID"]), []).append(
            int(row["toSolarSystemID"])
        )
    if len(systems) < 5000 or len(gates) < 5000:
        raise ValueError(f"star map too small: {len(systems)} systems, {len(gates)} gated")
    return {"fetched": time.time(), "systems": systems, "gates": gates}


def _load_disk() -> Optional[dict]:
    try:
        with open(MAP_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        systems = {int(k): v for k, v in raw["systems"].items()}
        # Pre-4.0.1 files had no system names: treat as stale so it re-downloads.
        fetched = float(raw["fetched"])
        if systems and len(next(iter(systems.values()))) < 3:
            fetched = 0.0
        return {
            "fetched": fetched,
            "systems": systems,
            "gates": {int(k): v for k, v in raw["gates"].items()},
        }
    except FileNotFoundError:
        return None
    except Exception as e:
        print(f"[StarMap] Could not read {MAP_FILE.name}: {e}")
        return None


def _save_disk(data: dict) -> None:
    tmp = MAP_FILE.with_suffix(".json.part")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        tmp.replace(MAP_FILE)
    except Exception as e:
        print(f"[StarMap] Could not save {MAP_FILE.name}: {e}")


async def _download() -> dict:
    import aiohttp
    from core.config import ESI_USER_AGENT
    from core.ssl_context import make_connector

    async def _get(session, url):
        async with session.get(url) as resp:
            if resp.status != 200:
                raise RuntimeError(f"{url.rsplit('/', 1)[-1]}: HTTP {resp.status}")
            return (await resp.read()).decode("utf-8-sig")

    timeout = aiohttp.ClientTimeout(total=120)
    async with aiohttp.ClientSession(
        connector=make_connector(), headers={"User-Agent": ESI_USER_AGENT},
        timeout=timeout,
    ) as session:
        systems_csv = await _get(session, SYSTEMS_URL)
        jumps_csv = await _get(session, JUMPS_URL)
    return _parse(systems_csv, jumps_csv)


async def ensure_map() -> bool:
    """Make the star map available (memory -> disk -> download). True if usable."""
    global _map, _last_failed_at
    with _lock:
        if _map is None:
            _map = _load_disk()
        current = _map
    max_age = MAP_MAX_AGE_DAYS * 86400
    if current is not None and time.time() - current["fetched"] < max_age:
        return True
    if time.time() - _last_failed_at < _RETRY_AFTER_FAILURE_S:
        return current is not None
    try:
        print("[StarMap] Downloading stargate map from Fuzzwork...")
        fresh = await _download()
    except Exception as e:
        _last_failed_at = time.time()
        print(f"[StarMap] Download failed ({e}); "
              f"{'keeping old map' if current else 'no map available'}")
        return current is not None
    _save_disk(fresh)
    with _lock:
        _map = fresh
    print(f"[StarMap] Loaded {len(fresh['systems'])} systems, "
          f"{len(fresh['gates'])} with gates")
    return True


def systems_within(origin_system_id: int, max_jumps: int,
                   min_security: Optional[float] = None) -> Dict[int, int]:
    """High-sec systems within max_jumps of origin, jumping through high-sec only.

    Returns {system_id: jumps}. The origin is always included (jumps 0), even
    when it is not high-sec (player structures). Empty dict if no map.
    """
    if min_security is None:
        from core.config import MIN_SECURITY_STATUS
        min_security = MIN_SECURITY_STATUS
    with _lock:
        data = _map
    if not data or not origin_system_id:
        return {}
    systems, gates = data["systems"], data["gates"]
    found = {origin_system_id: 0}
    queue = deque([origin_system_id])
    while queue:
        sid = queue.popleft()
        depth = found[sid]
        if depth >= max_jumps:
            continue
        for nxt in gates.get(sid, ()):
            if nxt in found:
                continue
            info = systems.get(nxt)
            if info is None or info[1] < min_security:
                continue
            found[nxt] = depth + 1
            queue.append(nxt)
    return found


def region_of(system_id: int) -> Optional[int]:
    with _lock:
        data = _map
    info = data["systems"].get(system_id) if data else None
    return info[0] if info else None


def system_info(system_id: int) -> Optional[dict]:
    """{"name", "security"} for a system, in client.system_cache's shape. None if no map."""
    with _lock:
        data = _map
    info = data["systems"].get(system_id) if data else None
    if not info:
        return None
    name = info[2] if len(info) > 2 else f"System {system_id}"
    return {"security": info[1], "name": name}
