"""NPC Orders tab for EVE Market Scout.

Duplicate of watchlist functionality for organizing calculated flips separately.
Supports copy/paste between this tab and watchlist.
The Sales Summary panel lives in gui_npc_orders_sales.py.
"""

import tkinter as tk
from tkinter import ttk
import os
import json
from typing import Callable, Optional
from dataclasses import asdict

from gui.watchlist.gui_watchlist_dialogs import (
    WatchlistItem,
    watchlist_item_from_dict,
    AddItemDialog,
    BulkAddDialog,
    EditItemDialog
)
from core.sound_manager import get_data_dir
from gui.gui_npc_orders_pnl import NPCSalesTracker
from gui.gui_npc_orders_sales import NPCOrdersSalesMixin


# NPC Orders persistence file - use centralized data directory
NPC_ORDERS_FILE = str(get_data_dir() / "npc_orders.json")

# Magic header for TSV clipboard format (must match watchlist for cross-tab paste)
WATCHLIST_TSV_HEADER = "EVE_MARKET_SCOUT_WATCHLIST_V1"

# Columns that should sort numerically
NPC_ORDERS_NUMERIC_COLUMNS = {"price_under", "price_over", "current_price", "qty"}


class NPCOrdersTabManager(NPCOrdersSalesMixin):
    """Manages the NPC Orders tab - same functionality as watchlist."""

    def __init__(self, notebook: ttk.Notebook, get_client: Callable = None, set_status: Callable = None):
        self.notebook = notebook
        self.get_client = get_client
        self.set_status = set_status or (lambda x: None)
        
        # NPC orders data
        self.orders: dict[int, WatchlistItem] = {}  # type_id -> WatchlistItem
        self._sell_volumes = None  # Last scan: type_id -> {price: remaining volume}
        self._load_orders()
        
        # Track alert state for tab coloring
        self.has_alerts = False
        self.tab_index = None
        
        # Clipboard for copy/paste (shared via setter)
        self._clipboard_getter = None
        self._clipboard_setter = None
        
        # Skills getter and region for max-buy calc in Add dialog (wired by gui_main)
        self.get_skills: Optional[Callable] = None
        self.region_id: Optional[int] = None
        # Nearest-station-rep calc getters (wired by gui_main). Used by the
        # Add/Edit dialogs to filter buy orders by jumps and to look up the
        # user's standings at the chosen buyer's station for the tax math.
        self.get_origin_system: Optional[Callable] = None
        self.get_esi_standings: Optional[Callable] = None
        
        # Sort state tracking
        self.sort_state: dict[str, bool] = {}  # column -> reverse

        # Auto-tracked sales ledger (per-character JSON, rolls forward).
        # Character name is wired in later by gui_main once auth is available;
        # we start with "unknown" so any pre-auth state stays out of the way.
        self.sales_tracker = NPCSalesTracker(character_name="unknown")

        self._create_tab()

    def set_skills_getter(self, getter: Callable):
        """Set the function used to retrieve current TradingSkills (with standings/overrides)."""
        self.get_skills = getter

    def set_origin_system_getter(self, getter: Callable):
        """Set the function used to retrieve the origin system_id for the
        max-buy calc's jump filter (the scanner's selected sell hub)."""
        self.get_origin_system = getter

    def set_esi_standings_getter(self, getter: Callable):
        """Set the function used to retrieve the live ESIStandings instance,
        so the max-buy calc can look up rep against any corp/faction."""
        self.get_esi_standings = getter

    def set_region_id(self, region_id: int):
        """Set the region used for fetching buy orders in the Add dialog calc."""
        self.region_id = region_id

    def set_clipboard_functions(self, getter: Callable, setter: Callable):
        """Set clipboard getter/setter for cross-tab copy/paste."""
        self._clipboard_getter = getter
        self._clipboard_setter = setter

    def _load_orders(self):
        """Load NPC orders from JSON file."""
        try:
            if os.path.exists(NPC_ORDERS_FILE):
                with open(NPC_ORDERS_FILE, "r") as f:
                    data = json.load(f)
                    for item_data in data.get("items", []):
                        item = watchlist_item_from_dict(item_data)
                        # Clear market data - should only come from fresh scans
                        item.current_price = None
                        item.current_qty = None
                        self.orders[item.type_id] = item
        except Exception as e:
            print(f"Error loading NPC orders: {e}")

    def _save_orders(self):
        """Save NPC orders to JSON file."""
        try:
            items = [asdict(item) for item in self.orders.values()]
            with open(NPC_ORDERS_FILE, "w") as f:
                json.dump({"items": items}, f, indent=2)
        except Exception as e:
            print(f"Error saving NPC orders: {e}")

    def _create_tab(self):
        """Create the NPC Orders tab."""
        self.frame = ttk.Frame(self.notebook)
        self.notebook.add(self.frame, text="NPC Orders")
        
        self.tab_index = self.notebook.index(self.frame)

        # Button bar
        btn_frame = ttk.Frame(self.frame, padding=5)
        btn_frame.pack(fill=tk.X)

        ttk.Button(btn_frame, text="+ Add Item", command=self._show_add_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="+ Bulk Add", command=self._show_bulk_add_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Edit", command=self._edit_selected).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Remove", command=self._remove_selected).pack(side=tk.LEFT, padx=5)
        
        ttk.Separator(btn_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10, pady=2)
        
        ttk.Button(btn_frame, text="Copy", command=self._copy_selected).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Paste", command=self._paste_items).pack(side=tk.LEFT, padx=5)
        
        ttk.Label(btn_frame, text="Ctrl+C/V or right-click", foreground="gray").pack(side=tk.RIGHT, padx=10)

        # Horizontal split: Summary on the left (matches Tracking tab),
        # orders treeview fills the rest.
        content_frame = ttk.Frame(self.frame)
        content_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # Summary pane (left, narrow column)
        self._build_sales_panel(content_frame)

        tree_pane = ttk.Frame(content_frame)
        tree_pane.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Treeview with EXTENDED selection for multi-select
        columns = ("name", "price_under", "price_over", "current_price", "qty", "status", "notes")
        self.tree = ttk.Treeview(
            tree_pane,
            columns=columns,
            show="headings",
            style="Deals.Treeview",
            selectmode="extended"  # Allow multi-select
        )

        # Column headings with sort commands
        self.tree.heading("name", text="Item Name", command=lambda: self._sort_tree("name"))
        self.tree.heading("price_under", text="Price Under", command=lambda: self._sort_tree("price_under"))
        self.tree.heading("price_over", text="Price Over", command=lambda: self._sort_tree("price_over"))
        self.tree.heading("current_price", text="Current Price", command=lambda: self._sort_tree("current_price"))
        self.tree.heading("qty", text="Qty ≤ Price Under", command=lambda: self._sort_tree("qty"))
        self.tree.heading("status", text="Status", command=lambda: self._sort_tree("status"))
        self.tree.heading("notes", text="Notes", command=lambda: self._sort_tree("notes"))

        # Column widths
        self.tree.column("name", width=200, minwidth=150)
        self.tree.column("price_under", width=100, anchor=tk.E)
        self.tree.column("price_over", width=100, anchor=tk.E)
        self.tree.column("current_price", width=100, anchor=tk.E)
        self.tree.column("qty", width=130, anchor=tk.E)
        self.tree.column("status", width=100, anchor=tk.CENTER)
        self.tree.column("notes", width=200)

        # Scrollbars
        vsb = ttk.Scrollbar(tree_pane, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(tree_pane, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # Tags for status colors
        self.tree.tag_configure("alert", foreground="white", background="#228B22")
        self.tree.tag_configure("normal", foreground="black")
        self.tree.tag_configure("no_data", foreground="gray")

        # Context menu
        self.context_menu = tk.Menu(self.frame, tearoff=0)
        self.context_menu.add_command(label="Edit Item", command=self._edit_selected)
        self.context_menu.add_command(label="Remove Item", command=self._remove_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Copy (Ctrl+C)", command=self._copy_selected)
        self.context_menu.add_command(label="Paste (Ctrl+V)", command=self._paste_items)

        self.tree.bind("<Button-3>", self._show_context_menu)
        self.tree.bind("<Double-1>", lambda e: self._edit_selected())
        
        # Keyboard shortcuts
        self.tree.bind("<Control-c>", lambda e: self._copy_selected())
        self.tree.bind("<Control-v>", lambda e: self._paste_items())

        self._refresh_display()

    def _sort_tree(self, col: str):
        """Sort treeview by column when header is clicked."""
        # Toggle sort direction
        reverse = self.sort_state.get(col, False)
        self.sort_state[col] = not reverse

        # Get all items with their values
        items = [(self.tree.set(item, col), item) for item in self.tree.get_children("")]

        if col in NPC_ORDERS_NUMERIC_COLUMNS:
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
            text = self._get_column_title(c)
            self.tree.heading(c, text=text)
        
        arrow = " v" if reverse else " ^"
        self.tree.heading(col, text=self._get_column_title(col) + arrow)

    def _get_column_title(self, col: str) -> str:
        """Get display title for a column."""
        titles = {
            "name": "Item Name",
            "price_under": "Price Under",
            "price_over": "Price Over",
            "current_price": "Current Price",
            "qty": "Qty ≤ Price Under",
            "status": "Status",
            "notes": "Notes"
        }
        return titles.get(col, col)

    def _show_context_menu(self, event):
        """Show right-click context menu."""
        item = self.tree.identify_row(event.y)
        if item:
            # Add to selection if not already selected
            if item not in self.tree.selection():
                self.tree.selection_set(item)
            self.context_menu.post(event.x_root, event.y_root)

    def _copy_selected(self):
        """
        Unified copy to OS clipboard.
        - 1 item: just the name (paste-friendly for EVE).
        - Multiple items: TSV with magic header for round-trip into the app.
        """
        selection = self.tree.selection()
        if not selection:
            self.set_status("No items selected to copy")
            return

        items = []
        for iid in selection:
            try:
                type_id = int(iid)
            except ValueError:
                continue
            if type_id in self.orders:
                items.append(self.orders[type_id])

        if not items:
            self.set_status("No items selected to copy")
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
            self.frame.clipboard_clear()
            self.frame.clipboard_append(text)
            self.frame.update()
            self.set_status(status_msg)
        except tk.TclError as e:
            self.set_status(f"Clipboard error: {e}")

    def _paste_items(self):
        """
        Unified paste from OS clipboard.
        - If our TSV header is detected: restore items with full data.
        - Otherwise: treat clipboard as a list of names and open BulkAddDialog
          pre-filled, which auto-resolves type_ids via ESI.
        """
        try:
            text = self.frame.clipboard_get()
        except tk.TclError:
            self.set_status("Clipboard is empty or not text")
            return

        if not text or not text.strip():
            self.set_status("Clipboard is empty")
            return

        lines = text.split("\n")
        if lines and lines[0].strip() == WATCHLIST_TSV_HEADER:
            self._paste_from_tsv(lines)
        else:
            BulkAddDialog(self.frame, self._on_bulk_add, self.get_client, prefill_text=text)

    def _paste_from_tsv(self, lines):
        """Parse our internal TSV format and restore items with full data."""
        if len(lines) < 3:
            self.set_status("Clipboard format invalid")
            return

        added = 0
        skipped = 0
        # Old exports carried a margin_over column between price_over and
        # notes; detect it via the column header so both layouts paste.
        legacy_margin = "margin_over" in lines[1].split("\t")
        notes_idx = 5 if legacy_margin else 4
        for line in lines[2:]:
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            try:
                type_id = int(parts[0])
            except ValueError:
                continue

            if type_id in self.orders:
                skipped += 1
                continue

            name = parts[1]
            price_under = self._parse_optional_float(parts[2] if len(parts) > 2 else "")
            price_over = self._parse_optional_float(parts[3] if len(parts) > 3 else "")
            notes = parts[notes_idx] if len(parts) > notes_idx else ""

            self.orders[type_id] = WatchlistItem(
                type_id=type_id,
                name=name,
                price_under=price_under,
                price_over=price_over,
                notes=notes,
            )
            added += 1

        if added > 0:
            self._save_orders()
            self._refresh_display()
            self.set_status(f"Pasted {added} item(s)" + (f" ({skipped} already in list)" if skipped else ""))
        else:
            self.set_status("All items already in NPC Orders")

    @staticmethod
    def _parse_optional_float(s):
        """Parse a possibly-empty string into float or None."""
        s = (s or "").strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None

    def _update_tab_color(self):
        """Update tab appearance based on alert status."""
        alert_items = self.get_alert_items()
        alert_count = len(alert_items)
        
        if alert_count > 0:
            self.has_alerts = True
            self.notebook.tab(self.tab_index, text=f"NPC Orders ({alert_count}!)")
        else:
            self.has_alerts = False
            item_count = len(self.orders)
            if item_count > 0:
                self.notebook.tab(self.tab_index, text=f"NPC Orders ({item_count})")
            else:
                self.notebook.tab(self.tab_index, text="NPC Orders")

    def _refresh_display(self):
        """Refresh the treeview with current data."""
        for item in self.tree.get_children():
            self.tree.delete(item)

        for order_item in self.orders.values():
            if self._sell_volumes is not None:
                volumes = self._sell_volumes.get(order_item.type_id, {})
                order_item.current_price = min(volumes, default=None)
                if not volumes:
                    order_item.current_qty = 0
                elif order_item.price_under is None:
                    order_item.current_qty = None
                else:
                    order_item.current_qty = sum(
                        qty for price, qty in volumes.items()
                        if price <= order_item.price_under)
            self._insert_item(order_item)

        self._update_tab_color()
        self._refresh_sales_panel()

    def _insert_item(self, item: WatchlistItem):
        """Insert an item into the tree."""
        price_under = f"{item.price_under:,.0f}" if item.price_under else "-"
        price_over = f"{item.price_over:,.0f}" if item.price_over else "-"

        # Distinguish "no listings" (qty=0) from "never scanned" (qty=None)
        if item.current_price:
            current = f"{item.current_price:,.0f}"
            qty = f"{item.current_qty:,}" if item.current_qty is not None else "-"
        elif item.current_qty == 0:
            current = "No listings"
            qty = "0"
        else:
            current = "No data"
            qty = "-"
        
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
                tag = "alert"
        else:
            tag = "no_data"

        self.tree.insert("", tk.END, iid=str(item.type_id), values=(
            item.name,
            price_under,
            price_over,
            current,
            qty,
            status,
            item.notes[:30] + "..." if len(item.notes) > 30 else item.notes
        ), tags=(tag,))

    def _get_selected_type_id(self) -> Optional[int]:
        """Get type_id of first selected item."""
        selection = self.tree.selection()
        if selection:
            return int(selection[0])
        return None

    def _nearest_calc_kwargs(self) -> dict:
        """Common kwargs for Add/Edit dialogs that enable the nearest-station
        rep-aware max-buy calc. Used everywhere we open a dialog from this
        tab so all entry points behave consistently."""
        return {
            "nearest_station_mode": True,
            "get_origin_system": self.get_origin_system,
            "get_esi_standings": self.get_esi_standings,
        }

    def _show_add_dialog(self):
        """Show dialog to add new item."""
        AddItemDialog(
            self.frame,
            self._on_add_item,
            self.get_client,
            get_skills=self.get_skills,
            region_id=self.region_id,
            **self._nearest_calc_kwargs(),
        )

    def _show_bulk_add_dialog(self):
        """Show dialog to bulk add items."""
        BulkAddDialog(self.frame, self._on_bulk_add, self.get_client)

    def _on_add_item(self, type_id: int, name: str, conditions: dict):
        """Callback when item is added."""
        if type_id in self.orders:
            item = self.orders[type_id]
            item.price_under = conditions.get("price_under")
            item.price_over = conditions.get("price_over")
            item.notes = conditions.get("notes", "")
        else:
            self.orders[type_id] = WatchlistItem(
                type_id=type_id,
                name=name,
                price_under=conditions.get("price_under"),
                price_over=conditions.get("price_over"),
                notes=conditions.get("notes", "")
            )
        
        self._save_orders()
        self._refresh_display()
        self.set_status(f"Added to NPC Orders: {name}")

    def _on_bulk_add(self, items: list[dict]):
        """Callback when items are bulk added."""
        added = 0
        for item_data in items:
            type_id = item_data["type_id"]
            name = item_data["name"]
            
            if type_id not in self.orders:
                self.orders[type_id] = WatchlistItem(
                    type_id=type_id,
                    name=name
                )
                added += 1
        
        self._save_orders()
        self._refresh_display()
        self.set_status(f"Added {added} items to NPC Orders")

    def _edit_selected(self):
        """Edit the selected item."""
        type_id = self._get_selected_type_id()
        if type_id and type_id in self.orders:
            item = self.orders[type_id]
            EditItemDialog(
                self.frame, item, self._on_edit_item,
                get_client=self.get_client,
                get_skills=self.get_skills,
                region_id=self.region_id,
                show_max_buy_calc=True,
                **self._nearest_calc_kwargs(),
            )

    def _on_edit_item(self, type_id: int, conditions: dict):
        """Callback when item is edited."""
        if type_id in self.orders:
            item = self.orders[type_id]
            item.price_under = conditions.get("price_under")
            item.price_over = conditions.get("price_over")
            item.notes = conditions.get("notes", "")

            self._save_orders()
            self._refresh_display()

    def _remove_selected(self):
        """Remove selected items."""
        selection = self.tree.selection()
        if not selection:
            return
        
        removed = 0
        for iid in selection:
            type_id = int(iid)
            if type_id in self.orders:
                del self.orders[type_id]
                removed += 1
        
        if removed > 0:
            self._save_orders()
            self._refresh_display()
            self.set_status(f"Removed {removed} item(s) from NPC Orders")

    def add_from_deal(self, type_id: int, name: str, current_price: float = None):
        """Add item from deals context menu."""
        if type_id in self.orders:
            item = self.orders[type_id]
            EditItemDialog(
                self.frame, item, self._on_edit_item,
                get_client=self.get_client,
                get_skills=self.get_skills,
                region_id=self.region_id,
                show_max_buy_calc=True,
                **self._nearest_calc_kwargs(),
            )
        else:
            temp_item = WatchlistItem(
                type_id=type_id,
                name=name,
                current_price=current_price
            )
            AddItemDialog(
                self.frame,
                self._on_add_item,
                self.get_client,
                prefill=temp_item,
                get_skills=self.get_skills,
                region_id=self.region_id,
                **self._nearest_calc_kwargs(),
            )

    def update_from_local_orders(self, orders: list[dict]):
        """Cache local sell volume by price so threshold edits recalculate totals."""
        if not self.orders:
            return

        sell_volumes = {}
        tracked = self.orders  # only tracked types matter (UI-thread cost)
        for order in orders:
            type_id = order["type_id"]
            if type_id not in tracked or order.get("is_buy_order"):
                continue
            volumes = sell_volumes.setdefault(type_id, {})
            price = order["price"]
            volumes[price] = volumes.get(price, 0) + order.get("volume_remain", 0)

        self._sell_volumes = sell_volumes
        self._refresh_display()

    def get_alert_items(self) -> list[WatchlistItem]:
        """Get items that have triggered alerts."""
        alerts = []
        for item in self.orders.values():
            if item.current_price:
                if item.price_under and item.current_price <= item.price_under:
                    alerts.append(item)
                elif item.price_over and item.current_price >= item.price_over:
                    alerts.append(item)
        return alerts
