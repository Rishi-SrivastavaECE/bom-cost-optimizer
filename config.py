VENDORS = {
    "robu": {
        "display_name": "Robu.in",
        "base_url": "https://robu.in",
        "search_url": "https://robu.in/?s={query}&post_type=product",
        "trusted": True,
        "shipping": 50.0,
        "free_shipping_min": 0.0,   # Set > 0 if you want free shipping threshold
        "gst_rate": 0.18,
        "prices_include_gst": True, # Adjust if site shows excl. GST on product page
        "platform_hint": "woocommerce",
    },
    "robocraze": {
        "display_name": "Robocraze",
        "base_url": "https://robocraze.com",
        "search_url": "https://robocraze.com/search?q={query}&type=product",
        "trusted": True,
        "shipping": 50.0,
        "free_shipping_min": 0.0,
        "gst_rate": 0.18,
        "prices_include_gst": True,
        "platform_hint": "shopify",
    },
    "quartz": {
        "display_name": "Quartz Components",
        "base_url": "https://quartzcomponents.com",
        "search_url": "https://quartzcomponents.com/search?q={query}&type=product",
        "trusted": True,
        "shipping": 100.0,
        "free_shipping_min": 0.0,
        "gst_rate": 0.18,
        "prices_include_gst": True,
        "platform_hint": "shopify",
    },
}