"""Row actions for the Stock Market Holdings panel.

Mixed into `HoldingsPanel` (gui_stockmarket_holdings.py): double-click graph,
right-click menu handlers, and the toolbar's Add Inventory / Remove.

Host class contract (attributes the mixin uses):
    self.frame           : the panel's frame (dialog parent)
    self.tree            : the holdings Treeview, row iid = type_id
    self.context_menu    : tk.Menu posted on right-click
    self.holdings        : HoldingsManager
    self.profiles        : ProfileManager
    self.region_id       : int
    self.set_status      : Callable[[str], None]
    self.refresh_display : Callable[[], None]
"""

from tkinter import messagebox, simpledialog

from gui.stockmarket.gui_stockmarket_holdings_dialogs import (
    RecordPurchaseDialog, RecordSaleDialog, HoldingDetailsDialog
)


class HoldingsActionsMixin:
    """Right-click, double-click and toolbar actions."""

    def _on_double_click(self, event):
        """Handle double-click to open price history graph."""
        selected = self.tree.selection()
        if not selected:
            return

        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if not entry:
            return

        # Open price graph (same pattern as risk panels)
        from analytics.graphing import show_price_graph
        show_price_graph(
            self.frame,
            type_id=type_id,
            type_name=entry.type_name,
            region_id=self.region_id,
            profiles=self.profiles,
        )
    
    def _on_right_click(self, event):
        """Show context menu."""
        item = self.tree.identify_row(event.y)
        if item:
            if item not in self.tree.selection():
                self.tree.selection_set(item)
            self.context_menu.post(event.x_root, event.y_root)

    # === Context Menu Actions ===
    
    def _on_view_details(self):
        """Show details dialog for selected item."""
        selected = self.tree.selection()
        if not selected:
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if entry:
            HoldingDetailsDialog(self.frame, entry.type_name, entry)
    
    def _on_record_purchase(self):
        """Record a manual purchase."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select Item", "Select an item to record a purchase.")
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if not entry:
            return
        
        def on_save(tid: int, qty: int, price: float):
            self.holdings.add_inventory(tid, entry.type_name, qty, price)
            self.refresh_display()
            self.set_status(f"Recorded purchase: {qty}x {entry.type_name} @ {price:,.2f}")
        
        RecordPurchaseDialog(
            self.frame,
            type_id=type_id,
            type_name=entry.type_name,
            current_qty=entry.quantity_held,
            current_avg_cost=entry.average_cost,
            on_save=on_save
        )
    
    def _on_record_sale(self):
        """Record a manual sale."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select Item", "Select an item to record a sale.")
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if not entry:
            return
        
        if entry.quantity_held <= 0:
            messagebox.showinfo("No Holdings", f"You don't hold any {entry.type_name} to sell.")
            return
        
        def on_save(tid: int, qty: int, price: float):
            self.holdings.record_sale(tid, qty, price)
            self.refresh_display()
            self.set_status(f"Recorded sale: {qty}x {entry.type_name} @ {price:,.2f}")
        
        RecordSaleDialog(
            self.frame,
            type_id=type_id,
            type_name=entry.type_name,
            current_qty=entry.quantity_held,
            current_avg_cost=entry.average_cost,
            on_save=on_save
        )
    
    def _on_add_inventory(self):
        """Add inventory dialog."""
        selected = self.tree.selection()
        
        if selected:
            type_id = int(selected[0])
            entry = self.holdings.get_item(type_id)
            if entry:
                # Use the purchase dialog for existing items
                self._on_record_purchase()
                return
        
        # No selection - prompt for item
        self.set_status("Select an item first, or add via Discovery scanner")
    
    def _on_set_avg_cost(self):
        """Set average cost for selected item."""
        selected = self.tree.selection()
        if not selected:
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if not entry:
            return
        
        cost_str = simpledialog.askstring(
            "Set Average Cost",
            f"New average cost for {entry.type_name}:",
            initialvalue=f"{entry.average_cost:.2f}",
            parent=self.frame
        )
        if not cost_str:
            return
        
        try:
            new_cost = float(cost_str.replace(",", ""))
        except ValueError:
            messagebox.showerror("Error", "Invalid cost")
            return
        
        self.holdings.set_average_cost(type_id, new_cost)
        self.refresh_display()
        self.set_status(f"Updated avg cost for {entry.type_name}")
    
    def _on_set_quantity(self):
        """Set quantity for selected item."""
        selected = self.tree.selection()
        if not selected:
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        if not entry:
            return
        
        qty_str = simpledialog.askstring(
            "Set Quantity",
            f"New quantity for {entry.type_name}:",
            initialvalue=str(entry.quantity_held),
            parent=self.frame
        )
        if not qty_str:
            return
        
        try:
            new_qty = int(qty_str.replace(",", ""))
        except ValueError:
            messagebox.showerror("Error", "Invalid quantity")
            return
        
        self.holdings.set_quantity(type_id, new_qty)
        self.refresh_display()
        self.set_status(f"Updated quantity for {entry.type_name}")
    
    def _on_remove(self):
        """Remove selected items."""
        selected = self.tree.selection()
        if not selected:
            return
        
        if len(selected) > 1:
            msg = f"Remove {len(selected)} items from holdings?"
        else:
            entry = self.holdings.get_item(int(selected[0]))
            name = entry.type_name if entry else "item"
            msg = f"Remove {name} from holdings?"
        
        if not messagebox.askyesno("Confirm Remove", msg):
            return
        
        for iid in selected:
            self.holdings.remove(int(iid))
        
        self.refresh_display()
        self.set_status(f"Removed {len(selected)} item(s)")
    
    def _on_copy_name(self):
        """Copy item name to clipboard."""
        selected = self.tree.selection()
        if not selected:
            return
        
        item = self.tree.item(selected[0])
        name = item["values"][2]  # Name is now at index 2 (after signal + LI)
        
        self.frame.clipboard_clear()
        self.frame.clipboard_append(name)
        self.set_status(f"Copied: {name}")
    
    def _on_show_indicator_details(self):
        """Show leading indicator details for the selected holding."""
        selected = self.tree.selection()
        if not selected:
            return
        
        type_id = int(selected[0])
        entry = self.holdings.get_item(type_id)
        type_name = entry.type_name if entry else f"Type {type_id}"
        
        try:
            from analytics import leading_indicators_storage
            cache = leading_indicators_storage.load_for_region(
                self.region_id
            )
            result = cache.get(type_id)
        except Exception as e:
            print(f"[Holdings] LI details lookup error: {e}")
            result = None
        
        from gui.gui_indicator_help import show_indicator_details_dialog
        show_indicator_details_dialog(self.frame, type_name, result, type_id, self.region_id)
    
    def _on_indicator_help(self):
        """Show the general indicator reference dialog."""
        from gui.gui_indicator_help import show_indicator_help_dialog
        show_indicator_help_dialog(self.frame)
