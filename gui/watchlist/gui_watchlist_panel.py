"""One filtered table view of the watchlist (the per-sub-tab unit).

`WatchlistTreePanel` owns the treeview, sorting, context menu and
clipboard-copy. All data mutation is delegated back to the owning
`WatchlistTabManager` (gui_watchlist.py), which this module never imports.
Also holds the column tables, the TSV clipboard header and the
`UNCATEGORIZED` sentinel shared with the manager.
"""

import tkinter as tk
from tkinter import ttk
from typing import Optional

from gui.watchlist.gui_watchlist_dialogs import WatchlistItem


# Magic header for TSV clipboard format (round-trip copy/paste between tabs)
WATCHLIST_TSV_HEADER = "EVE_MARKET_SCOUT_WATCHLIST_V1"


# Columns that should sort numerically
WATCHLIST_NUMERIC_COLUMNS = {"price_under", "price_over", "current_price", "qty"}

# Treeview columns + their display titles (shared by every panel).
WATCHLIST_COLUMNS = ("name", "price_under", "price_over", "current_price", "qty", "system", "status", "notes")
WATCHLIST_COLUMN_TITLES = {
    "name": "Item Name",
    "price_under": "Price Under",
    "price_over": "Price Over",
    "current_price": "Current Price",
    "qty": "Qty",
    "system": "System",
    "status": "Status",
    "notes": "Notes",
}


# Sentinel category for the "Uncategorized" sub-tab (items with no tags). A
# distinct object so it can never collide with a user category name (a str) or
# the "All" view (None).
UNCATEGORIZED = object()


class WatchlistTreePanel:
    """One filtered table view of the watchlist (the per-sub-tab unit).

    Owns its own treeview, sort state, context menu and clipboard-copy. Data
    mutations (edit/remove/paste/add-to-stock/price-history) are delegated back
    to the owning `WatchlistTabManager`.

    `category` selects which items the panel shows:
      - None  -> the "All" view (every item)
      - str   -> only items tagged with that category
    """

    def __init__(self, parent: tk.Widget, manager: "WatchlistTabManager", category: Optional[str] = None):
        self.parent = parent
        self.manager = manager
        self.category = category
        self.sort_state: dict[str, bool] = {}  # column -> reverse
        self._build()

    # --- construction -------------------------------------------------------

    def _build(self):
        # Treeview with EXTENDED selection for multi-select
        self.tree = ttk.Treeview(
            self.parent,
            columns=WATCHLIST_COLUMNS,
            show="headings",
            style="Deals.Treeview",
            selectmode="extended"  # Allow multi-select
        )

        # Column headings with sort commands
        for col in WATCHLIST_COLUMNS:
            self.tree.heading(col, text=WATCHLIST_COLUMN_TITLES[col],
                              command=lambda c=col: self._sort_tree(c))

        # Column widths
        self.tree.column("name", width=200, minwidth=150)
        self.tree.column("price_under", width=100, anchor=tk.E)
        self.tree.column("price_over", width=100, anchor=tk.E)
        self.tree.column("current_price", width=100, anchor=tk.E)
        self.tree.column("qty", width=70, anchor=tk.E)
        self.tree.column("system", width=110, anchor=tk.W)
        self.tree.column("status", width=100, anchor=tk.CENTER)
        self.tree.column("notes", width=200)

        # Scrollbars
        vsb = ttk.Scrollbar(self.parent, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(self.parent, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # Tags for status colors - GREEN for alerts
        self.tree.tag_configure("alert", foreground="white", background="#228B22")  # Forest green
        self.tree.tag_configure("normal", foreground="black")
        self.tree.tag_configure("no_data", foreground="gray")

        # Context menu
        self.context_menu = tk.Menu(self.parent, tearoff=0)
        self.context_menu.add_command(label="Edit Item", command=self.edit_selected)
        self.context_menu.add_command(label="Remove Item", command=self.remove_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Copy (Ctrl+C)", command=self.copy_selected)
        self.context_menu.add_command(label="Paste (Ctrl+V)", command=self.paste)
        self.context_menu.add_separator()
        # The Categories cascade is rebuilt on every right-click so it reflects
        # the current selection and the live category list.
        self.cat_menu = tk.Menu(self.context_menu, tearoff=0)
        self.context_menu.add_cascade(label="Categories", menu=self.cat_menu)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Show Price History", command=self.show_price_history)
        self.context_menu.add_command(label="Add to Stock Market", command=self.add_to_stock_market)

        self.tree.bind("<Button-3>", self._show_context_menu)
        self.tree.bind("<Double-1>", lambda e: self.edit_selected())

        # Keyboard shortcuts
        self.tree.bind("<Control-c>", lambda e: self.copy_selected())
        self.tree.bind("<Control-v>", lambda e: self.paste())

    # --- display ------------------------------------------------------------

    def _matching_items(self) -> list[WatchlistItem]:
        """Items this panel should show, per its category filter."""
        return self.manager.items_for_panel(self.category)

    def refresh(self):
        """Repopulate this panel's tree from its matching items."""
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for item in self._matching_items():
            self._insert_item(item)

    def _insert_item(self, item: WatchlistItem):
        """Insert a watchlist item into the tree."""
        # Format values
        price_under = f"{item.price_under:,.0f}" if item.price_under else "-"
        price_over = f"{item.price_over:,.0f}" if item.price_over else "-"

        # Distinguish "no listings" (qty=0) from "never scanned" (qty=None)
        if item.current_price:
            current = f"{item.current_price:,.0f}"
            qty = f"{item.current_qty:,}" if item.current_qty else "-"
        elif item.current_qty == 0:
            current = "No listings"
            qty = "0"
        else:
            current = "No data"
            qty = "-"

        # Determine status and tag
        status = "Watching"
        tag = "normal"

        if item.current_price:
            alerts = []
            if item.price_under and item.current_price <= item.price_under:
                alerts.append("UNDER")
            if item.price_over and item.current_price >= item.price_over:
                alerts.append("OVER")

            if alerts:
                status = " | ".join(alerts)
                tag = "alert"  # Green row
        else:
            tag = "no_data"

        system = self.manager.system_name_for(item.type_id)

        self.tree.insert("", tk.END, iid=str(item.type_id), values=(
            item.name,
            price_under,
            price_over,
            current,
            qty,
            system,
            status,
            item.notes[:30] + "..." if len(item.notes) > 30 else item.notes
        ), tags=(tag,))

    def _sort_tree(self, col: str):
        """Sort treeview by column when header is clicked."""
        # Toggle sort direction
        reverse = self.sort_state.get(col, False)
        self.sort_state[col] = not reverse

        # Get all items with their values
        items = [(self.tree.set(item, col), item) for item in self.tree.get_children("")]

        if col in WATCHLIST_NUMERIC_COLUMNS:
            def parse_num(val):
                if val == "-" or val == "No data":
                    return float("-inf") if reverse else float("inf")
                val = val.replace(",", "").replace("%", "")
                try:
                    return float(val)
                except ValueError:
                    return float("-inf") if reverse else float("inf")
            items.sort(key=lambda x: parse_num(x[0]), reverse=reverse)
        else:
            items.sort(key=lambda x: x[0].lower(), reverse=reverse)

        # Rearrange items
        for idx, (_, item) in enumerate(items):
            self.tree.move(item, "", idx)

        # Update header to show sort direction
        for c in self.tree["columns"]:
            self.tree.heading(c, text=self._get_column_title(c))

        arrow = " v" if reverse else " ^"
        self.tree.heading(col, text=self._get_column_title(col) + arrow)

    @staticmethod
    def _get_column_title(col: str) -> str:
        """Get display title for a column."""
        return WATCHLIST_COLUMN_TITLES.get(col, col)

    # --- selection ----------------------------------------------------------

    def _show_context_menu(self, event):
        """Show right-click context menu."""
        item = self.tree.identify_row(event.y)
        if item:
            # Add to selection if not already selected
            if item not in self.tree.selection():
                self.tree.selection_set(item)
            self._rebuild_category_menu()
            self.context_menu.post(event.x_root, event.y_root)

    def _rebuild_category_menu(self):
        """Repopulate the Categories cascade for the current selection."""
        m = self.cat_menu
        m.delete(0, "end")
        type_ids = self._selected_type_ids()
        wl = self.manager.watchlist
        cats = self.manager.categories

        for cat in cats:
            # Checkmark when every selected item already carries this category.
            tagged_all = bool(type_ids) and all(
                cat in wl[t].categories for t in type_ids if t in wl
            )
            prefix = "✓ " if tagged_all else "    "
            m.add_command(label=prefix + cat,
                          command=lambda c=cat: self.manager.toggle_category(self._selected_type_ids(), c))

        if cats:
            m.add_separator()

        # In a real category tab, offer a quick "remove from here".
        if self.category is not None and self.category is not UNCATEGORIZED:
            m.add_command(label=f"Remove from '{self.category}'",
                          command=lambda: self.manager.untag_items(self._selected_type_ids(), self.category))
            m.add_separator()

        m.add_command(label="New category…",
                      command=lambda: self.manager.new_category_and_tag(self._selected_type_ids()))

    def _get_selected_type_id(self) -> Optional[int]:
        """Get type_id of the first selected item."""
        selection = self.tree.selection()
        if selection:
            return int(selection[0])
        return None

    def _selected_type_ids(self) -> list[int]:
        """Get type_ids of all selected items."""
        ids = []
        for iid in self.tree.selection():
            try:
                ids.append(int(iid))
            except ValueError:
                continue
        return ids

    # --- actions ------------------------------------------------------------
    # Read-only actions (copy) act locally; mutations delegate to the manager
    # so every panel showing the item is refreshed.

    def copy_selected(self):
        """
        Unified copy to OS clipboard.
        - 1 item: just the name (paste-friendly for EVE).
        - Multiple items: TSV with magic header for round-trip into the app.
        """
        selection = self.tree.selection()
        if not selection:
            self.manager.set_status("No items selected to copy")
            return

        items = []
        for iid in selection:
            try:
                type_id = int(iid)
            except ValueError:
                continue
            if type_id in self.manager.watchlist:
                items.append(self.manager.watchlist[type_id])

        if not items:
            self.manager.set_status("No items selected to copy")
            return

        if len(items) == 1:
            text = items[0].name
            status_msg = f"Copied name: {items[0].name}"
        else:
            lines = [WATCHLIST_TSV_HEADER]
            lines.append("type_id\tname\tprice_under\tprice_over\tnotes")
            for it in items:
                lines.append("\t".join([
                    str(it.type_id),
                    it.name,
                    str(it.price_under) if it.price_under else "",
                    str(it.price_over) if it.price_over else "",
                    (it.notes or "").replace("\t", " ").replace("\n", " "),
                ]))
            text = "\n".join(lines)
            status_msg = f"Copied {len(items)} item(s) to clipboard"

        try:
            self.tree.clipboard_clear()
            self.tree.clipboard_append(text)
            self.tree.update()  # Force flush so clipboard persists when focus changes
            self.manager.set_status(status_msg)
        except tk.TclError as e:
            self.manager.set_status(f"Clipboard error: {e}")

    def paste(self):
        """Paste from OS clipboard (delegated to the manager)."""
        self.manager.paste_items()

    def edit_selected(self):
        """Edit the selected watchlist item."""
        self.manager.open_edit(self._get_selected_type_id())

    def remove_selected(self):
        """Remove selected items from the watchlist entirely."""
        self.manager.remove_type_ids(self._selected_type_ids())

    def show_price_history(self):
        """Show price history graph for the selected item."""
        self.manager.show_price_history(self._get_selected_type_id())

    def add_to_stock_market(self):
        """Add the selected item to the stock market portfolio."""
        self.manager.add_to_stock_market(self._get_selected_type_id())
