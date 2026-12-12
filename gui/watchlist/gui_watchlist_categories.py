"""Watchlist categories: the tag data layer, the sub-tabs and tagging actions.

Mixed into `WatchlistTabManager` (gui_watchlist.py), which owns the data.

Host class contract (attributes/methods the mixin uses):
    self.watchlist        : dict[int, WatchlistItem]
    self.categories       : list[str], sub-tab order
    self.frame            : the Watchlist tab's frame (dialog parent)
    self.sub_notebook     : ttk.Notebook hosting one tab per panel
    self._panels          : list[WatchlistTreePanel], in tab order
    self._active_panel    : Optional[WatchlistTreePanel]
    self._save_watchlist(), self.refresh_all(), self.items_for_panel(),
    self._is_alerting()
"""

import tkinter as tk
from tkinter import ttk
from typing import Optional

from gui.watchlist.gui_watchlist_panel import UNCATEGORIZED, WatchlistTreePanel


class WatchlistCategoriesMixin:
    """Category data, sub-tab management and tagging for the watchlist tab."""

    # --- Category management (data layer) -----------------------------------
    # Categories are user-defined tags; an item may carry several. The ordered
    # `self.categories` list drives sub-tab order and lets empty tabs persist.

    def add_category(self, name: str) -> bool:
        """Create a new category. Returns False on empty/duplicate name."""
        name = (name or "").strip()
        if not name or name in self.categories:
            return False
        self.categories.append(name)
        self._save_watchlist()
        return True

    def rename_category(self, old: str, new: str) -> bool:
        """Rename a category, retagging every item that carries it."""
        new = (new or "").strip()
        if old not in self.categories or not new:
            return False
        if new != old and new in self.categories:
            return False  # would collide with an existing category
        self.categories[self.categories.index(old)] = new
        for item in self.watchlist.values():
            if old in item.categories:
                item.categories = [new if c == old else c for c in item.categories]
        self._save_watchlist()
        return True

    def delete_category(self, name: str) -> bool:
        """Delete a category. Items are kept (untagged), never removed."""
        if name not in self.categories:
            return False
        self.categories.remove(name)
        for item in self.watchlist.values():
            if name in item.categories:
                item.categories = [c for c in item.categories if c != name]
        self._save_watchlist()
        return True

    def tag_item(self, type_id: int, category: str) -> None:
        """Add a category tag to an item (no-op if absent/already tagged)."""
        item = self.watchlist.get(type_id)
        if item and category in self.categories and category not in item.categories:
            item.categories.append(category)
            self._save_watchlist()

    def untag_item(self, type_id: int, category: str) -> None:
        """Remove a category tag from an item (no-op if not tagged)."""
        item = self.watchlist.get(type_id)
        if item and category in item.categories:
            item.categories = [c for c in item.categories if c != category]
            self._save_watchlist()

    # --- sub-tab management -------------------------------------------------

    def _panel_label(self, category) -> str:
        """Base (badge-free) label for a panel's sub-tab."""
        if category is None:
            return "All"
        if category is UNCATEGORIZED:
            return "Uncategorized"
        return category

    def _add_panel_tab(self, label: str, category) -> "WatchlistTreePanel":
        """Create a sub-tab + its panel, append both, and populate it."""
        frame = ttk.Frame(self.sub_notebook)
        panel = WatchlistTreePanel(frame, self, category=category)
        self._panels.append(panel)            # append before .add so the
        self.sub_notebook.add(frame, text=label)  # TabChanged event finds it
        panel.refresh()
        self._update_subtab_titles()
        return panel

    def _select_category(self, category) -> None:
        """Select the sub-tab for `category` (fallback: the first/All tab)."""
        for panel in self._panels:
            if panel.category is category or panel.category == category:
                self.sub_notebook.select(panel.parent)
                self._active_panel = panel
                return
        if self._panels:
            self.sub_notebook.select(self._panels[0].parent)
            self._active_panel = self._panels[0]

    def _panel_at_index(self, idx: int) -> Optional["WatchlistTreePanel"]:
        if 0 <= idx < len(self._panels):
            return self._panels[idx]
        return None

    def _on_subtab_changed(self, event=None) -> None:
        """Track the active panel so the button bar targets the visible tab."""
        try:
            idx = self.sub_notebook.index(self.sub_notebook.select())
        except tk.TclError:
            return
        panel = self._panel_at_index(idx)
        if panel is not None:
            self._active_panel = panel

    def _on_subtab_right_click(self, event) -> None:
        """Right-click a category tab to rename/delete it."""
        try:
            idx = self.sub_notebook.index(f"@{event.x},{event.y}")
        except tk.TclError:
            return
        panel = self._panel_at_index(idx)
        if panel is None or panel.category is None or panel.category is UNCATEGORIZED:
            return  # All / Uncategorized aren't editable
        category = panel.category
        menu = tk.Menu(self.frame, tearoff=0)
        menu.add_command(label=f"Rename '{category}'…",
                         command=lambda c=category: self._rename_category_interactive(c))
        menu.add_command(label=f"Delete '{category}'…",
                         command=lambda c=category: self._delete_category_interactive(c))
        menu.tk_popup(event.x_root, event.y_root)

    def _create_category_via_prompt(self) -> Optional[str]:
        """Prompt for a category name; create it (+ its tab) if new.

        Returns the canonical name (existing or newly created), or None if the
        prompt was cancelled / blank.
        """
        from tkinter import simpledialog
        name = simpledialog.askstring("New Category", "Category name:", parent=self.frame)
        if name is None:
            return None
        name = name.strip()
        if not name:
            return None
        if name in self.categories:
            return name  # already exists; its tab is already present
        self.add_category(name)
        self._add_panel_tab(name, name)
        return name

    def _on_add_category_button(self) -> None:
        """'+ Category' button: create a category and switch to its tab."""
        name = self._create_category_via_prompt()
        if name:
            self._select_category(name)

    def _rename_category_interactive(self, category: str) -> None:
        from tkinter import simpledialog, messagebox
        new = simpledialog.askstring("Rename Category", "New name:",
                                     initialvalue=category, parent=self.frame)
        if new is None:
            return
        new = new.strip()
        if not new or new == category:
            return
        if not self.rename_category(category, new):
            messagebox.showinfo("Rename Category",
                                f"Could not rename to '{new}' (blank or already exists).",
                                parent=self.frame)
            return
        for panel in self._panels:
            if panel.category == category:
                panel.category = new
                self.sub_notebook.tab(panel.parent, text=new)
                break
        self.refresh_all()

    def _delete_category_interactive(self, category: str) -> None:
        from tkinter import messagebox
        if not messagebox.askyesno(
            "Delete Category",
            f"Delete category '{category}'?\n\nItems stay in the watchlist; they "
            f"just lose this tag (and fall back to Uncategorized if untagged).",
            parent=self.frame,
        ):
            return
        self.delete_category(category)  # data layer untags items
        self._remove_panel_tab(category)
        self.refresh_all()

    def _remove_panel_tab(self, category) -> None:
        """Forget + destroy the sub-tab for `category`; select All."""
        for panel in list(self._panels):
            if panel.category == category:
                self.sub_notebook.forget(panel.parent)
                panel.parent.destroy()
                self._panels.remove(panel)
                break
        self._select_category(None)

    def _update_subtab_titles(self) -> None:
        """Badge each sub-tab with its own alert count (the secondary flag)."""
        if not getattr(self, "sub_notebook", None):
            return
        for panel in self._panels:
            alert_n = sum(1 for it in self.items_for_panel(panel.category) if self._is_alerting(it))
            base = self._panel_label(panel.category)
            text = f"{base} ({alert_n}!)" if alert_n else base
            try:
                self.sub_notebook.tab(panel.parent, text=text)
            except tk.TclError:
                pass

    def _default_categories_for_new(self) -> list[str]:
        """New items land in the active tab (Uncategorized if All/Uncategorized)."""
        cat = self._active_panel.category if self._active_panel else None
        return [cat] if isinstance(cat, str) else []

    # --- category tagging (driven by the right-click cascade) ---------------

    def toggle_category(self, type_ids: list[int], category: str) -> None:
        """Toggle a category on the selected items: if every selected item
        already carries it, remove it from all; otherwise add it to all."""
        if not type_ids or category not in self.categories:
            return
        items = [self.watchlist[t] for t in type_ids if t in self.watchlist]
        if not items:
            return
        all_tagged = all(category in it.categories for it in items)
        for it in items:
            if all_tagged:
                it.categories = [c for c in it.categories if c != category]
            elif category not in it.categories:
                it.categories.append(category)
        self._save_watchlist()
        self.refresh_all()

    def untag_items(self, type_ids: list[int], category: str) -> None:
        """Remove a category tag from the selected items."""
        changed = False
        for t in type_ids:
            it = self.watchlist.get(t)
            if it and category in it.categories:
                it.categories = [c for c in it.categories if c != category]
                changed = True
        if changed:
            self._save_watchlist()
            self.refresh_all()

    def new_category_and_tag(self, type_ids: list[int]) -> None:
        """'New category…' from the cascade: create it, then tag the selection."""
        name = self._create_category_via_prompt()
        if not name:
            return
        for t in type_ids:
            it = self.watchlist.get(t)
            if it and name not in it.categories:
                it.categories.append(name)
        self._save_watchlist()
        self.refresh_all()
