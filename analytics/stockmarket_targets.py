"""Runtime Stock Market tuning: target offsets and the stability threshold.

These are user settings (stockmarket_settings.json) that many display and
classification paths need, including worker threads. They live here as plain
module values so readers don't need a settings object passed through every
call. `apply_from_settings()` is called once at startup and again whenever
Settings is saved.

Floor/peak offsets (Caleb 2026-12-05): the profile floor (buy percentile)
and peak (sell percentile) are not reliable fill points. Buying within a few
percent above the floor fills more often; listing a few percent below the
peak sells before the sellers who pile in near a peak drag it down. The
trade-off is less margin per trade, and the price can still move past the
target after a signal fires.
"""

DEFAULT_STABILITY_THRESHOLD_PCT = 15.0

_floor_offset_pct = 0.0
_peak_offset_pct = 0.0
_stability_threshold_pct = DEFAULT_STABILITY_THRESHOLD_PCT


def apply_from_settings(settings) -> None:
    """Copy the offsets and stability threshold from a StockMarketSettings."""
    global _floor_offset_pct, _peak_offset_pct, _stability_threshold_pct
    _floor_offset_pct = float(getattr(settings, "floor_offset_pct", 0.0) or 0.0)
    _peak_offset_pct = float(getattr(settings, "peak_offset_pct", 0.0) or 0.0)
    _stability_threshold_pct = float(
        getattr(settings, "stability_threshold_pct", DEFAULT_STABILITY_THRESHOLD_PCT)
    )
    print(
        f"[Targets] floor offset {_floor_offset_pct:+.1f}%, "
        f"peak offset {_peak_offset_pct:+.1f}%, "
        f"stability threshold {_stability_threshold_pct:.1f}%"
    )


def buy_target(p_low: float) -> float:
    """Buy target from the profile floor (buy percentile) plus the floor offset."""
    return p_low * (1.0 + _floor_offset_pct / 100.0) if p_low else 0.0


def sell_target(p_high: float) -> float:
    """Sell target from the profile peak (sell percentile) plus the peak offset."""
    return p_high * (1.0 + _peak_offset_pct / 100.0) if p_high else 0.0


def stability_threshold_pct() -> float:
    """Max % a yearly floor may deviate from the average and still be 'stable'."""
    return _stability_threshold_pct
