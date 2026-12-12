"""Materials section of the "Indicator Details" pop-out.

Shows the material outlook verdict for one item, why it got it, what happened
after that verdict in the backtest, and the price move of each material.
"""

import threading
import tkinter as tk
from tkinter import ttk

from core.tk_queue import submit

VERDICT_COLORS = {
    "BUY": "#006400", "OK": "#006400", "CAUTION": "#9a6700",
    "HIGH": "#9a6700", "WAIT": "#9a6700", "AVOID": "#8B0000",
}


def add_material_section(parent: tk.Misc, type_id: int, region_id: int,
                         on_ready=None):
    """Add the section to *parent*, filling it in from a worker thread.

    on_ready: called on the main thread once the content is in place (the
    dialog re-fits its window).
    """
    ttk.Separator(parent, orient="horizontal").pack(fill=tk.X, pady=(10, 8))
    ttk.Label(
        parent, text="Materials (last 30 days vs 3-6 months ago):",
        font=("Segoe UI", 10, "bold"),
    ).pack(anchor="w", pady=(0, 4))
    body = ttk.Frame(parent)
    body.pack(fill=tk.X)
    loading = ttk.Label(body, text="  Loading material prices...")
    loading.pack(anchor="w")

    def work():
        outlook, names = None, {}
        try:
            from analytics.material_outlook import get_outlook
            from sde.sde_manager import get_sde_manager
            outlook = get_outlook(type_id, region_id)
            if outlook:
                names = get_sde_manager().get_type_names_bulk(
                    [m.type_id for m in outlook.materials])
        except Exception as e:
            print(f"[MaterialOutlook] details failed for {type_id}: {e}")
        submit(lambda: show(outlook, names))

    def show(outlook, names):
        if not body.winfo_exists():
            return
        loading.destroy()
        _fill(body, outlook, names)
        if on_ready:
            on_ready()

    threading.Thread(target=work, daemon=True, name="MaterialDetails").start()


def _rows(parent, rows):
    frame = ttk.Frame(parent)
    frame.pack(anchor="w", pady=(0, 6))
    for i, (label, text) in enumerate(rows):
        ttk.Label(frame, text=f"  {label}:").grid(row=i, column=0, sticky="w")
        ttk.Label(frame, text=text, font=("Consolas", 10)).grid(
            row=i, column=1, sticky="w", padx=(12, 0))


def _fill(body, r, names):
    if r is None:
        ttk.Label(body, text="  Price history or blueprint data is not "
                             "available right now.").pack(anchor="w")
        return

    from analytics.material_outlook import (
        MEANING, backtest_rows, format_change, format_price, material_rows,
        summary_rows,
    )
    title = {"NO_BLUEPRINT": "Not applicable", "NO_DATA": "Could not check"}
    mark = f"[{r.li_mark}] " if r.li_mark else ""
    ttk.Label(
        body, text=f"  {mark}{title.get(r.verdict, r.label)}",
        font=("Segoe UI", 11, "bold"),
        foreground=VERDICT_COLORS.get(r.verdict, "gray"),
    ).pack(anchor="w")
    ttk.Label(body, text=MEANING[r.verdict], wraplength=560,
              justify="left").pack(anchor="w", padx=(8, 0), pady=(0, 6))
    if r.verdict == "NO_BLUEPRINT":
        return

    _rows(body, summary_rows(r))

    history = backtest_rows(r.verdict)
    if history:
        ttk.Label(
            body, text="  What prices did 2-3 months after this verdict "
                       "(Amarr test, before fees):",
        ).pack(anchor="w")
        _rows(body, history)

    table = ttk.Frame(body)
    table.pack(anchor="w", padx=(8, 0))
    heads = ("Material (Jita)", "Qty", "Share", "Now", "Before", "Change")
    for c, head in enumerate(heads):
        ttk.Label(table, text=head, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=c, sticky="w" if c == 0 else "e", padx=(0, 14))
    for i, (m, share) in enumerate(material_rows(r), start=1):
        cells = (
            names.get(m.type_id) or f"Type {m.type_id}",
            f"{m.quantity:,}",
            "--" if share is None else f"{share * 100:.0f}%",
            format_price(m.now), format_price(m.then), format_change(m.change),
        )
        for c, text in enumerate(cells):
            ttk.Label(table, text=text).grid(
                row=i, column=c, sticky="w" if c == 0 else "e", padx=(0, 14))
    ttk.Label(body, text=f"  Price history up to {r.as_of}",
              foreground="gray").pack(anchor="w", pady=(6, 0))
