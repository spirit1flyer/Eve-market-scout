"""Profile audit archive (agreed 2026-12-05).

Before a hub's profile set is replaced, the outgoing set is copied into
stock_profiles_archive.db (separate from the live stock_profiles.db) and a
one-line [Profile-Audit] summary comparing old vs new goes to the log.
Purpose: confirm each rebuild did what we think it did — not long-term
performance evaluation. The newest KEEP_PER_REGION snapshots per region are
kept; older ones are trimmed.

Archiving never blocks a rebuild: failures are logged and the swap goes on.
"""

import sqlite3
from collections import Counter
from datetime import datetime
from statistics import median
from typing import List, Optional, Sequence

from core.sound_manager import get_data_dir

KEEP_PER_REGION = 8
BIG_MOVE_PCT = 30.0

# Column order shared by the live SELECT and the archive INSERT.
PROFILE_COLUMNS = (
    "type_id", "region_id", "weighted_p_low", "weighted_p_high", "band_width",
    "band_percent", "stability_score", "avg_daily_volume", "years_of_data",
    "last_updated", "hist_min", "hist_max", "low_pct", "high_pct",
)
_I_TYPE, _I_LOW, _I_HIGH = 0, 2, 3
_I_LOW_PCT, _I_HIGH_PCT = 12, 13


def archive_path():
    return get_data_dir() / "stock_profiles_archive.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(archive_path()), timeout=30.0)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            region_id INTEGER NOT NULL,
            archived_at TEXT NOT NULL,
            reason TEXT,
            profile_count INTEGER,
            low_pct INTEGER,
            high_pct INTEGER
        )
    """)
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS archived_profiles (
            snapshot_id INTEGER NOT NULL,
            type_id INTEGER, region_id INTEGER,
            weighted_p_low REAL, weighted_p_high REAL, band_width REAL,
            band_percent REAL, stability_score REAL, avg_daily_volume REAL,
            years_of_data INTEGER, last_updated TEXT,
            hist_min REAL, hist_max REAL, low_pct INTEGER, high_pct INTEGER
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_archived_snapshot "
                 "ON archived_profiles(snapshot_id)")
    return conn


def read_region_rows(live_db_path, region_id: int) -> List[tuple]:
    """Live profile rows for a region, in PROFILE_COLUMNS order."""
    conn = sqlite3.connect(str(live_db_path), timeout=30.0)
    try:
        return conn.execute(
            f"SELECT {', '.join(PROFILE_COLUMNS)} FROM computed_profiles "
            "WHERE region_id = ?", (region_id,)
        ).fetchall()
    finally:
        conn.close()


def _common_pcts(rows: Sequence[tuple]):
    if not rows:
        return None, None
    low = Counter(r[_I_LOW_PCT] for r in rows).most_common(1)[0][0]
    high = Counter(r[_I_HIGH_PCT] for r in rows).most_common(1)[0][0]
    return low, high


def archive_snapshot(region_id: int, reason: str,
                     rows: Sequence[tuple]) -> Optional[int]:
    """Save an outgoing profile set; trim old snapshots. Returns snapshot id."""
    if not rows:
        return None
    low_pct, high_pct = _common_pcts(rows)
    conn = _connect()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO snapshots (region_id, archived_at, reason, "
                "profile_count, low_pct, high_pct) VALUES (?, ?, ?, ?, ?, ?)",
                (region_id, datetime.now().isoformat(timespec="seconds"),
                 reason, len(rows), low_pct, high_pct),
            )
            snap_id = cur.lastrowid
            placeholders = ", ".join("?" * (len(PROFILE_COLUMNS) + 1))
            conn.executemany(
                f"INSERT INTO archived_profiles (snapshot_id, "
                f"{', '.join(PROFILE_COLUMNS)}) VALUES ({placeholders})",
                [(snap_id, *r) for r in rows],
            )
            old_ids = [row[0] for row in conn.execute(
                "SELECT snapshot_id FROM snapshots WHERE region_id = ? "
                "ORDER BY snapshot_id DESC LIMIT -1 OFFSET ?",
                (region_id, KEEP_PER_REGION),
            )]
            for sid in old_ids:
                conn.execute("DELETE FROM archived_profiles WHERE snapshot_id = ?",
                             (sid,))
                conn.execute("DELETE FROM snapshots WHERE snapshot_id = ?", (sid,))
    finally:
        conn.close()
    trimmed = f", trimmed {len(old_ids)} old" if old_ids else ""
    print(f"[Profile-Audit] Archived {len(rows):,} outgoing profiles for "
          f"region {region_id} as snapshot {snap_id} ({reason}){trimmed}")
    return snap_id


def _moves(old_by_type: dict, new_profiles, attr: str, idx: int):
    moves = []
    for p in new_profiles:
        old = old_by_type.get(p.type_id)
        if old is None:
            continue
        before = old[idx]
        after = getattr(p, attr)
        if before and before > 0 and after is not None:
            moves.append(abs(after - before) * 100.0 / before)
    return moves


def _fmt_moves(label: str, moves: List[float]) -> str:
    if not moves:
        return f"{label}: n/a"
    big = sum(1 for m in moves if m > BIG_MOVE_PCT)
    return (f"{label} moved median {median(moves):.1f}%, "
            f"{big:,} items >{BIG_MOVE_PCT:.0f}%")


def _region_name(region_id: int) -> str:
    try:
        from core.config import TRADE_HUBS
        for cfg in TRADE_HUBS.values():
            if cfg.get("region_id") == region_id and not cfg.get("custom"):
                return cfg["name"]
    except Exception:
        pass
    return f"region {region_id}"


def log_audit_summary(region_id: int, reason: str, old_rows: Sequence[tuple],
                      new_profiles) -> None:
    """Print the one-line old-vs-new comparison for a completed swap."""
    name = _region_name(region_id)
    if not old_rows:
        print(f"[Profile-Audit] {name} ({reason}): first build, "
              f"{len(new_profiles):,} profiles, nothing to compare")
        return
    old_by_type = {r[_I_TYPE]: r for r in old_rows}
    new_types = {p.type_id for p in new_profiles}
    added = len(new_types - old_by_type.keys())
    gone = len(old_by_type.keys() - new_types)
    o_low, o_high = _common_pcts(old_rows)
    n_low = Counter(p.low_pct for p in new_profiles).most_common(1)[0][0]
    n_high = Counter(p.high_pct for p in new_profiles).most_common(1)[0][0]
    print(
        f"[Profile-Audit] {name} ({reason}): {len(old_rows):,} -> "
        f"{len(new_profiles):,} profiles (+{added:,} new, -{gone:,} gone); "
        f"{_fmt_moves('buy target', _moves(old_by_type, new_profiles, 'weighted_p_low', _I_LOW))}; "
        f"{_fmt_moves('sell target', _moves(old_by_type, new_profiles, 'weighted_p_high', _I_HIGH))}; "
        f"percentiles P{o_low}/P{o_high} -> P{n_low}/P{n_high}"
    )
