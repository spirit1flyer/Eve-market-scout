"""Sales Summary panel for the NPC Orders tab.

Mixed into `NPCOrdersTabManager` (gui_npc_orders.py): builds the left-hand
panel, recomputes its totals and trends from the sales ledger, feeds the
ledger after each wallet sync, and handles Reset. The ledger itself is
`NPCSalesTracker` (gui_npc_orders_pnl.py).

Host class contract (attributes the mixin uses):
    self.orders         : dict[int, WatchlistItem]
    self.sales_tracker  : NPCSalesTracker
    self.frame          : the tab's frame (dialog parent)
    self.set_status     : Callable[[str], None]
"""

import tkinter as tk
from tkinter import ttk


def _trends_from_activity(sales, buys) -> dict:
    """Day/week/month/year buckets of cash-flow per period.

    Each sale contributes +(gross - tax) on its sale date; each buy
    contributes -total on its buy date. Periods where you've spent without
    selling come out negative, which is the signal the user wants.
    """
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    cutoffs = {
        "day":   now - timedelta(days=1),
        "week":  now - timedelta(days=7),
        "month": now - timedelta(days=30),
        "year":  now - timedelta(days=365),
    }
    totals = {k: 0.0 for k in cutoffs}

    def _parse(iso: str):
        try:
            t = datetime.fromisoformat(iso)
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            return t
        except (ValueError, TypeError):
            return None

    for s in sales:
        t = _parse(s.date)
        if t is None:
            continue
        contrib = s.gross - s.sales_tax
        for period, cutoff in cutoffs.items():
            if t >= cutoff:
                totals[period] += contrib

    for b in buys:
        t = _parse(b.date)
        if t is None:
            continue
        contrib = -b.total
        for period, cutoff in cutoffs.items():
            if t >= cutoff:
                totals[period] += contrib

    return totals


class NPCOrdersSalesMixin:
    """Auto-tracked Sales Summary panel + wallet/ledger hooks."""

    def set_seller_character(self, character_name: str):
        """Point the sales ledger at the current seller character's file."""
        self.sales_tracker.set_character(character_name)
        self._refresh_sales_panel()

    def _reset_sales_tracker(self):
        """Confirm + wipe the sales/buys ledger with a cutoff at now."""
        from tkinter import messagebox
        if not messagebox.askyesno(
            "Reset sales tracker",
            "Wipe all tracked sales and buys for this character?\n\n"
            "Future ESI refreshes will only pick up transactions dated AFTER "
            "this moment, so what's already in the ESI window won't repopulate.",
            parent=self.frame,
        ):
            return
        self.sales_tracker.reset()
        self._refresh_sales_panel()
        self.set_status("NPC Orders sales tracker reset.")

    def on_wallet_refresh(self, wallet):
        """Called by TrackingTabManager after each ESI wallet sync.

        Ingests new sell-side AND buy-side transactions for items in our NPC
        Orders list. Buys feed the FIFO cost-basis calc so Net reflects real
        spending; sells feed the revenue/tax totals. Idempotent.
        """
        try:
            tracked = set(self.orders.keys())
            new_sales, new_buys = self.sales_tracker.ingest(wallet, tracked)
            if new_sales or new_buys:
                self.set_status(
                    f"NPC Orders: tracked {new_sales} sale(s), {new_buys} buy(s)"
                )
        except Exception as e:
            print(f"[NPCSales] ingest error: {e}")
        self._refresh_sales_panel()

    # ---- Auto-tracked sales summary ---------------------------------------

    def _build_sales_panel(self, parent):
        """Summary-style aggregate panel, modelled on the Tracking tab's
        left SummaryPanel. Per-item / per-station math is computed internally
        (see _refresh_sales_panel) but only headline numbers are displayed.
        """
        panel = ttk.LabelFrame(parent, text="Sales Summary (auto-tracked)", padding=10)
        panel.pack(side=tk.LEFT, fill=tk.Y, padx=5, pady=5)

        # Header line: which character + record count.
        self.sales_char_label = ttk.Label(
            panel, text="—", foreground="gray", font=("Segoe UI", 8)
        )
        self.sales_char_label.pack(anchor=tk.W, pady=(0, 2))

        # Reset button -- sets a cutoff at "now" so transactions already in
        # the ESI window don't re-populate the ledger.
        ttk.Button(
            panel, text="Reset (start fresh)",
            command=self._reset_sales_tracker, width=18
        ).pack(anchor=tk.W, pady=(0, 8))

        # Totals block ------------------------------------------------------
        ttk.Label(panel, text="Totals:", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W)
        totals_frame = ttk.Frame(panel)
        totals_frame.pack(anchor=tk.W, pady=5)
        totals_rows = [
            ("Sold:",     "sales_qty_label"),
            ("Revenue:",  "sales_revenue_label"),
            ("Cost:",     "sales_cost_label"),
            ("Tax:",      "sales_tax_label"),
            ("Tax %:",    "sales_tax_pct_label"),
            ("Net:",      "sales_net_label"),
        ]
        for text, attr in totals_rows:
            row = ttk.Frame(totals_frame)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=text, width=10, anchor=tk.W).pack(side=tk.LEFT)
            label = ttk.Label(row, text="—", width=14, anchor=tk.E)
            label.pack(side=tk.RIGHT)
            setattr(self, attr, label)

        # Compact planned-from-price_under footnotes under the Totals block
        # (kept here instead of a separate section so the panel matches the
        # Tracking-tab summary's two-block visual).
        planned_rows = [
            ("Planned Cost:", "sales_planned_cost_label"),
            ("Planned Net:",  "sales_planned_net_label"),
        ]
        for text, attr in planned_rows:
            row = ttk.Frame(totals_frame)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=text, width=12, anchor=tk.W,
                      foreground="gray", font=("Segoe UI", 8)).pack(side=tk.LEFT)
            label = ttk.Label(row, text="—", width=12, anchor=tk.E,
                              foreground="gray", font=("Segoe UI", 8))
            label.pack(side=tk.RIGHT)
            setattr(self, attr, label)

        # Note appears under Cost when not all sales had a matching buy lot.
        self.sales_cost_note = ttk.Label(
            totals_frame, text="", foreground="#a00000",
            font=("Segoe UI", 8), wraplength=180, justify=tk.LEFT
        )
        self.sales_cost_note.pack(anchor=tk.W, pady=(2, 0))

        # Profit trends block ----------------------------------------------
        ttk.Separator(panel, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=10)
        ttk.Label(panel, text="Profit Trends:", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W)
        trends_frame = ttk.Frame(panel)
        trends_frame.pack(anchor=tk.W, pady=5)
        trend_rows = [
            ("Day:",   "sales_trend_day"),
            ("Week:",  "sales_trend_week"),
            ("Month:", "sales_trend_month"),
            ("Year:",  "sales_trend_year"),
        ]
        for text, attr in trend_rows:
            row = ttk.Frame(trends_frame)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=text, width=10, anchor=tk.W).pack(side=tk.LEFT)
            label = ttk.Label(row, text="—", width=14, anchor=tk.E)
            label.pack(side=tk.RIGHT)
            setattr(self, attr, label)

    def _refresh_sales_panel(self):
        """Recompute the headline numbers from the persisted ledger.

        Math is internal:
          - Revenue/Tax come from sells.
          - Cost is FIFO-matched against tracked buys (per-item).
          - Planned Cost uses the NPC Order's price_under as the assumed buy.
        UI displays only the totals; per-item / per-station detail stays
        inside compute_cost_basis.
        """
        if not hasattr(self, "sales_qty_label"):
            return

        from core.calculate import format_isk

        tracked_ids = set(self.orders.keys())
        relevant = [s for s in self.sales_tracker.sales.values()
                    if s.type_id in tracked_ids]
        relevant_buys = [b for b in self.sales_tracker.buys.values()
                         if b.type_id in tracked_ids]

        # True empty state only when neither buys nor sales exist for tracked
        # items. If only buys exist (catch-up state), we still show the panel
        # with Cost populated so the user can see something is being tracked.
        if not relevant and not relevant_buys:
            self.sales_char_label.configure(
                text=f"character: {self.sales_tracker.character_name}  ·  "
                     "no transactions recorded yet"
            )
            for attr in ("sales_qty_label", "sales_revenue_label",
                         "sales_cost_label", "sales_tax_label",
                         "sales_tax_pct_label", "sales_net_label",
                         "sales_planned_cost_label", "sales_planned_net_label",
                         "sales_trend_day", "sales_trend_week",
                         "sales_trend_month", "sales_trend_year"):
                getattr(self, attr).configure(text="—", foreground="black")
            self.sales_cost_note.configure(text="")
            return

        # Headline totals from sells
        total_qty = sum(s.quantity for s in relevant)
        total_gross = sum(s.gross for s in relevant)
        total_tax = sum(s.sales_tax for s in relevant)
        tax_pct = (total_tax / total_gross * 100.0) if total_gross > 0 else 0.0

        # Cash-flow Cost: every ISK spent on tracked-item buys, regardless of
        # whether the inventory has been sold yet. Net therefore goes negative
        # when buys exist without offsetting sales -- which is the signal the
        # user wants while inventory is sitting.
        actual_cost = sum(b.total for b in relevant_buys)
        net = total_gross - actual_cost - total_tax

        # Planned cost: what we WOULD have spent if every buy had been at the
        # item's Price Under threshold. Comparing Cost vs Planned Cost shows
        # whether actual buy prices stayed within the planned max-buy.
        planned_cost = 0.0
        planned_unknown_qty = 0
        for b in relevant_buys:
            item = self.orders.get(b.type_id)
            if item and item.price_under:
                planned_cost += b.quantity * item.price_under
            else:
                planned_unknown_qty += b.quantity
        planned_net = total_gross - planned_cost - total_tax

        self.sales_qty_label.configure(text=f"{total_qty:,}")
        self.sales_revenue_label.configure(text=format_isk(total_gross, short=True))
        self.sales_cost_label.configure(text=format_isk(actual_cost, short=True))
        self.sales_tax_label.configure(text=format_isk(total_tax, short=True))
        self.sales_tax_pct_label.configure(text=f"{tax_pct:.2f}%")
        self.sales_net_label.configure(
            text=format_isk(net, short=True),
            foreground="#006400" if net >= 0 else "#8B0000"
        )

        # Cost line already shows total buys spend; no extra note needed.
        self.sales_cost_note.configure(text="")

        self.sales_planned_cost_label.configure(text=format_isk(planned_cost, short=True))
        self.sales_planned_net_label.configure(
            text=format_isk(planned_net, short=True),
            foreground="#006400" if planned_net >= 0 else "#8B0000"
        )

        # Trends: cash-flow per period.
        #   sales contribute +(gross - tax) on sale date
        #   buys contribute  -(total)        on buy date
        # So a week of only-buys shows up as red/negative, matching the
        # user's mental model of "I spent ISK and haven't earned it back yet".
        trends = _trends_from_activity(relevant, relevant_buys)
        for period, attr in [("day", "sales_trend_day"),
                             ("week", "sales_trend_week"),
                             ("month", "sales_trend_month"),
                             ("year", "sales_trend_year")]:
            value = trends[period]
            getattr(self, attr).configure(
                text=format_isk(value, short=True),
                foreground="#006400" if value >= 0 else "#8B0000"
            )

        planned_note = ""
        if planned_unknown_qty > 0:
            planned_note = (f"  ·  {planned_unknown_qty:,} bought w/o "
                            "Price Under set")
        self.sales_char_label.configure(
            text=f"character: {self.sales_tracker.character_name}  ·  "
                 f"{len(relevant)} sale(s), {len(relevant_buys)} buy(s)"
                 f"{planned_note}"
        )

    # ---- end auto-tracked sales summary -----------------------------------
