"""Order-specific soft preferences derived from reconciled historical recipes."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _profiles():
    data = json.loads(Path(__file__).with_name("history_profiles.json").read_text(encoding="utf-8"))
    return {(row["spec"], row["kg"]): row for row in data["profiles"]}


def history_profile(spec, kg):
    return _profiles().get((str(spec).strip().upper(), kg))


def history_score(req, count, spread):
    p = history_profile(req.spec, req.target_weight_kg)
    return abs(count - p["batches"][1]) + max(0, spread - p["spread"][2]) / (
        req.target_weight_kg + req.weight_overflow_kg + 1
    )
