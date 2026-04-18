"""
northwood-carbon MCP server

Exposes Northwood Capital Partners portfolio carbon data as tools
for use by Claude or any MCP-compatible agent.

Tools:
  - list_portcos             — list all portfolio companies with status
  - get_portco_emissions     — scope 1/2 emissions for a portco, optionally by year
  - gap_to_target            — gap analysis vs SBTi target
  - list_initiatives         — decarbonization levers with cost + reduction
  - simulate_reduction       — what-if: apply initiatives, return new trajectory

Run:
  uv run server.py
  # or
  python -m server
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

# ── Load data ─────────────────────────────────────────────────────────────
DATA_PATH = Path(__file__).parent / "data.json"
DATA: dict[str, Any] = json.loads(DATA_PATH.read_text())
PORTCOS = DATA["PORTCOS"]
TRAJECTORY = DATA["TRAJECTORY"]
INITIATIVES = DATA["INITIATIVES"]
RISK_SUMMARY = DATA["RISK_SUMMARY"]
ESG_SCORES = DATA["ESG_SCORES"]
FACILITIES = DATA["FACILITIES"]

mcp = FastMCP("northwood-carbon")


# ── Helpers ───────────────────────────────────────────────────────────────
def _resolve_portco(portco: str) -> str:
    """Match portco by slug or name (case-insensitive). Raises on miss."""
    key = portco.strip().lower()
    if key in PORTCOS:
        return key
    for slug, p in PORTCOS.items():
        if p["name"].lower().startswith(key) or key in p["name"].lower():
            return slug
    raise ValueError(
        f"Unknown portco '{portco}'. Known slugs: {', '.join(PORTCOS.keys())}"
    )


def _year_totals(slug: str, year: int | None = None) -> dict[str, float]:
    """Sum quarterly emissions for a portco. If year is None, returns all years."""
    traj = TRAJECTORY[slug]["quarters"]
    result: dict[str, dict[str, float]] = {}
    for q in traj:
        y = int(q["q"].split("-")[1])
        if year is not None and y != year:
            continue
        key = str(y)
        result.setdefault(key, {"scope1": 0.0, "scope2": 0.0, "total": 0.0})
        result[key]["scope1"] += q["scope1"]
        result[key]["scope2"] += q["scope2"]
        result[key]["total"] += q["scope1"] + q["scope2"]
    return result


# ── Tools ─────────────────────────────────────────────────────────────────
@mcp.tool()
def list_portcos() -> list[dict[str, Any]]:
    """
    List all 10 Northwood portfolio companies with sector, status, and headline metrics.

    Returns a list of dicts containing: slug, name, sector, fund, status, revenue ($M),
    ebitda ($M), facilities count, data_grade, base_year, target_year, target_reduction_pct.

    Use this as the starting point for portfolio-level questions.
    """
    return [
        {
            "slug": slug,
            "name": p["name"],
            "sector": p["sector"],
            "fund": p["fund"],
            "status": p["status"],
            "revenue_m": p["revenue"],
            "ebitda_m": p["ebitda"],
            "facilities": p["facilities"],
            "data_grade": p["dataGrade"],
            "base_year": p["baseYear"],
            "target_year": p["targetYear"],
            "target_reduction_pct": p["targetReduction"],
        }
        for slug, p in PORTCOS.items()
    ]


@mcp.tool()
def get_portco_emissions(
    portco: str, year: int | None = None, scope: int | None = None
) -> dict[str, Any]:
    """
    Get Scope 1 and Scope 2 emissions for a specific portfolio company.

    Args:
        portco: Portco slug (e.g. 'meridian') or name substring (e.g. 'Meridian').
        year:   Optional. Restrict to a single year (e.g. 2024). If omitted,
                returns totals for every available year.
        scope:  Optional. 1 or 2 to filter to a single scope. If omitted, returns both.

    Returns:
        Dict with portco metadata and an 'emissions' map of {year: {scope1, scope2, total}}
        in tCO2e. Values are tonnes CO2-equivalent.
    """
    slug = _resolve_portco(portco)
    p = PORTCOS[slug]
    totals = _year_totals(slug, year)

    if scope in (1, 2):
        key = f"scope{scope}"
        totals = {y: {key: v[key]} for y, v in totals.items()}

    return {
        "portco": p["name"],
        "slug": slug,
        "sector": p["sector"],
        "base_year": p["baseYear"],
        "base_year_total_tco2e": TRAJECTORY[slug]["baseYearTotal"],
        "target_2030_tco2e": TRAJECTORY[slug]["target2030"],
        "emissions": totals,
        "units": "tCO2e",
    }


@mcp.tool()
def gap_to_target(portco: str, target_year: int = 2030) -> dict[str, Any]:
    """
    Compute gap between current trajectory and SBTi-aligned reduction target.

    Uses latest forecasted annual total and compares against the pro-rated linear
    pathway from base year to target year.

    Args:
        portco:      Portco slug or name.
        target_year: Year to evaluate against (default 2030).

    Returns:
        Dict with: current_tco2e, target_tco2e, gap_tco2e, gap_pct, on_track (bool),
        verdict (short string).
    """
    slug = _resolve_portco(portco)
    traj = TRAJECTORY[slug]
    p = PORTCOS[slug]

    # Latest full year of data (actual + forecast)
    totals = _year_totals(slug)
    latest_year = max(int(y) for y in totals)
    current = totals[str(latest_year)]["total"]

    base_total = traj["baseYearTotal"]
    target = traj["target2030"]
    gap = current - target
    gap_pct = (gap / target) * 100 if target else 0

    on_track = current <= base_total * (
        1 - (p["targetReduction"] / 100)
        * (latest_year - p["baseYear"]) / (p["targetYear"] - p["baseYear"])
    )

    if on_track:
        verdict = f"On pace. Latest-year emissions ({current:,.0f} tCO2e) are within the linear pathway."
    elif gap_pct < 15:
        verdict = f"Close — {gap_pct:.1f}% above target. Achievable with planned initiatives."
    else:
        verdict = f"Materially off-track — {gap_pct:.1f}% above {target_year} target. Needs additional levers."

    return {
        "portco": p["name"],
        "base_year": p["baseYear"],
        "base_year_total_tco2e": base_total,
        "latest_year": latest_year,
        "current_tco2e": round(current, 1),
        "target_year": target_year,
        "target_tco2e": target,
        "gap_tco2e": round(gap, 1),
        "gap_pct": round(gap_pct, 1),
        "on_track": bool(on_track),
        "verdict": verdict,
    }


@mcp.tool()
def list_initiatives(
    portco: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """
    List decarbonization initiatives with estimated reduction, capex, and payback.

    Args:
        portco: Optional. Filter to a single portco. If omitted, returns all portfolio initiatives.
        status: Optional. One of 'planned', 'in_progress', 'complete'.

    Returns:
        List of initiative dicts: {portco, id, name, category, status, est_reduction_tco2e,
        capex_k, start_date}.

    Useful for cost-curve analysis, payback screening, and status roll-ups.
    """
    rows: list[dict[str, Any]] = []
    slugs = [_resolve_portco(portco)] if portco else list(INITIATIVES.keys())
    for slug in slugs:
        for init in INITIATIVES[slug]:
            if status and init["status"] != status:
                continue
            rows.append(
                {
                    "portco": PORTCOS[slug]["name"],
                    "slug": slug,
                    "id": init["id"],
                    "name": init["name"],
                    "category": init["category"],
                    "status": init["status"],
                    "est_reduction_tco2e": init["estReduction"],
                    "capex_k": init["capex"],
                    "start_date": init["startDate"],
                }
            )
    return rows


@mcp.tool()
def simulate_reduction(portco: str, initiative_ids: list[int]) -> dict[str, Any]:
    """
    What-if analysis: apply a subset of initiatives and return projected post-lever emissions.

    Args:
        portco:         Portco slug or name.
        initiative_ids: List of initiative IDs (from list_initiatives) to 'turn on'.

    Returns:
        Dict with baseline (current trajectory endpoint), applied initiatives,
        total reduction, total capex, and new endpoint vs target.
    """
    slug = _resolve_portco(portco)
    p = PORTCOS[slug]
    traj = TRAJECTORY[slug]
    totals = _year_totals(slug)
    latest_year = max(int(y) for y in totals)
    baseline = totals[str(latest_year)]["total"]

    selected = [i for i in INITIATIVES[slug] if i["id"] in initiative_ids]
    total_reduction = sum(i["estReduction"] for i in selected)
    total_capex = sum(i["capex"] for i in selected)
    new_total = max(0.0, baseline - total_reduction)
    target = traj["target2030"]

    return {
        "portco": p["name"],
        "baseline_tco2e": round(baseline, 1),
        "applied_initiatives": [
            {"id": i["id"], "name": i["name"], "reduction_tco2e": i["estReduction"], "capex_k": i["capex"]}
            for i in selected
        ],
        "total_reduction_tco2e": total_reduction,
        "total_capex_k_usd": total_capex,
        "projected_tco2e": round(new_total, 1),
        "target_2030_tco2e": target,
        "meets_target": new_total <= target,
        "gap_vs_target_tco2e": round(new_total - target, 1),
    }


# ── Entry point ───────────────────────────────────────────────────────────
if __name__ == "__main__":
    mcp.run()
