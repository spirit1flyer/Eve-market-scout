"""Persistent watchlist tab for EVE Market Scout.

Features:
- Add items by name (ESI search or local cache)
- Bulk add from pasted fitting/market format
- Set custom alert conditions per item (price under X, price over Y)
- Persist watchlist to JSON
- Right-click to edit/remove items
- Green tab + row highlighting when alerts trigger
- Multi-select with copy/paste to NPC Orders tab
- User-defined categories (multi-tag) shown as sub-tabs

Structure:
- `WatchlistTreePanel` (gui_watchlist_panel.py) owns one filtered table view
  (the treeview + sorting + context menu + clipboard-copy). It is the per-sub-tab unit. All data
  mutation is delegated back to the manager so an edit/remove in one tab
  refreshes every tab the item appears in.
- `WatchlistTabManager` owns the data (the watchlist dict + category list),
  persistence, the add/edit/remove dialogs, and fans scan updates out to all
  panels. It is the public face used by the rest of the app.
- `WatchlistCategoriesMixin` (gui_watchlist_categories.py) gives the manager
  its category data, sub-tabs and tagging actions.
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
from gui.watchlist.gui_watchlist_categories import WatchlistCategoriesMixin
from gui.watchlist.gui_watchlist_panel import (
    UNCATEGORIZED,
    WATCHLIST_TSV_HEADER,
    WatchlistTreePanel,
)
from core.sound_manager import get_data_dir


# Watchlist persistence file - use centralized data directory
WATCHLIST_FILE = str(get_data_dir() / "watchlist.json")


class WatchlistTabManager(WatchlistCategoriesMixin):
    """Manages the persistent watchlist tab: data, persistence, dialogs, and
    the set of `WatchlistTreePanel`s (one per sub-tab)."""

    def __init__(self, notebook: ttk.Notebook, get_client: Callable = None, set_status: Callable = None):
        self.notebook = notebook
        self.get_client = get_client  # Function to get ESIClient for searching
        self.set_status = set_status or (lambda x: None)
        self.get_skills = None  # Function to get TradingSkills for fee calculations
        self.region_id = None  # Current hub's region_id for max buy calculator

        # Watchlist data
        self.watchlist: dict[int, WatchlistItem] = {}  # type_id -> WatchlistItem
        self.categories: list[str] = []  # ordered user-defined category names (sub-tab order)
        self._load_watchlist()

        # Transient: type_id -> system name of the cheapest current listing,
        # rebuilt each scan. With Hub Only off this points at wherever the
        # cheapest order actually is. Not persisted.
        self._current_system: dict[int, str] = {}

        # Track alert state for tab coloring
        self.has_alerts = False
        self.tab_index = None  # Will be set after tab is created

        # Clipboard for copy/paste (shared via setter)
        self._clipboard_getter = None
        self._clipboard_setter = None

        # Stock market tab reference (set by gui_main after creation)
        self.stock_market_tab = None

        # Panels: one WatchlistTreePanel per sub-tab in the category sub-notebook
        # (All, Uncategorized, then one per user category), kept in tab order.
        self._panels: list[WatchlistTreePanel] = []
        self._active_panel: Optional[WatchlistTreePanel] = None

        self._create_tab()

    def set_clipboard_functions(self, getter: Callable, setter: Callable):
        """Set clipboard getter/setter for cross-tab copy/paste."""
        self._clipboard_getter = getter
        self._clipboard_setter = setter

    def set_skills_getter(self, getter: Callable):
        """Set function to retrieve current TradingSkills for fee calculations."""
        self.get_skills = getter

    def set_region_id(self, region_id: int):
        """Update region_id when hub changes (for max buy calculator)."""
        self.region_id = region_id

    def _load_watchlist(self):
        """Load watchlist from JSON file."""
        try:
            if os.path.exists(WATCHLIST_FILE):
                with open(WATCHLIST_FILE, "r") as f:
                    data = json.load(f)
                    self.categories = list(data.get("categories", []))
                    for item_data in data.get("items", []):
                        item = watchlist_item_from_dict(item_data)
                        # Clear market data - should only come from fresh scans
                        old_price = item.current_price
                        item.current_price = None
                        item.current_qty = None
                        print(f"[Watchlist] Loaded '{item.name}': cleared price {old_price} -> None")
                        self.watchlist[item.type_id] = item
                    # Reconcile: surface any category referenced by an item but
                    # missing from the ordered list (e.g. hand-edited file) so
                    # its tab still appears.
                    for item in self.watchlist.values():
                        for c in item.categories:
                            if c not in self.categories:
                                self.categories.append(c)
        except Exception as e:
            print(f"Error loading watchlist: {e}")

    def _save_watchlist(self):
        """Save watchlist to JSON file."""
        try:
            items = [asdict(item) for item in self.watchlist.values()]
            with open(WATCHLIST_FILE, "w") as f:
                json.dump({"categories": self.categories, "items": items}, f, indent=2)
        except Exception as e:
            print(f"Error saving watchlist: {e}")

    # --- tab + panels -------------------------------------------------------

    def _create_tab(self):
        """Create the watchlist tab."""
        self.frame = ttk.Frame(self.notebook)
        self.notebook.add(self.frame, text="Watchlist")

        # Store tab index for later color updates
        self.tab_index = self.notebook.index(self.frame)

        # Button bar
        btn_frame = ttk.Frame(self.frame, padding=5)
        btn_frame.pack(fill=tk.X)

        ttk.Button(btn_frame, text="+ Add Item", command=self._show_add_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="+ Bulk Add", command=self._show_bulk_add_dialog).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Edit", command=self._edit_active).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Remove", command=self._remove_active).pack(side=tk.LEFT, padx=5)

        ttk.Separator(btn_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10, pady=2)

        ttk.Button(btn_frame, text="Copy", command=self._copy_active).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Paste", command=self.paste_items).pack(side=tk.LEFT, padx=5)

        ttk.Separator(btn_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10, pady=2)

        ttk.Button(btn_frame, text="+ Category", command=self._on_add_category_button).pack(side=tk.LEFT, padx=5)

        ttk.Label(btn_frame, text="Ctrl+C/V or right-click", foreground="gray").pack(side=tk.RIGHT, padx=10)

        # Category sub-tabs. "All" + "Uncategorized" are always present; one tab
        # per user category follows. Each tab hosts its own WatchlistTreePanel.
        # Right-click a category tab to rename/delete it.
        self.sub_notebook = ttk.Notebook(self.frame)
        self.sub_notebook.pack(fill=tk.BOTH, expand=True)
        self.sub_notebook.bind("<<NotebookTabChanged>>", self._on_subtab_changed)
        self.sub_notebook.bind("<Button-3>", self._on_subtab_right_click)

        self._add_panel_tab("All", None)
        self._add_panel_tab("Uncategorized", UNCATEGORIZED)
        for cat in self.categories:
            self._add_panel_tab(cat, cat)

        self._active_panel = self._panels[0] if self._panels else None

        # Initial display
        self.refresh_all()

    def items_for_panel(self, category) -> list[WatchlistItem]:
        """Items a panel should show.

        None = the 'All' view (every item); UNCATEGORIZED = items with no tags;
        a str = items carrying that category.
        """
        if category is None:
            return list(self.watchlist.values())
        if category is UNCATEGORIZED:
            return [it for it in self.watchlist.values() if not it.categories]
        return [it for it in self.watchlist.values() if category in it.categories]

    def system_name_for(self, type_id: int) -> str:
        """System of the cheapest current listing for an item ('' if none)."""
        return self._current_system.get(type_id, "")

    def refresh_all(self):
        """Repopulate every panel, refresh sub-tab badges, recolor the tab."""
        for panel in self._panels:
            panel.refresh()
        self._update_subtab_titles()
        self._update_tab_color()

    # --- button-bar delegators (act on the active sub-tab) ------------------

    def _edit_active(self):
        if self._active_panel:
            self._active_panel.edit_selected()

    def _remove_active(self):
        if self._active_panel:
            self._active_panel.remove_selected()

    def _copy_active(self):
        if self._active_panel:
            self._active_panel.copy_selected()

    # --- clipboard / paste --------------------------------------------------

    def paste_items(self):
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
            # Treat as plain list of names - delegate to BulkAddDialog
            BulkAddDialog(self.frame, self._on_bulk_add, self.get_client, prefill_text=text)

    def _paste_from_tsv(self, lines):
        """Parse our internal TSV format and restore items with full data."""
        if len(lines) < 3:
            self.set_status("Clipboard format invalid")
            return

        added = 0
        skipped = 0
        # lines[0] = magic header, lines[1] = column header, lines[2:] = data.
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

            if type_id in self.watchlist:
                skipped += 1
                continue

            name = parts[1]
            price_under = self._parse_optional_float(parts[2] if len(parts) > 2 else "")
            price_over = self._parse_optional_float(parts[3] if len(parts) > 3 else "")
            notes = parts[notes_idx] if len(parts) > notes_idx else ""

            self.watchlist[type_id] = WatchlistItem(
                type_id=type_id,
                name=name,
                price_under=price_under,
                price_over=price_over,
                notes=notes,
                categories=self._default_categories_for_new(),
            )
            added += 1

        if added > 0:
            self._save_watchlist()
            self.refresh_all()
            self.set_status(f"Pasted {added} item(s)" + (f" ({skipped} already in list)" if skipped else ""))
        else:
            self.set_status("All items already in watchlist")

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

    # --- selection-driven actions (called by panels with explicit ids) ------

    def show_price_history(self, type_id: Optional[int]):
        """Show price history graph for the given watchlist item."""
        if type_id is None or type_id not in self.watchlist:
            return

        item = self.watchlist[type_id]

        region_id = self.region_id
        if not region_id:
            from core.config import get_hub_config, DEFAULT_HUB
            region_id = get_hub_config(DEFAULT_HUB)["region_id"]

        from analytics.graphing import show_price_graph
        show_price_graph(
            parent=self.frame,
            type_id=type_id,
            type_name=item.name,
            region_id=region_id,
            profiles=None,
        )

    def add_to_stock_market(self, type_id: Optional[int]):
        """Add the given item to stock market portfolio."""
        if type_id is None:
            return

        watchlist_item = self.watchlist.get(type_id)
        if not watchlist_item:
            return

        if self.stock_market_tab:
            from core.config import get_hub_config, DEFAULT_HUB
            hub_config = get_hub_config(DEFAULT_HUB)

            self.stock_market_tab.add_item_from_external(
                type_id=watchlist_item.type_id,
                region_id=self.region_id or hub_config["region_id"],
                station_id=hub_config["station_id"],
                type_name=watchlist_item.name
            )

    def open_edit(self, type_id: Optional[int]):
        """Open the edit dialog for the given watchlist item."""
        if type_id and type_id in self.watchlist:
            item = self.watchlist[type_id]
            EditItemDialog(self.frame, item, self._on_edit_item)

    def remove_type_ids(self, type_ids: list[int]):
        """Remove the given items from the watchlist entirely."""
        if not type_ids:
            return

        removed = 0
        for type_id in type_ids:
            if type_id in self.watchlist:
                del self.watchlist[type_id]
                removed += 1

        if removed > 0:
            self._save_watchlist()
            self.refresh_all()
            self.set_status(f"Removed {removed} item(s) from watchlist")

    # --- alert tab coloring -------------------------------------------------

    def _update_tab_color(self):
        """Update tab appearance based on alert status."""
        alert_items = self.get_alert_items()
        alert_count = len(alert_items)

        if alert_count > 0:
            self.has_alerts = True
            # Update tab text with alert count and use green styling
            self.notebook.tab(self.tab_index, text=f"Watchlist ({alert_count}!)")
        else:
            self.has_alerts = False
            item_count = len(self.watchlist)
            if item_count > 0:
                self.notebook.tab(self.tab_index, text=f"Watchlist ({item_count})")
            else:
                self.notebook.tab(self.tab_index, text="Watchlist")

    # --- add / edit dialogs -------------------------------------------------

    def _show_add_dialog(self):
        """Show dialog to add new item to watchlist."""
        AddItemDialog(self.frame, self._on_add_item, self.get_client, get_skills=self.get_skills, region_id=self.region_id)

    def _show_bulk_add_dialog(self):
        """Show dialog to bulk add items from pasted text."""
        BulkAddDialog(self.frame, self._on_bulk_add, self.get_client)

    def _on_add_item(self, type_id: int, name: str, conditions: dict):
        """Callback when item is added from dialog."""
        if type_id in self.watchlist:
            # Update existing
            item = self.watchlist[type_id]
            item.price_under = conditions.get("price_under")
            item.price_over = conditions.get("price_over")
            item.notes = conditions.get("notes", "")
        else:
            # Create new (lands in the active sub-tab's category, if any)
            self.watchlist[type_id] = WatchlistItem(
                type_id=type_id,
                name=name,
                price_under=conditions.get("price_under"),
                price_over=conditions.get("price_over"),
                notes=conditions.get("notes", ""),
                categories=self._default_categories_for_new(),
            )

        self._save_watchlist()
        self.refresh_all()
        self.set_status(f"Added to watchlist: {name}")

    def _on_bulk_add(self, items: list[dict]):
        """Callback when items are bulk added."""
        added = 0
        for item_data in items:
            type_id = item_data["type_id"]
            name = item_data["name"]

            if type_id not in self.watchlist:
                self.watchlist[type_id] = WatchlistItem(
                    type_id=type_id,
                    name=name,
                    categories=self._default_categories_for_new(),
                )
                added += 1

        self._save_watchlist()
        self.refresh_all()
        self.set_status(f"Added {added} items to watchlist")

    def _on_edit_item(self, type_id: int, conditions: dict):
        """Callback when item is edited."""
        if type_id in self.watchlist:
            item = self.watchlist[type_id]
            item.price_under = conditions.get("price_under")
            item.price_over = conditions.get("price_over")
            item.notes = conditions.get("notes", "")

            self._save_watchlist()
            self.refresh_all()

    def add_from_deal(self, type_id: int, name: str, current_price: float = None):
        """Add item to watchlist from deals context menu (pre-populated)."""
        # If already in watchlist, just edit it
        if type_id in self.watchlist:
            item = self.watchlist[type_id]
            EditItemDialog(self.frame, item, self._on_edit_item)
        else:
            # Create with pre-filled data, open edit dialog
            temp_item = WatchlistItem(
                type_id=type_id,
                name=name,
                current_price=current_price
            )
            AddItemDialog(self.frame, self._on_add_item, self.get_client, prefill=temp_item, get_skills=self.get_skills, region_id=self.region_id)

    # --- scan update --------------------------------------------------------

    def update_from_local_orders(self, orders: list[dict]):
        """
        Update watchlist prices from local hub market orders.
        Called after each scan with the raw order data.
        """
        import time as _pt
        _pt0 = _pt.perf_counter()
        if not self.watchlist:
            return

        # Build lookup: type_id -> (lowest sell price, quantity at that price)
        _ts = _pt.perf_counter()
        sell_data = {}  # type_id -> {"price": float, "qty": int, "system_id": int}
        watched = self.watchlist  # only watched types matter (UI-thread cost)
        for order in orders:
            type_id = order["type_id"]
            if type_id not in watched or order.get("is_buy_order"):
                continue

            price = order["price"]
            volume = order.get("volume_remain", 0)

            if type_id not in sell_data or price < sell_data[type_id]["price"]:
                # New lowest price - reset quantity, remember its system
                sell_data[type_id] = {"price": price, "qty": volume,
                                      "system_id": order.get("system_id")}
            elif price == sell_data[type_id]["price"]:
                # Same price - accumulate quantity
                sell_data[type_id]["qty"] += volume
        _step_scan = _pt.perf_counter() - _ts

        # Update watchlist items. Also resolve the cheapest listing's system
        # name (the scan just populated client.system_cache for these systems).
        _ts = _pt.perf_counter()
        client = self.get_client() if self.get_client else None
        sys_cache = getattr(client, "system_cache", {}) if client is not None else {}
        self._current_system = {}
        updated = 0
        for type_id, item in self.watchlist.items():
            if type_id in sell_data:
                item.current_price = sell_data[type_id]["price"]
                item.current_qty = sell_data[type_id]["qty"]
                sid = sell_data[type_id].get("system_id")
                if sid:
                    name = sys_cache.get(sid, {}).get("name") or ""
                    if name:
                        self._current_system[type_id] = name
                updated += 1
            else:
                # No sell orders for this item - clear stale data
                # Use qty=0 to distinguish "no listings" from "never scanned"
                item.current_price = None
                item.current_qty = 0
        _step_apply = _pt.perf_counter() - _ts

        # Refresh display to show new prices and trigger alerts
        _ts = _pt.perf_counter()
        self.refresh_all()
        _step_refresh = _pt.perf_counter() - _ts
        _pt_total = _pt.perf_counter() - _pt0
        print(
            f"[PerfTimer] WatchlistTabManager.update_from_local_orders "
            f"total={_pt_total*1000:.0f}ms orders={len(orders)} watchlist_items={len(self.watchlist)} "
            f"scan_orders={_step_scan*1000:.0f}ms apply={_step_apply*1000:.0f}ms refresh_display={_step_refresh*1000:.0f}ms"
        )

        # Check for alerts
        alerts = self.get_alert_items()
        if alerts:
            self.set_status(f"Watchlist: {len(alerts)} alert(s)!")

    @staticmethod
    def _is_alerting(item: WatchlistItem) -> bool:
        """True if any of the item's alert conditions are currently met."""
        if not item.current_price:
            return False
        if item.price_under and item.current_price <= item.price_under:
            return True
        if item.price_over and item.current_price >= item.price_over:
            return True
        return False

    def get_alert_items(self) -> list[WatchlistItem]:
        """Get items that have triggered alerts."""
        return [item for item in self.watchlist.values() if self._is_alerting(item)]
