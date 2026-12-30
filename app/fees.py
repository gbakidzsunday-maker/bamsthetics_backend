"""Processing fee rule (the customer pays it). Must give the same numbers as calculatePaystackFee() in the frontend.

The setting names keep their original paystack* keys so existing owner settings still apply.
"""
from __future__ import annotations

import math


def paystack_fee(base_naira: int, cfg: dict) -> int:
    if base_naira <= 0:
        return 0
    if cfg.get("customerPaysFee") is False:
        return 0
    rate = float(cfg.get("paystackFeePercent", 0.015))
    flat = float(cfg.get("paystackFeeFlat", 100))
    threshold = float(cfg.get("paystackFeeFlatWaivedBelow", 2500))
    cap = float(cfg.get("paystackFeeCap", 2000))

    no_flat = base_naira / (1 - rate)
    raw = no_flat if no_flat < threshold else (base_naira + flat) / (1 - rate)
    gross = min(math.ceil(raw), base_naira + cap)
    return max(0, int(gross) - base_naira)
