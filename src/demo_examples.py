"""Reproducible whole-bag examples for the supplied demonstration inventory."""

from src.data_loader import BlendRequest, apply_spec_defaults


def material_selection_order() -> BlendRequest:
    """Compare three selection objectives within the same 220BL order."""
    return apply_spec_defaults({
        "spec": "220BL", "target_weight_kg": 3000, "weight_overflow_kg": 0,
        "order_note": "选材对照：精确投料 3,000 kg",
        "min_batches": 2, "max_batches": 4, "max_weight_spread_kg": 100,
        "demo_share_max": 0, "min_use_kg": 300, "max_split_bags": 4,
        "preferred_strategy": "min_sources",
        "preferred_strategies": ["min_sources", "compact_batch", "uniform_weights"],
    })

def narrow_capacity_order() -> BlendRequest:
    return apply_spec_defaults({
        **material_selection_order().canonical_business_dict(),
        "bloom_min": 232.8, "bloom_target": 233.0, "bloom_max": 233.2,
        "visc_min": 2.785, "visc_target": 2.8, "visc_max": 2.815,
        "preferred_strategy": "feasible_only", "preferred_strategies": [],
    })


DEMO_BATCH = "26086130A1"
DEMO_EXAMPLES = (
    ("unique", "唯一解", 768, 0, "精确投 768 kg，只能取 768 kg 那袋。"),
    ("multiple", "多解", 768, 9, "投 768–777 kg，两只整袋各是一套方案。"),
    ("infeasible", "无解", 769, 0, "精确投 769 kg，现有整袋凑不出来。"),
)


def demo_order(weight: int, overflow: int) -> BlendRequest:
    return apply_spec_defaults({
        "spec": "220BL",
        "target_weight_kg": weight,
        "weight_overflow_kg": overflow,
        "bloom_min": 220.0,
        "bloom_target": 223.0,
        "bloom_max": 226.0,
        "visc_min": 2.76,
        "visc_target": 2.80,
        "visc_max": 2.84,
        "preferred_strategy": "min_split",
        "max_batches": 1,
        "max_split_bags": 0,
        "min_use_kg": 100,
        "locked_batches": [DEMO_BATCH],
    })


DEMO_CASES = DEMO_EXAMPLES + (("split", "必须拆袋", 700, 0, "精确投 700 kg，两只库存袋均重于目标，可从任一只袋称取 700 kg。"),)


def example_request(code: str, weight: int, overflow: int) -> BlendRequest:
    req = demo_order(weight, overflow)
    if code == "split":
        req = apply_spec_defaults({**req.canonical_business_dict(), "max_split_bags": 1})
    return req
