"""Material sections of the audit tool (sections 3-5 of a full audit).

Moved out of audit_tool.py 2026-12-12. Covers the blueprint lookup, the
Low -> Med material filter (material_analysis.py) and the material outlook
behind M-/M+ in the LI column (material_outlook.py).
"""


def run_material_audit(type_id: int, region_id: int, log):
    """Run every material section, writing lines through log()."""
    _run_material_filter(type_id, region_id, log)
    _run_outlook(type_id, region_id, log)


def _run_outlook(type_id: int, region_id: int, log):
    """Section 5b: the verdict behind M-/M+ in the LI column."""
    from analytics.material_outlook import (
        BLOCKS_BUY, MEANING, backtest_rows, format_change, format_price,
        get_outlook, material_rows, summary_rows,
    )
    from sde.sde_manager import get_sde_manager

    log("\n" + "-" * 40)
    log("SECTION 5b: MATERIAL OUTLOOK (M-/M+ in the LI column)")
    log("-" * 40)
    r = get_outlook(type_id, region_id)
    if r is None:
        log("[ERROR] Price history or blueprint data not available")
        return
    log("Compares: typical price over the last 30 days vs 90-180 days ago")
    log(f"Price history up to: {r.as_of}\n")
    if r.materials:
        for label, text in summary_rows(r):
            log(f"{label + ':':<26} {text}")
        sde = get_sde_manager()
        log(f"\n{'Material (Jita)':<35} {'Qty':>10} {'Share':>6} "
            f"{'Now':>14} {'Before':>14} {'Change':>8}")
        log("-" * 92)
        for m, share in material_rows(r):
            name = (sde.get_type_name(m.type_id) or f"Type {m.type_id}")[:34]
            share_text = "--" if share is None else f"{share * 100:.0f}%"
            log(f"{name:<35} {m.quantity:>10,} {share_text:>6} "
                f"{format_price(m.now):>14} {format_price(m.then):>14} "
                f"{format_change(m.change):>8}")
    log(f"\n[RESULT] Material outlook: {r.verdict} "
        f"(LI shows '{r.li_mark or 'nothing'}')")
    log(MEANING[r.verdict])
    log("Effect on [B]: " + ("removed" if r.verdict in BLOCKS_BUY
                             else "none, [B] may show"))
    history = backtest_rows(r.verdict)
    if history:
        log("\nPrices 2-3 months after this verdict (Amarr test, before fees):")
        for label, text in history:
            log(f"  {label}: {text}")


def _run_material_filter(type_id: int, region_id: int, log):
    """Sections 3-5: what the Low -> Med material filter sees."""
    # Section 3: Blueprint lookup
    log("\n" + "-" * 40)
    log("SECTION 3: BLUEPRINT LOOKUP")
    log("-" * 40)
    
    from sde.sde_industry import get_sde_industry_db
    from sde.sde_manager import get_sde_manager
    sde = get_sde_manager()
    industry_db = get_sde_industry_db()
    
    if not industry_db.is_available():
        log("[ERROR] Industry database not available")
        log("Run 'Refresh SDE' from Stock Market settings")
        return
    
    blueprint_id = industry_db.get_blueprint_for_item(type_id)
    
    if blueprint_id is None:
        log(f"[INFO] No blueprint found for type {type_id}")
        log("This is a faction/officer/event item (not manufactured)")
        log("\n[RESULT] Material analysis: NOT APPLICABLE (no blueprint)")
        return
    
    log(f"[OK] Blueprint ID: {blueprint_id}")
    bp_name = sde.get_type_name(blueprint_id)
    if bp_name:
        log(f"     Blueprint Name: {bp_name}")
    
    # Section 4: Materials
    log("\n" + "-" * 40)
    log("SECTION 4: BLUEPRINT MATERIALS")
    log("-" * 40)
    
    materials = industry_db.get_materials(blueprint_id)
    
    if not materials:
        log("[WARN] Blueprint has no materials listed")
        log("\n[RESULT] Material analysis: NOT APPLICABLE (no materials)")
        return
    
    log(f"[OK] {len(materials)} input materials found:\n")
    log(f"{'Material':<35} {'Type ID':>10} {'Quantity':>12}")
    log("-" * 60)
    
    for mat in materials:
        mat_name = sde.get_type_name(mat.type_id) or f"Unknown"
        log(f"{mat_name:<35} {mat.type_id:>10} {mat.quantity:>12,}")
    
    # Section 5: Material Analysis
    log("\n" + "-" * 40)
    log("SECTION 5: MATERIAL ANALYSIS (TBC)")
    log("-" * 40)
    
    from history.market_history import get_market_history_db
    from analytics.material_analysis import (
        calculate_period_floor, calculate_tbc,
        SHORT_PERIOD_DAYS, MEDIUM_PERIOD_DAYS,
        ITEM_DIP_THRESHOLD, TBC_DIP_THRESHOLD
    )
    from core.config import JITA_REGION_ID
    
    market_db = get_market_history_db()
    
    log(f"Analysis periods:")
    log(f"  Recent:   0 to {SHORT_PERIOD_DAYS} days ago")
    log(f"  Baseline: {SHORT_PERIOD_DAYS} to {MEDIUM_PERIOD_DAYS} days ago")
    log(f"Thresholds:")
    log(f"  Item dip: {ITEM_DIP_THRESHOLD * 100:.0f}%")
    log(f"  TBC change: +/-{TBC_DIP_THRESHOLD * 100:.0f}%")
    
    # Item floors
    log("\n--- Item Price Floors ---")
    
    item_floor_recent = calculate_period_floor(
        type_id, region_id, SHORT_PERIOD_DAYS, 0, market_db
    )
    item_floor_baseline = calculate_period_floor(
        type_id, region_id, MEDIUM_PERIOD_DAYS, SHORT_PERIOD_DAYS, market_db
    )
    
    if item_floor_recent:
        log(f"Recent floor (0-{SHORT_PERIOD_DAYS}d):   {item_floor_recent:>15,.2f} ISK")
    else:
        log(f"Recent floor (0-{SHORT_PERIOD_DAYS}d):   NO DATA")
    
    if item_floor_baseline:
        log(f"Baseline floor ({SHORT_PERIOD_DAYS}-{MEDIUM_PERIOD_DAYS}d): {item_floor_baseline:>15,.2f} ISK")
    else:
        log(f"Baseline floor ({SHORT_PERIOD_DAYS}-{MEDIUM_PERIOD_DAYS}d): NO DATA")
    
    if not item_floor_recent or not item_floor_baseline:
        log("\n[RESULT] Classification: no_data (insufficient item price history)")
        return
    
    if item_floor_baseline > 0:
        item_dip_pct = (item_floor_recent - item_floor_baseline) / item_floor_baseline * 100
        log(f"Item change: {item_dip_pct:+.2f}%")
        
        if item_dip_pct > -ITEM_DIP_THRESHOLD * 100:
            log(f"\n[RESULT] Classification: no_dip")
            log(f"Item is NOT dipping enough ({item_dip_pct:+.2f}% > -{ITEM_DIP_THRESHOLD * 100:.0f}% threshold)")
            return
        else:
            log(f"[OK] Item IS dipping ({item_dip_pct:+.2f}% < -{ITEM_DIP_THRESHOLD * 100:.0f}% threshold)")
    
    # Material breakdown
    log("\n--- Material Price Breakdown (Jita) ---\n")
    log(f"{'Material':<30} {'Qty':>10} {'Recent':>12} {'Baseline':>12} {'ISK Recent':>14} {'ISK Base':>14}")
    log("-" * 100)
    
    tbc_recent_total = 0.0
    tbc_baseline_total = 0.0
    
    for mat in materials:
        mat_name = sde.get_type_name(mat.type_id) or f"Type {mat.type_id}"
        if len(mat_name) > 29:
            mat_name = mat_name[:26] + "..."
        
        mat_floor_recent = calculate_period_floor(
            mat.type_id, JITA_REGION_ID, SHORT_PERIOD_DAYS, 0, market_db
        )
        mat_floor_baseline = calculate_period_floor(
            mat.type_id, JITA_REGION_ID, MEDIUM_PERIOD_DAYS, SHORT_PERIOD_DAYS, market_db
        )
        
        recent_str = f"{mat_floor_recent:,.2f}" if mat_floor_recent else "NO DATA"
        baseline_str = f"{mat_floor_baseline:,.2f}" if mat_floor_baseline else "NO DATA"
        
        isk_recent = mat.quantity * mat_floor_recent if mat_floor_recent else 0
        isk_baseline = mat.quantity * mat_floor_baseline if mat_floor_baseline else 0
        
        isk_recent_str = f"{isk_recent:,.0f}" if mat_floor_recent else "--"
        isk_baseline_str = f"{isk_baseline:,.0f}" if mat_floor_baseline else "--"
        
        log(f"{mat_name:<30} {mat.quantity:>10,} {recent_str:>12} {baseline_str:>12} {isk_recent_str:>14} {isk_baseline_str:>14}")
        
        if mat_floor_recent and mat_floor_recent > 0:
            tbc_recent_total += isk_recent
        if mat_floor_baseline and mat_floor_baseline > 0:
            tbc_baseline_total += isk_baseline
    
    log("-" * 100)
    log(f"{'TOTAL BUILD COST':<30} {'':<10} {'':<12} {'':<12} {tbc_recent_total:>14,.0f} {tbc_baseline_total:>14,.0f}")
    
    # TBC analysis
    log("\n--- TBC Comparison ---")
    log(f"TBC Recent:   {tbc_recent_total:>15,.2f} ISK")
    log(f"TBC Baseline: {tbc_baseline_total:>15,.2f} ISK")
    
    if tbc_baseline_total > 0:
        tbc_change_pct = (tbc_recent_total - tbc_baseline_total) / tbc_baseline_total * 100
        log(f"TBC Change:   {tbc_change_pct:>+15.2f}%")
        
        # Classification
        log("\n" + "=" * 40)
        log("FINAL CLASSIFICATION")
        log("=" * 40)
        
        if tbc_change_pct > TBC_DIP_THRESHOLD * 100:
            log(f"TBC is RISING ({tbc_change_pct:+.2f}% > +{TBC_DIP_THRESHOLD * 100:.0f}%)")
            log("\n[RESULT] Classification: CAUTION (margin squeeze)")
            log("Interpretation: Material costs rising while item price falling")
            risk = "HIGH RISK"
        elif tbc_change_pct < -TBC_DIP_THRESHOLD * 100:
            log(f"TBC is ALSO DIPPING ({tbc_change_pct:+.2f}% < -{TBC_DIP_THRESHOLD * 100:.0f}%)")
            log("\n[RESULT] Classification: WAIT (supply chain repricing)")
            log("Interpretation: Materials getting cheaper -> item price following")
            risk = "MEDIUM RISK (should NOT be in Low Risk)"
        else:
            log(f"TBC is STABLE ({tbc_change_pct:+.2f}% within +/-{TBC_DIP_THRESHOLD * 100:.0f}%)")
            log("\n[RESULT] Classification: BUY (demand dip)")
            log("Interpretation: Materials stable, item dipping = demand issue = buy signal")
            risk = "LOW RISK"
        
        log(f"\n>>> EXPECTED RISK BUCKET: {risk}")
        
        # Margin info
        if tbc_recent_total > 0 and item_floor_recent:
            margin = item_floor_recent - tbc_recent_total
            margin_pct = (margin / tbc_recent_total) * 100
            log(f"\nCurrent Margin: {margin:,.2f} ISK ({margin_pct:+.1f}% of TBC)")
    else:
        log("\n[RESULT] Classification: no_data (insufficient TBC data)")
