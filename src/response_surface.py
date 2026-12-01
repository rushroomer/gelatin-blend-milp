"""Offline, time-held-out validation against independent finished-product assays."""

from itertools import combinations_with_replacement

import numpy as np


def _terms(shares, names):
    x = np.array([[s.get(k, 0.0) for k in names] for s in shares], dtype=float)
    cols = [np.ones(len(x)), *x.T]
    labels = ["intercept", *names]
    for i, j in combinations_with_replacement(range(len(names)), 2):
        cols.append(x[:, i] * x[:, j])
        labels.append(f"{names[i]} × {names[j]}")
    return np.column_stack(cols), labels


def _scores(y, pred):
    return {
        "rmse": float(np.sqrt(np.mean((y - pred) ** 2))),
        "mape_pct": float(np.mean(np.abs((y - pred) / y)) * 100),
        "r2": float(1 - np.sum((y - pred) ** 2) / np.sum((y - y.mean()) ** 2)) if np.ptp(y) else None,
    }


def evaluate(rows, metric):
    train = [r for r in rows if 2019 <= r["year"] <= 2021 and metric in r["assays"]]
    test = [r for r in rows if r["year"] == 2022 and metric in r["assays"]]
    report = {
        "metric": metric,
        "train_orders": len(train),
        "holdout_orders": len(test),
        "status": "NEED_ASSAYS",
    }
    if len(train) < 15 or len(test) < 10:
        return report
    shares = [r["shares"] for r in train]
    sources = sorted(set().union(*shares))
    stats = {}
    for s in sources:
        vals = np.array([r.get(s, 0.0) for r in shares])
        stats[s] = {
            "orders": int(sum(vals > 0)),
            "min": float(min(vals)),
            "max": float(max(vals)),
            "sd": float(np.std(vals)),
        }
    names = sorted(
        (s for s in sources if stats[s]["orders"] >= 5 and stats[s]["sd"] >= 0.01 and s != "未记载"),
        key=lambda s: -stats[s]["sd"],
    )[:5]
    report.update(factor_stats=stats, factors=names)
    if len(names) < 3:
        return dict(report, status="INSUFFICIENT_FACTOR_VARIATION")
    x, labels = _terms(shares, names)
    kept = []
    for j in range(x.shape[1]):
        cols = kept + [j]
        if np.linalg.matrix_rank(x[:, cols], tol=1e-8) == len(cols):
            kept.append(j)
    if len(train) < 2 * len(kept) or not any(j > len(names) for j in kept):
        return dict(report, status="INSUFFICIENT_DESIGN")
    linear_cols = [j for j in kept if j <= len(names)]
    y = np.array([r["assays"][metric] for r in train])
    base = np.array([r["linear"][metric] for r in train])
    yt = np.array([r["assays"][metric] for r in test])
    bt = np.array([r["linear"][metric] for r in test])
    xt, _ = _terms([r["shares"] for r in test], names)
    design = x[:, kept]
    coef = np.linalg.lstsq(design, y - base, rcond=None)[0]
    linear_coef = np.linalg.lstsq(x[:, linear_cols], y - base, rcond=None)[0]
    linear_corrected = bt + xt[:, linear_cols] @ linear_coef
    pred = bt + xt[:, kept] @ coef
    rng = np.random.default_rng(2022)
    boot_coef = []
    for _ in range(500):
        sample = rng.integers(len(y), size=len(y))
        if np.linalg.matrix_rank(design[sample]) == len(kept):
            boot_coef.append(np.linalg.lstsq(design[sample], (y - base)[sample], rcond=None)[0])
    if len(boot_coef) < 250:
        return dict(report, status="UNSTABLE_DESIGN")
    lo, hi = np.percentile(boot_coef, [2.5, 97.5], axis=0)
    terms = {
        labels[j]: {"coefficient": float(c), "ci95": [float(l), float(h)]}
        for j, c, l, h in zip(kept, coef, lo, hi)
    }
    draws = rng.integers(len(yt), size=(1000, len(yt)))

    def gain(reference):
        mse = (reference - yt) ** 2 - (pred - yt) ** 2
        return [float(v) for v in np.percentile(mse[draws].mean(axis=1), [2.5, 97.5])]

    raw_gain, curvature_gain = gain(bt), gain(linear_corrected)
    active = (
        raw_gain[0] > 0
        and curvature_gain[0] > 0
        and _scores(yt, pred)["mape_pct"] < _scores(yt, bt)["mape_pct"]
        and any(j > len(names) and (l > 0 or h < 0) for j, l, h in zip(kept, lo, hi))
    )
    report.update(
        status="VALIDATED_POSTCHECK" if active else "KEEP_LINEAR",
        terms=terms,
        train_rsm=_scores(y, base + design @ coef),
        baseline=_scores(yt, bt),
        linear_adjustment=_scores(yt, linear_corrected),
        rsm=_scores(yt, pred),
        paired_mse_gain_ci95=raw_gain,
        quadratic_gain_ci95=curvature_gain,
        holdout=[
            {
                "order": r["batch_no"],
                "assay_id": r["assay_id"],
                "actual": float(a),
                "linear": float(b),
                "rsm": float(c),
            }
            for r, a, b, c in zip(test, yt, bt, pred)
        ],
    )
    if active:
        report["model"] = {
            "factors": names,
            "columns": kept,
            "coef": coef.tolist(),
            "domain": stats,
            "baseline_range": [float(base.min()), float(base.max())],
        }
    return report


def postcheck(study, solution, order):
    """Evaluate a saved strict candidate only inside the individually validated model's domain."""
    items = solution["items"]
    total = sum(i["used_kg"] for i in items)
    if not solution.get("is_feasible_strict") or total <= 0 or total != solution["total_kg"]:
        raise ValueError("响应面复核需要一套完整的严格可行配方。")
    shares = {}
    for i in items:
        shares[i["source"]] = shares.get(i["source"], 0.0) + i["used_kg"] / total
    output = {}
    for metric, attr in (("bloom", "bloom"), ("visc", "viscosity")):
        if not any(metric + "_" + s in order for s in ("min", "max", "target")):
            continue
        result = study.get(metric, {})
        if result.get("status") != "VALIDATED_POSTCHECK":
            output[metric] = {"status": "NO_VALIDATED_MODEL"}
            continue
        model = result["model"]
        baseline = sum(i[attr] * i["used_kg"] for i in items) / total
        domain = model["domain"]
        if (
            set(shares) - domain.keys()
            or any(not s["min"] - 1e-9 <= shares.get(k, 0) <= s["max"] + 1e-9 for k, s in domain.items())
            or not model["baseline_range"][0] - 1e-9 <= baseline <= model["baseline_range"][1] + 1e-9
        ):
            output[metric] = {"status": "OUTSIDE_TRAINING_RANGE"}
            continue
        x, _ = _terms([shares], model["factors"])
        value = baseline + float((x[:, model["columns"]] @ model["coef"])[0])
        inside = (
            order.get(metric + "_min", float("-inf")) <= value <= order.get(metric + "_max", float("inf"))
        )
        output[metric] = {"status": "IN_RANGE" if inside else "REVIEW_SPEC", "predicted": value}
    return output
