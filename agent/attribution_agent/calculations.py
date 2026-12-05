"""Pure numeric functions. Contributions are changes, not shares of current totals."""

import math
import statistics


def finite(value):
    if value is None or not math.isfinite(float(value)):
        raise ValueError("Missing or non-finite metric value; no automatic zero imputation.")
    return float(value)


def compare(current, historical, baseline_reliable=True, unreliable_reasons=None):
    current = finite(current)
    values, aligned = [], []
    reasons = list(unreliable_reasons or [])
    for v in historical:
        try:
            value = finite(v)
            values.append(value)
            aligned.append(value)
        except (ValueError, TypeError):
            aligned.append(None)
            reasons.append("missing_or_nonfinite_reference")
    if len(values) < 4:
        reasons.append("insufficient_references")
    if not baseline_reliable:
        reasons.append("unreliable_baseline")
    baseline = statistics.mean(values) if values else None
    sd = statistics.stdev(values) if len(values) > 1 else None
    if sd == 0:
        reasons.append("zero_reference_variance")
    reliable = not reasons
    score = (current - baseline) / sd if reliable and sd and sd > 0 else None
    state = "INCONCLUSIVE" if score is None else ("ANOMALOUS" if abs(score) >= 3 else "NORMAL")
    return {"current_value": current, "baseline_value": baseline,
            "absolute_change": current - baseline if baseline is not None else None,
            "change_pct": current / baseline - 1 if baseline else None,
            "score": score, "is_anomaly": abs(score) >= 3 if score is not None else None,
            "state": state, "baseline_reliable": reliable,
            "reliability_reasons": list(dict.fromkeys(reasons)),
            "reference_count": len(values), "required_references": 4,
            "baseline_values": aligned, "baseline_sd": sd,
            "method": "historical_window_level_zscore",
            "assessment": "heuristic" if score is not None else "inconclusive"}


def log_decompose(current_y, baseline_y, current_factors, baseline_factors):
    """Pairwise log decomposition, then average over historical windows.

    log_share is dimensionless. contribution uses L(Y1,Y0)*log(x1/x0),
    where L is the logarithmic mean: an additive change in the parent's units.
    An approximate identity leaves an explicit residual rather than normalizing it away.
    """
    y1 = finite(current_y)
    y0s = [finite(v) for v in baseline_y]
    x1s = [finite(v) for v in current_factors]
    x0s = [[finite(v) for v in row] for row in baseline_factors]
    if not y0s or len(x0s) != len(y0s) or any(len(row) != len(x1s) for row in x0s):
        raise ValueError("Unaligned factor observations.")
    if any(v <= 0 for v in [y1, *y0s, *x1s, *(v for row in x0s for v in row)]):
        raise ValueError("Log decomposition requires strictly positive target and transformed factors.")
    contributions = [0.0] * len(x1s)
    logs = [0.0] * len(x1s)
    for y0, row in zip(y0s, x0s):
        log_y = math.log(y1) - math.log(y0)
        lm = (y1 - y0) / log_y if log_y else y0
        for i, (x1, x0) in enumerate(zip(x1s, row)):
            change = math.log(x1) - math.log(x0)
            logs[i] += change / len(y0s)
            contributions[i] += lm * change / len(y0s)
    delta = y1 - statistics.mean(y0s)
    total_log = statistics.mean(math.log(y1) - math.log(v) for v in y0s)
    return {"items": [{"contribution": c, "log_change": l,
                        "log_share": l / total_log if abs(total_log) > 1e-12 else None,
                        "contribution_share": c / delta if abs(delta) > 1e-12 else None}
                       for c, l in zip(contributions, logs)],
            "absolute_change": delta, "residual": delta - sum(contributions),
            "method": "pairwise_logarithmic_mean", "contribution_target": "parent_metric"}


def rate_effects(r0, r1, w0, w1):
    """Return within-slice and composition effects for one historical comparison.

    A slice absent in one period has no observable rate there. Assign its entire
    appearance/disappearance to composition, using the observed rate on both sides.
    """
    if w0 == 0 and w1 == 0:
        return 0.0, 0.0
    if w0 == 0:
        r0 = r1
    if w1 == 0:
        r1 = r0
    r0, r1 = finite(r0), finite(r1)
    return (w0 + w1) / 2 * (r1 - r0), (r0 + r1) / 2 * (w1 - w0)


def decompose_changes(operator, current_y, baseline_y, current_factors, baseline_factors):
    """Dispatch by formula and domain, without clipping or adding epsilon.

    Signed products use the exact integral along the straight line connecting
    factor endpoints. For a product it is a polynomial, integrated analytically.
    Ratios require a nonzero denominator that does not cross zero on the path.
    """
    y1 = finite(current_y)
    y0s = [finite(v) for v in baseline_y]
    x1s = [finite(v) for v in current_factors]
    x0s = [[finite(v) for v in row] for row in baseline_factors]
    if not y0s or len(x0s) != len(y0s) or any(len(row) != len(x1s) for row in x0s):
        raise ValueError("Unaligned formula observations.")
    if operator == "product" and all(v > 0 for v in [y1, *y0s, *x1s, *(v for row in x0s for v in row)]):
        return log_decompose(y1, y0s, x1s, x0s)
    if operator not in {"sum", "product", "ratio"}:
        raise ValueError(f"Unsupported formula operator: {operator}")
    amounts = [0.0] * len(x1s)
    for row in x0s:
        delta = [b-a for a, b in zip(row, x1s)]
        if operator == "sum":
            parts = delta
        elif operator == "product":
            parts = []
            for i in range(len(row)):
                polynomial = [1.0]
                for j in range(len(row)):
                    if i == j:
                        continue
                    expanded = [0.0] * (len(polynomial)+1)
                    for k, coefficient in enumerate(polynomial):
                        expanded[k] += coefficient * row[j]
                        expanded[k+1] += coefficient * delta[j]
                    polynomial = expanded
                parts.append(delta[i] * sum(c/(k+1) for k, c in enumerate(polynomial)))
        else:
            if len(row) != 2:
                raise ValueError("Ratio decomposition needs numerator and denominator.")
            n0, d0 = row
            n1, d1 = x1s
            if d0 == 0 or d1 == 0 or (d0 > 0) != (d1 > 0):
                raise ValueError("Ratio denominator is zero or crosses zero; the ratio path is undefined.")
            # Use log1p near equal endpoints to avoid cancellation.
            dd = d1-d0
            integral = math.log1p(dd/d0)/dd if abs(dd/d0) < .5 and dd else (
                math.log(abs(d1/d0))/dd if dd else 1/d0)
            numerator_effect = (n1-n0) * integral
            parts = [numerator_effect, n1/d1-n0/d0-numerator_effect]
        for i, contribution in enumerate(parts):
            amounts[i] += contribution / len(y0s)
    change = y1-statistics.mean(y0s)
    return {"items": [{"contribution": c, "log_change": None, "log_share": None,
                        "contribution_share": c/change if abs(change) > 1e-12 else None}
                       for c in amounts],
            "absolute_change": change, "residual": change-sum(amounts),
            "method": {"sum": "additive_factor_delta", "product": "straight_line_product_integral",
                       "ratio": "straight_line_ratio_integral"}[operator]}
