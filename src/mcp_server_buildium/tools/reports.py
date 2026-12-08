"""Report tools: facts worked out by code from a fresh Buildium read, the same way every time.

Why (2026-12-04): asked "How many vacant units do we have right now?", the Real Estate agent made about 15
raw calls and counted itself; the same Buildium data gave 7 of 19, 6 of 20 and 7 of 18 in three runs. A report
tool reads everything it needs in one call and returns finished numbers, so the agent only words the answer.
Read-only: the name starts with ``get_``, and it only sends GET requests.
"""

import re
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


OPEN_TASK = ["New", "InProgress"]  # what Buildium's Tasks page shows under "New, In progress"

# Words that may mean a safety or security problem. A match only flags the task "possible safety" so a person
# looks first; it never decides anything. Plain "door" or "light" is too common to flag on its own.
SAFETY_WORDS = re.compile(
    r"\b(unlock\w*|lock(?:s|ed)?|no glass|broken (?:glass|window)|glass|break[- ]?in|intruder|security|"
    r"anyone can|gas|smell(?:s)? gas|smoke|fire|carbon monoxide|co detector|sparks?|sparking|exposed wires?|"
    r"electric(?:al)? shock|shock|flood\w*|sewage|no heat|ceiling (?:collapse|falling)|mold)\b",
    re.IGNORECASE,
)

REQUEST_DEFINITIONS = [
    "open: Buildium task status New or In progress (the Tasks page filter 'New, In progress')",
    "resident request: a request a tenant entered in the Resident Center; not a work order until someone creates one",
    "to-do: a task the team created for itself",
    "overdue: the task has a due date before today",
    "age: whole days since Buildium created the task",
    "possible safety: a resident request whose title or description contains a safety word (lock, glass, gas, "
    "smoke, fire, flood ...); a person must look, code does not judge",
]


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        got = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.replace(tzinfo=UTC)


def _person(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    name = " ".join(str(user.get(k) or "").strip() for k in ("FirstName", "LastName")).strip()
    return name or None


def _short_title(title: str, line1: str, unit: str) -> str:
    """Buildium titles resident requests "<what> at <address> - <unit>"; the address is shown on its own."""
    for tail in (f" at {line1} - {unit}", f" at {line1}"):
        if line1 and title.endswith(tail):
            return title[: -len(tail)].strip() or title
    return title


def build_open_requests(
    resident_requests: list[dict[str, Any]],
    to_dos: list[dict[str, Any]],
    open_work_orders: int,
    properties: list[dict[str, Any]],
    units: list[dict[str, Any]],
    users: list[dict[str, Any]],
    now: datetime,
    with_names: bool = False,
) -> dict[str, Any]:
    """Open resident requests and to-dos, by unit. Pure function: Buildium JSON in, report out (tested offline).

    Tenant names are left out unless ``with_names`` is true (only the morning brief's own token asks for them,
    and it keeps them out of every saved note).
    """
    zone = _ny()
    today = now.astimezone(zone).date() if zone else (now - timedelta(hours=5)).date()
    props = {p.get("Id"): p for p in properties}
    unit_no = {u.get("Id"): str(u.get("UnitNumber") or "") for u in units}
    staff = {u.get("Id"): _person(u) for u in users}

    def row(task: dict[str, Any], kind: str) -> dict[str, Any]:
        prop = props.get((task.get("Property") or {}).get("Id"), {})
        line1 = str((prop.get("Address") or {}).get("AddressLine1") or "")
        unit = unit_no.get(task.get("UnitId"), "")
        created = _when(task.get("CreatedDateTime"))
        due = _day(task.get("DueDate"))
        text = f"{task.get('Title') or ''} {task.get('Description') or ''}"
        # Only tenants' requests are screened: the team's own to-dos ("Miami Fire final inspection") are not alarms.
        words = (
            sorted({m.group(0).lower() for m in SAFETY_WORDS.finditer(text)})
            if kind == "resident request"
            else []
        )
        out: dict[str, Any] = {
            "id": task.get("Id"),
            "kind": kind,
            "title": _short_title(str(task.get("Title") or "").strip(), line1, unit),
            "property": _address(prop) if prop else None,
            "unit": unit or None,
            "category": (task.get("Category") or {}).get("Name"),
            "status": task.get("TaskStatus"),
            "priority": task.get("Priority"),
            "created": created.date().isoformat() if created else None,
            "age_days": (now - created).days if created else None,
            "due": due.isoformat() if due else None,
            "overdue": bool(due and due < today),
            "assigned_to": staff.get(task.get("AssignedToUserId")),
            "possible_safety": bool(words),
        }
        if words:
            out["safety_words"] = words
        if with_names and kind == "resident request":
            out["requested_by"] = _person(task.get("RequestedByUserEntity"))
        return out

    def order(r: dict[str, Any]) -> tuple[Any, ...]:
        return (
            not r["possible_safety"],
            not r["overdue"],
            r["property"] or "",
            r["unit"] or "",
            -(r["age_days"] or 0),
            r["id"] or 0,
        )

    requests = sorted((row(t, "resident request") for t in resident_requests), key=order)
    todos = sorted((row(t, "to-do") for t in to_dos), key=order)
    every = requests + todos
    return {
        "read_at": _now_et_label(),
        "source": "Buildium (live read in this call)",
        "totals": {
            "open_work_orders": open_work_orders,
            "open_resident_requests": len(requests),
            "open_to_dos": len(todos),
            "overdue": sum(1 for r in every if r["overdue"]),
            "possible_safety": sum(1 for r in every if r["possible_safety"]),
            "unassigned": sum(1 for r in every if not r["assigned_to"]),
        },
        "resident_requests": requests,
        "to_dos": todos,
        "definitions": REQUEST_DEFINITIONS,
        "how_to_answer": (
            "Use these totals and lines as they are. Zero work orders does not mean nothing needs fixing: "
            "list the open resident requests. Never write tenant names into a note."
        ),
    }


def _ny() -> Any:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/New_York")
    except Exception:
        return None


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

    @mcp.tool()
    async def get_open_requests_report(with_names: bool = False) -> dict[str, Any]:
        """Open resident requests and to-dos (Buildium Tasks, status New or In progress), from a fresh read.

        Use this for any question about repairs, maintenance, what tenants asked for, open tasks or to-dos.
        Zero work orders does NOT mean nothing needs fixing: resident requests are separate from work orders.
        One call; the totals are already added up. Lines put possible safety items first, then overdue ones.

        Args:
            with_names: include the requesting tenant's name on resident requests. Default false. Never write
                names into a note.
        """
        properties = await _all(client, "/v1/rentals")
        units = await _all(client, "/v1/rentals/units")
        requests = await _all(client, "/v1/tasks/residentrequests", {"statuses": OPEN_TASK})
        to_dos = await _all(client, "/v1/tasks/todorequests", {"statuses": OPEN_TASK})
        work_orders = await _all(client, "/v1/workorders", {"statuses": OPEN_TASK})
        try:
            users = await _all(client, "/v1/users")  # staff, for "assigned to"; optional
        except Exception:
            users = []
        return build_open_requests(
            requests,
            to_dos,
            len(work_orders),
            properties,
            units,
            users,
            datetime.now(UTC),
            with_names,
        )
