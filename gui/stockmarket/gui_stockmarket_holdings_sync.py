"""ESI sync for the Stock Market Holdings panel.

Mixed into `HoldingsPanel` (gui_stockmarket_holdings.py): applies wallet
transactions and open-order counts to the holdings ledger.

Host class contract (attributes the mixin uses):
    self.holdings          : HoldingsManager
    self.station_id        : int, the hub station whose trades count
    self._schedule_refresh : Callable[[], None]
"""

from typing import Dict, List, TYPE_CHECKING

from sde.sde_manager import get_sde_manager

if TYPE_CHECKING:
    from esi.esi_wallet import ESIWallet


class HoldingsSyncMixin:
    """Wallet-transaction and order-count sync."""

    def sync_from_esi_wallet(self, wallet: "ESIWallet") -> dict:
        """Sync holdings from ESI wallet transactions.
        
        Scans wallet.transactions for buy/sell matching items in holdings.
        Only processes transactions not already tracked.
        
        Args:
            wallet: ESIWallet instance with fetched transactions
            
        Returns:
            Dict with counts: {buys_synced, sales_synced}
        """
        results = {"buys_synced": 0, "sales_synced": 0}
        
        if not wallet or not wallet.transactions:
            return results
        
        sde = get_sde_manager()
        holdings_type_ids = set(self.holdings.get_type_ids())
        
        if not holdings_type_ids:
            return results
        
        # This hub's station only, oldest first: ESI returns newest first, and
        # a sale applied before its own buy would leave sold stock on the
        # books and count the whole sale as profit.
        hub_transactions = sorted(
            (t for t in wallet.transactions
             if t.location_id == self.station_id),
            key=lambda t: (t.date, not t.is_buy),
        )
        
        for tx in hub_transactions:
            if tx.type_id not in holdings_type_ids:
                continue
            
            held = self.holdings.get_item(tx.type_id)
            processed = (held.processed_buy_ids if tx.is_buy
                         else held.processed_sell_ids)
            if tx.transaction_id in processed:
                continue
            
            type_name = sde.get_type_name(tx.type_id) or f"Type {tx.type_id}"
            
            if tx.is_buy:
                # Buy transaction
                self.holdings.add_inventory(
                    type_id=tx.type_id,
                    type_name=type_name,
                    quantity=tx.quantity,
                    avg_cost=tx.unit_price,
                    transaction_id=tx.transaction_id
                )
                results["buys_synced"] += 1
                print(f"[Holdings] ESI buy: {type_name} x{tx.quantity} @ {tx.unit_price:.2f}")
            else:
                # Sell transaction
                self.holdings.record_sale(
                    type_id=tx.type_id,
                    quantity=tx.quantity,
                    price_per_unit=tx.unit_price,
                    transaction_id=tx.transaction_id
                )
                results["sales_synced"] += 1
                print(f"[Holdings] ESI sale: {type_name} x{tx.quantity} @ {tx.unit_price:.2f}")
        
        if results["buys_synced"] > 0 or results["sales_synced"] > 0:
            self._schedule_refresh()

        return results
    
    def sync_from_orders(self, orders: List[dict]):
        """Set each holding's open-order counts at this hub's station.
        
        `orders` must be the complete list of open orders (callers only sync
        after a fully successful wallet refresh): a holding with none in it
        goes to 0, so a sold or expired listing stops showing.
        """
        buy_counts: Dict[int, int] = {}
        sell_counts: Dict[int, int] = {}
        
        for order in orders:
            type_id = order.get("type_id")
            if not type_id or order.get("location_id") != self.station_id:
                continue
            
            if order.get("is_buy_order"):
                buy_counts[type_id] = buy_counts.get(type_id, 0) + 1
            else:
                sell_counts[type_id] = sell_counts.get(type_id, 0) + 1
        
        changed = False
        for entry in self.holdings.get_all():
            counts = (buy_counts.get(entry.type_id, 0),
                      sell_counts.get(entry.type_id, 0))
            if counts == (entry.active_buy_orders, entry.active_sell_orders):
                continue
            print(f"[Holdings] {entry.type_name}: open orders buy "
                  f"{entry.active_buy_orders} -> {counts[0]}, sell "
                  f"{entry.active_sell_orders} -> {counts[1]}")
            self.holdings.update_from_orders(
                entry.type_id, entry.type_name,
                buy_orders=counts[0], sell_orders=counts[1],
            )
            changed = True

        if changed:
            self._schedule_refresh()
