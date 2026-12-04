"""Report tools: facts worked out by code from a fresh Buildium read, the same way every time.

Why (2026-12-04): asked "How many vacant units do we have right now?", the Real Estate agent made about 15
raw calls and counted itself; the same Buildium data gave 7 of 19, 6 of 20 and 7 of 18 in three runs. A report
tool reads everything it needs in one call and returns finished numbers, so the agent only words the answer.
Read-only: the name starts with ``get_``, and it only sends GET requests.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastmcp import FastMCP

from ..buildium_client import BuildiumClient

PAGE = 1000  # Buildium's largest page
OPEN_ENDED = {
    "atwill",
    "monthtomonth",
    "fixedwithrollover",
}  # a lease that runs on after its end date

DEFINITIONS = [
    "occupied: an Active lease covers today AND Buildium marks the unit occupied",
    "vacant: Buildium marks the unit not occupied AND it has no Active lease",
    "vacant, lease signed: vacant, with a Future lease (start date shown)",
    "eviction pending: an Active lease has Buildium's eviction-pending flag (counted neither vacant nor occupied)",
    "unclear: Buildium contradicts itself (reason given); counted neither vacant nor occupied",
    "total units: unit records in Buildium, never the property's NumberUnits field",
    "days vacant: from the end date of the unit's last lease",
]


def _today_new_york() -> date:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/New_York")).date()
    except (
        Exception
    ):  # no time-zone data in the image: New York is UTC-5 in winter, UTC-4 in summer
        return (datetime.now(UTC) - timedelta(hours=5)).date()


def _now_et_label() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET")
    except Exception:
        return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _day(value: Any) -> date | None:
    if not value:
        return None
    return date.fromisoformat(str(value)[:10])


def _open_ended(lease: dict[str, Any]) -> bool:
    kinds = {
        str(lease.get(k) or "").replace(" ", "").replace("-", "").lower()
        for k in ("LeaseType", "TermType")
    }
    return bool(kinds & OPEN_ENDED)


def _covers(lease: dict[str, Any], today: date) -> bool:
    start, end = _day(lease.get("LeaseFromDate")), _day(lease.get("LeaseToDate"))
    started = start is None or start <= today
    return started and (end is None or end >= today or _open_ended(lease))


def _address(item: dict[str, Any]) -> str:
    a = item.get("Address") or {}
    parts = [a.get("AddressLine1"), a.get("City"), a.get("State")]
    return ", ".join(str(p) for p in parts if p) or str(item.get("Name") or item.get("Id"))


def _money(value: Any) -> float:
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def build_unit_status(
    properties: list[dict[str, Any]],
    units: list[dict[str, Any]],
    leases: list[dict[str, Any]],
    balances: list[dict[str, Any]],
    today: date,
    prop_filter: str | None = None,
    status_filter: str | None = None,
) -> dict[str, Any]:
    """Work out every unit's status. Pure function: Buildium JSON in, report out (tested offline)."""
    props = {p.get("Id"): p for p in properties}
    by_unit: dict[Any, list[dict[str, Any]]] = {}
    for lease in leases:
        by_unit.setdefault(lease.get("UnitId"), []).append(lease)
    balance_by_unit: dict[Any, float] = {}
    for b in balances:
        balance_by_unit[b.get("UnitId")] = round(
            balance_by_unit.get(b.get("UnitId"), 0.0) + _money(b.get("TotalBalance")), 2
        )

    rows: list[dict[str, Any]] = []
    fix: list[str] = []
    units_per_prop: dict[Any, int] = {}
    for u in units:
        units_per_prop[u.get("PropertyId")] = units_per_prop.get(u.get("PropertyId"), 0) + 1
        mine = by_unit.get(u.get("Id"), [])
        active = [x for x in mine if str(x.get("LeaseStatus")) == "Active"]
        future = [x for x in mine if str(x.get("LeaseStatus")) == "Future"]
        covering = [x for x in active if _covers(x, today)]
        occupied = bool(u.get("IsUnitOccupied"))
        reason = None
        if any(x.get("IsEvictionPending") for x in active):
            status = "eviction pending"
        elif covering and occupied:
            status = "occupied"
        elif not occupied and not active:
            status = "vacant, lease signed" if future else "vacant"
        else:
            status = "unclear"
            if active and not covering:
                ended = max(
                    (_day(x.get("LeaseToDate")) for x in active),
                    default=None,
                    key=lambda d: d or date.min,
                )
                reason = f"lease ended {ended} but is still marked Active in Buildium"
            elif covering and not occupied:
                reason = "an Active lease covers today but Buildium marks the unit not occupied"
            else:
                reason = "Buildium marks the unit occupied but no lease covers today"
        for x in active:
            end = _day(x.get("LeaseToDate"))
            if end and end < today and not _open_ended(x):
                fix.append(
                    f"{_address(props.get(u.get('PropertyId'), {}))} unit {u.get('UnitNumber')}: lease "
                    f"{x.get('Id')} ended {end} but is still marked Active"
                )
        current = covering[0] if covering else None
        if current:
            lease_end = (
                str(_day(current.get("LeaseToDate")) or "")
                if not _open_ended(current)
                else "month-to-month"
            )
            rent = _money((current.get("AccountDetails") or {}).get("Rent"))
        else:
            lease_end, rent = None, _money(u.get("MarketRent"))
        days_vacant = None
        if status.startswith("vacant"):
            past_ends = [d for d in (_day(x.get("LeaseToDate")) for x in mine) if d and d < today]
            days_vacant = (today - max(past_ends)).days if past_ends else None
        row = {
            "property": _address(props.get(u.get("PropertyId"), {})),
            "unit": u.get("UnitNumber"),
            "status": status,
            "listed": bool(u.get("IsUnitListed")),
            "lease_end": lease_end,
            "monthly_rent": rent,
            "open_balance": balance_by_unit.get(u.get("Id"), 0.0),
            "days_vacant": days_vacant,
        }
        if future and status == "vacant, lease signed":
            row["lease_starts"] = str(min(_day(x.get("LeaseFromDate")) or today for x in future))
        if reason:
            row["reason"] = reason
        rows.append(row)

    for pid, p in props.items():
        n = units_per_prop.get(pid, 0)
        if n == 0:
            fix.append(f"{_address(p)} has no unit record in Buildium")
        elif p.get("NumberUnits") not in (None, n):
            fix.append(
                f"{_address(p)} lists {p.get('NumberUnits')} units but Buildium has {n} unit records"
            )

    if prop_filter:
        f = prop_filter.lower()
        rows = [r for r in rows if f in r["property"].lower()]
    if status_filter:
        rows = [r for r in rows if r["status"].startswith(status_filter.lower())]
    rows.sort(key=lambda r: (r["property"], str(r["unit"] or "")))

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        "read_at": _now_et_label(),
        "source": "Buildium (live read in this call)",
        "totals": {
            "units": len(rows),
            "by_status": dict(sorted(counts.items())),
            "open_balance": round(sum(r["open_balance"] for r in rows), 2),
        },
        "units": rows,
        "data_to_fix": sorted(set(fix)),
        "definitions": DEFINITIONS,
        "how_to_answer": "Use these totals and lines as they are. Never recount or add up yourself.",
    }


async def _all(
    client: BuildiumClient, path: str, query: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Every record of a Buildium list endpoint (pages of 1000)."""
    out: list[dict[str, Any]] = []
    for page in range(50):
        got = await client.raw_request(
            "GET", path, query={**(query or {}), "limit": PAGE, "offset": page * PAGE}
        )
        items = got.get("items", []) if isinstance(got, dict) else list(got or [])
        out.extend(items)
        if len(items) < PAGE:
            break
    return out


def register_report_tools(mcp: FastMCP, client: BuildiumClient) -> None:
    """Register the report tools (read-only, computed by code)."""

    @mcp.tool()
    async def get_unit_status_report(
        property: str | None = None, status: str | None = None
    ) -> dict[str, Any]:
        """Status of every rental unit right now, worked out by code from a fresh Buildium read.

        Use this for any question about vacant units, occupancy, unit status, rent and balance per unit, or how
        many units or properties there are. One call; the totals are already added up.

        Args:
            property: optional part of a property address (e.g. "Chippewa") to show only that property.
            status: optional status to show only those units: "vacant", "occupied", "unclear", "eviction".
        """
        today = _today_new_york()
        properties = await _all(client, "/v1/rentals")
        units = await _all(client, "/v1/rentals/units")
        leases = await _all(client, "/v1/leases", {"leasestatuses": ["Active", "Future"]})
        leases += await _all(client, "/v1/leases", {"leasestatuses": ["Past"]})  # for days vacant
        balances = await _all(client, "/v1/leases/outstandingbalances")
        return build_unit_status(properties, units, leases, balances, today, property, status)
