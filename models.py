from dataclasses import dataclass, field
from typing import List

@dataclass
class PriceTier:
    min_qty: int
    unit_price: float

@dataclass
class ProductOption:
    vendor: str
    title: str
    url: str
    in_stock: bool
    stock_note: str
    unit_price: float
    pack_qty: int = 1  # e.g. 10 if a ₹15 listing is a "Pack of 10"
    price_tiers: List[PriceTier] = field(default_factory=list)
    moq: int = 1
    match_score: float = 0.0
    variant_id: str | None = None  # Shopify variant ID for one-click cart permalinks

@dataclass
class BOMItem:
    row_id: int
    name: str
    mpn: str
    quantity: int
    selected_options: dict = field(default_factory=dict)  # {vendor_key: ProductOption}
    footprint: str = ""