"""Category ID maps and unified presets for SerpApi Google Trends and TikHub TikTok Trends."""

from __future__ import annotations

from typing import Dict, Optional, Tuple

GOOGLE_CATEGORIES: Dict[int, str] = {
    1: "Autos and Vehicles",
    2: "Beauty and Fashion",
    3: "Business and Finance",
    4: "Entertainment",
    5: "Food and Drink",
    6: "Games",
    7: "Health",
    8: "Hobbies and Leisure",
    9: "Jobs and Education",
    10: "Law and Government",
    11: "Other",
    13: "Pets and Animals",
    14: "Politics",
    15: "Science",
    16: "Shopping",
    17: "Sports",
    18: "Technology",
    19: "Travel and Transportation",
    20: "Climate",
}

TIKTOK_INDUSTRIES: Dict[int, str] = {
    10000000000: "Education",
    11000000000: "Vehicle & Transportation",
    12000000000: "Baby, Kids & Maternity",
    13000000000: "Financial Services",
    14000000000: "Beauty & Personal Care",
    15000000000: "Tech & Electronics",
    16000000000: "Appliances",
    17000000000: "Travel",
    18000000000: "Household Products",
    19000000000: "Pets",
    20000000000: "Apps",
    21000000000: "Home Improvement",
    22000000000: "Apparel & Accessories",
    23000000000: "News & Entertainment",
    24000000000: "Business Services",
    25000000000: "Games",
    26000000000: "Life Services",
    27000000000: "Food & Beverage",
    28000000000: "Sports & Outdoor",
    29000000000: "Health",
}

CATEGORY_PRESETS: Dict[str, Tuple[Optional[int], Optional[int]]] = {
    "tech": (18, 15000000000),
    "apps": (18, 20000000000),
    "business": (3, 24000000000),
    "finance": (3, 13000000000),
    "education": (9, 10000000000),
    "entertainment": (4, 23000000000),
    "beauty": (2, 14000000000),
    "fashion": (2, 22000000000),
    "food": (5, 27000000000),
    "games": (6, 25000000000),
    "health": (7, 29000000000),
    "sports": (17, 28000000000),
    "travel": (19, 17000000000),
    "autos": (1, 11000000000),
    "pets": (13, 19000000000),
    "shopping": (16, 22000000000),
    "science": (15, None),
    "climate": (20, None),
    "politics": (14, None),
    "law": (10, None),
    "hobbies": (8, None),
}


def resolve_category(
    category: Optional[str] = None,
    category_id: Optional[int] = None,
    industry_id: Optional[int] = None,
) -> Tuple[Optional[int], Optional[int]]:
    """Map a preset slug to (google_category_id, tiktok_industry_id); explicit IDs win."""
    preset_cat: Optional[int] = None
    preset_ind: Optional[int] = None
    if category is not None:
        slug = category.strip().lower()
        if slug not in CATEGORY_PRESETS:
            raise ValueError(
                f"Unknown category preset {category!r}; choose from: {', '.join(sorted(CATEGORY_PRESETS))}"
            )
        preset_cat, preset_ind = CATEGORY_PRESETS[slug]
    return (
        category_id if category_id is not None else preset_cat,
        industry_id if industry_id is not None else preset_ind,
    )
