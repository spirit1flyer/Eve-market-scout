"""Material outlook: what an item's build-material costs say about its price.

Caleb's model (2026-12-12): materials lead, the item follows. Falling material
costs drag an item down from whatever price it is at; rising costs support it
unless the price is already inflated. Verdict = material trend x where the
item's price sits in its own past year.

Differs from material_analysis.py (the Low -> Med filter), which only looks at
materials after the item has already dropped 10%, and goes quiet once the drop
is older than about six months. This runs on every buildable item.

Windows are the ones that were backtested, do not change them casually:
    now  = median daily average, last 30 days
    then = median daily average, 90 to 180 days ago
    position = share of the past year's days that were cheaper than now
Item prices come from the hub's region, materials from Jita. Windows are
anchored at the history DB's latest date, not the wall clock (archive lag).

Results are cached in memory per region until the DB gains a newer date.
"""

import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median
from typing import Dict, Iterable, List, Optional, Tuple

from core.config import JITA_REGION_ID

# Material cost must move this much to count as rising / falling.
MATERIAL_MOVE = 0.05
# Item counts as "already risen" above this.
ITEM_RISEN = 0.05
# Price position in its past year.
LOW_BELOW = 1 / 3
HIGH_FROM = 2 / 3

NOW_DAYS = 30
THEN_START, THEN_END = 180, 90
YEAR_DAYS = 365
# A window needs trades on this share of its days to be trusted.
MIN_COVERAGE = 0.4

BUY, HIGH, OK, CAUTION, WAIT, AVOID = (
    "BUY", "HIGH", "OK", "CAUTION", "WAIT", "AVOID")
NO_BLUEPRINT, NO_DATA = "NO_BLUEPRINT", "NO_DATA"

# Verdicts that remove a [B] signal. No blueprint / no data never block:
# "could not check" is not a warning.
BLOCKS_BUY = frozenset((HIGH, CAUTION, WAIT, AVOID))

LABELS = {
    BUY: "Buy/Hold", HIGH: "Don't buy", OK: "OK", CAUTION: "Caution",
    WAIT: "Wait", AVOID: "Avoid", NO_BLUEPRINT: "--", NO_DATA: "?",
}

MEANING = {
    BUY: "Materials are getting more expensive and the item has not caught up "
         "yet. The price is more likely to rise than fall.",
    HIGH: "Materials are rising, but the item is already near the top of its "
          "past year. The increase may already be in the price.",
    OK: "Material costs are steady and the item is cheap for its past year.",
    CAUTION: "No support from materials at this price: either costs are "
             "steady and the item is not cheap, or it has already risen.",
    WAIT: "Materials are getting cheaper. The item is already low, so much of "
          "the drop may be done, but nothing is pushing it back up.",
    AVOID: "Materials are getting cheaper while the item is still mid-range "
           "or high. The price is likely to follow them down.",
    NO_BLUEPRINT: "This item is not manufactured, so there are no material "
                  "costs to check. This is not a pass.",
    NO_DATA: "Not enough recent trades in the item or one of its materials "
             "to judge. This is not a pass.",
}

# Replay over 578 buildable Amarr items, 22 monthly dates from Nov 2024:
# item price 60-90 days later vs the last 30 days, before fees.
# (median change %, % of cases that fell >5%, % that rose >5%)
# Second tuple = cases from Nov 2025 on. Rising-material gains faded there;
# the warnings did not.
BACKTEST = {
    BUY: ((13.1, 21, 64), (2.8, 35, 47)),
    OK: ((3.9, 31, 48), (2.4, 34, 45)),
    CAUTION: ((-8.2, 56, 26), (-13.7, 68, 16)),
    HIGH: ((-10.3, 59, 25), (-19.8, 80, 11)),
    WAIT: ((-0.7, 41, 38), (-0.5, 41, 38)),
    AVOID: ((-14.7, 71, 17), (-17.3, 73, 17)),
}


@dataclass
class MaterialLine:
    type_id: int
    quantity: int
    now: Optional[float]
    then: Optional[float]

    @property
    def change(self) -> Optional[float]:
        return self.now / self.then - 1 if self.now and self.then else None


@dataclass
class MaterialOutlook:
    type_id: int
    region_id: int
    verdict: str
    as_of: str = ""
    item_now: Optional[float] = None
    item_then: Optional[float] = None
    item_change: Optional[float] = None
    position: Optional[float] = None       # 0 = cheapest of the year, 1 = dearest
    cost_now: Optional[float] = None       # materials per blueprint run
    cost_then: Optional[float] = None
    cost_change: Optional[float] = None
    output_qty: int = 1
    materials: List[MaterialLine] = field(default_factory=list)

    @property
    def blocks_buy(self) -> bool:
        return self.verdict in BLOCKS_BUY

    @property
    def label(self) -> str:
        return LABELS[self.verdict]

    @property
    def li_mark(self) -> str:
        """Mark for the LI cell: M- warns (and removes [B]), M+ supports."""
        return "M-" if self.blocks_buy else "M+" if self.verdict == BUY else ""

    @property
    def trend_text(self) -> str:
        if self.cost_change is None:
            return "unknown"
        if self.cost_change > MATERIAL_MOVE:
            return "RISING"
        return "FALLING" if self.cost_change < -MATERIAL_MOVE else "STEADY"

    @property
    def position_text(self) -> str:
        if self.position is None:
            return "unknown"
        if self.position < LOW_BELOW:
            return "LOW"
        return "HIGH" if self.position >= HIGH_FROM else "MIDDLE"


def classify(cost_change: float, item_change: float, position: float) -> str:
    """The agreed table. Changes are fractions, position is 0..1."""
    low, high = position < LOW_BELOW, position >= HIGH_FROM
    if cost_change > MATERIAL_MOVE:
        if high:
            return HIGH
        return CAUTION if item_change > ITEM_RISEN else BUY
    if cost_change < -MATERIAL_MOVE:
        return WAIT if low else AVOID
    return OK if low else CAUTION


# =============================================================================
# Computation
# =============================================================================

Series = List[Tuple[str, float]]


def _load_series(market_db, region_id: int, type_ids: Iterable[int],
                 since: str) -> Dict[int, Series]:
    ids = list(set(type_ids))
    out: Dict[int, Series] = {t: [] for t in ids}
    conn = market_db._get_conn()
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        marks = ",".join("?" * len(batch))
        for row in conn.execute(
            f"""SELECT type_id, date, average FROM daily_history
                WHERE region_id = ? AND type_id IN ({marks}) AND date > ?
                  AND average > 0""",
            [region_id] + batch + [since],
        ):
            out[row[0]].append((row[1], row[2]))
    return out


def _window_median(series: Series, anchor: date, start: int,
                   end: int) -> Optional[float]:
    """Median over (anchor - start, anchor - end], or None if too sparse."""
    lo = (anchor - timedelta(days=start)).isoformat()
    hi = (anchor - timedelta(days=end)).isoformat()
    values = [v for d, v in series if lo < d <= hi]
    if len(values) < (start - end) * MIN_COVERAGE:
        return None
    return median(values)


def _compute(type_ids: List[int], region_id: int, market_db, industry_db,
             as_of: str) -> Dict[int, MaterialOutlook]:
    anchor = date.fromisoformat(as_of)
    recipes = {t: industry_db.get_materials_for_item(t) or [] for t in type_ids}
    buildable = [t for t in type_ids if recipes[t]]
    material_ids = {m.type_id for t in buildable for m in recipes[t]}

    items = _load_series(market_db, region_id, buildable,
                         (anchor - timedelta(days=YEAR_DAYS)).isoformat())
    mats = _load_series(market_db, JITA_REGION_ID, material_ids,
                        (anchor - timedelta(days=THEN_START)).isoformat())
    mat_prices = {
        m: (_window_median(s, anchor, NOW_DAYS, 0),
            _window_median(s, anchor, THEN_START, THEN_END))
        for m, s in mats.items()
    }

    out = {}
    for t in type_ids:
        if not recipes[t]:
            out[t] = MaterialOutlook(t, region_id, NO_BLUEPRINT, as_of)
            continue
        series = items[t]
        r = MaterialOutlook(
            t, region_id, NO_DATA, as_of,
            item_now=_window_median(series, anchor, NOW_DAYS, 0),
            item_then=_window_median(series, anchor, THEN_START, THEN_END),
            output_qty=industry_db.get_output_quantity(t) or 1,
            materials=[MaterialLine(m.type_id, m.quantity, *mat_prices[m.type_id])
                       for m in recipes[t]],
        )
        if r.item_now and r.item_then:
            r.item_change = r.item_now / r.item_then - 1
            r.position = sum(v < r.item_now for _, v in series) / len(series)
        # Both periods must price the same materials, or a missing one would
        # look like a cost change.
        if all(m.now and m.then for m in r.materials):
            r.cost_now = sum(m.quantity * m.now for m in r.materials)
            r.cost_then = sum(m.quantity * m.then for m in r.materials)
            r.cost_change = r.cost_now / r.cost_then - 1
        if r.item_change is not None and r.cost_change is not None:
            r.verdict = classify(r.cost_change, r.item_change, r.position)
        out[t] = r
    return out


# =============================================================================
# Cached access
# =============================================================================

_lock = threading.Lock()
_cache: Dict[int, Dict[int, MaterialOutlook]] = {}
_cache_as_of: Optional[str] = None


def get_outlooks(type_ids: Iterable[int], region_id: int,
                 label: str = "") -> Dict[int, MaterialOutlook]:
    """Outlooks for many items, computing only what is not cached.

    Reads the history DB: call from a worker thread for more than a few items.
    Returns {} if the history or blueprint data is unavailable.
    """
    global _cache_as_of
    from history.market_history import get_market_history_db
    from sde.sde_industry import get_sde_industry_db

    type_ids = list(type_ids)
    market_db, industry_db = get_market_history_db(), get_sde_industry_db()
    as_of = market_db.get_latest_date()
    if not as_of or not industry_db.is_available():
        print(f"[MaterialOutlook] {label or region_id}: unavailable "
              f"(history as of {as_of}, blueprints "
              f"{industry_db.is_available()})")
        return {}

    with _lock:
        if _cache_as_of != as_of:
            _cache.clear()
            _cache_as_of = as_of
        known = dict(_cache.get(region_id, {}))
    missing = [t for t in type_ids if t not in known]
    if missing:
        started = time.perf_counter()
        fresh = _compute(missing, region_id, market_db, industry_db, as_of)
        known.update(fresh)
        with _lock:
            if _cache_as_of == as_of:
                _cache.setdefault(region_id, {}).update(fresh)
        if len(missing) > 1:
            counts: Dict[str, int] = {}
            for r in fresh.values():
                counts[r.verdict] = counts.get(r.verdict, 0) + 1
            print(f"[MaterialOutlook] {label or region_id}: {len(missing)} "
                  f"items as of {as_of} in "
                  f"{(time.perf_counter() - started) * 1000:.0f}ms "
                  + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return {t: known[t] for t in type_ids if t in known}


def get_outlook(type_id: int, region_id: int) -> Optional[MaterialOutlook]:
    return get_outlooks([type_id], region_id).get(type_id)


def peek_outlooks(region_id: int) -> Dict[int, MaterialOutlook]:
    """Already-computed outlooks only; never touches the DB (UI-thread safe)."""
    with _lock:
        return dict(_cache.get(region_id, {}))


# =============================================================================
# Text (shared by the indicator pop-out and the audit tool)
# =============================================================================

def format_price(value: Optional[float]) -> str:
    if value is None:
        return "no data"
    return f"{value:,.2f}" if value < 1000 else f"{value:,.0f}"


def format_change(value: Optional[float]) -> str:
    return "--" if value is None else f"{value * 100:+.1f}%"


def summary_rows(r: MaterialOutlook) -> List[Tuple[str, str]]:
    """(label, text) rows explaining a verdict."""
    rows = [("Material costs", f"{r.trend_text} ({format_change(r.cost_change)})")]
    if r.cost_now:
        rows.append(("Material cost per unit",
                     f"{format_price(r.cost_now / r.output_qty)} now, "
                     f"{format_price(r.cost_then / r.output_qty)} before"))
    rows.append(("Item's typical price",
                 f"{format_price(r.item_now)} now, "
                 f"{format_price(r.item_then)} before "
                 f"({format_change(r.item_change)})"))
    if r.position is not None:
        rows.append(("Price in its past year",
                     f"{r.position_text} (dearer than "
                     f"{r.position * 100:.0f}% of days)"))
    return rows


def backtest_rows(verdict: str) -> List[Tuple[str, str]]:
    if verdict not in BACKTEST:
        return []
    return [
        (label, f"typically {mid:+.1f}%; {fell}% fell and {rose}% rose "
                "by more than 5%")
        for label, (mid, fell, rose) in zip(
            ("Since Nov 2024", "Since Nov 2025"), BACKTEST[verdict])
    ]


def material_rows(r: MaterialOutlook) -> List[Tuple[MaterialLine, Optional[float]]]:
    """(line, share of current cost) pairs, biggest cost first."""
    rows = [(m, m.quantity * m.now / r.cost_now if r.cost_now else None)
            for m in r.materials]
    return sorted(rows, key=lambda x: -(x[0].quantity * (x[0].now or 0)))
