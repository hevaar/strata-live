from __future__ import annotations

CONFIDENCE_FACTOR = {"High": 1.0, "Medium": 0.8, "Low": 0.55, "Unverified": 0.25}
TREND_VALUE = {"Sharp easing": -2, "Easing": -1, "Stable": 0, "Worsening": 1, "Sharp worsening": 2}


def score_assessments(domain_cfg: list[dict], records: list) -> dict:
    """Return a transparent weighted STRATA score; only analyst-entered ratings count."""
    by_domain = {r.domain_id: r for r in records}
    total_weight = sum(int(d["weight"]) for d in domain_cfg)
    assessed_weight = 0
    weighted_points = 0.0
    trend_points = 0.0
    high_severity = 0
    details = []
    for d in domain_cfg:
        r = by_domain.get(d["id"])
        if r is None:
            details.append({"domain": d["name"], "weight": d["weight"], "severity": None, "adjusted": None, "confidence": "Not assessed", "trend": "Not assessed"})
            continue
        w = int(d["weight"])
        conf = CONFIDENCE_FACTOR.get(r.confidence, 0.25)
        contribution = w * (max(0, min(5, int(r.severity))) / 5) * conf
        assessed_weight += w
        weighted_points += contribution
        trend_points += w * TREND_VALUE.get(r.trend, 0)
        high_severity += int(r.severity >= 4 and r.confidence in {"High", "Medium"})
        details.append({"domain": d["name"], "weight": w, "severity": r.severity, "adjusted": round(contribution / w * 100, 1), "confidence": r.confidence, "trend": r.trend})
    coverage = assessed_weight / total_weight if total_weight else 0
    score = (weighted_points / assessed_weight * 100) if assessed_weight else None
    momentum = (trend_points / assessed_weight) if assessed_weight else None
    return {
        "score": round(score, 1) if score is not None and coverage >= 0.60 else None,
        "provisional_score": round(score, 1) if score is not None else None,
        "coverage": coverage,
        "momentum": round(momentum, 2) if momentum is not None else None,
        "high_severity_domains": high_severity,
        "convergent_domains": sum(1 for d in domain_cfg if by_domain.get(d["id"]) is not None and by_domain[d["id"]].severity >= 3 and by_domain[d["id"]].confidence in {"High", "Medium"}),
        "assessed_weight": assessed_weight,
        "total_weight": total_weight,
        "details": details,
    }


def risk_label(score: float | None, coverage: float) -> str:
    if score is None or coverage < 0.60:
        return "INSUFFICIENT COVERAGE"
    if score < 20: return "LOW / BASELINE"
    if score < 40: return "ELEVATED WATCH"
    if score < 60: return "HIGH TENSION"
    if score < 75: return "SEVERE ESCALATION"
    return "CRITICAL / ACTIVE ESCALATION"


OVERRIDE_RULES = {
    "direct_state_exchange": {"label": "Confirmed direct interstate exchange with continuing retaliation", "floor": 75},
    "multi_front_escalation": {"label": "Confirmed synchronized multi-front escalation with major mobilisation", "floor": 80},
    "chokepoint_energy_shock": {"label": "Verified strategic chokepoint closure or sustained critical energy disruption", "floor": 75},
}


def apply_override(result: dict, override) -> dict:
    """Apply a manual score floor only when strict evidence requirements are met."""
    out = dict(result)
    out["override_applied"] = False
    out["override_label"] = None
    out["effective_score"] = result.get("score")
    if override is None or not override.active or not override.analyst_confirmed:
        return out
    rule = OVERRIDE_RULES.get(override.trigger_id)
    corroborators = [x.strip() for x in (override.corroboration_sources or "").splitlines() if x.strip()]
    if not rule or not (override.evidence_url or "").startswith(("https://", "http://")):
        return out
    if len(corroborators) < 2 or len((override.qualification or "").strip()) < 25:
        return out
    floor = rule["floor"]
    base = result.get("score") if result.get("score") is not None else 0
    out["effective_score"] = round(max(float(base), float(floor)), 1)
    out["override_applied"] = True
    out["override_label"] = rule["label"]
    return out
