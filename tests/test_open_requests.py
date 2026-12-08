"""Offline tests for the open requests report (made-up Buildium data and names, no network)."""

import asyncio
from datetime import UTC, datetime

from mcp_server_buildium.tools.reports import build_open_requests, register_report_tools

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)  # 10:00 ET
PROPS = [
    {"Id": 1, "Address": {"AddressLine1": "100 Oak Street", "City": "St. Louis", "State": "MO"}},
    {"Id": 2, "Address": {"AddressLine1": "200 Elm Avenue", "City": "St. Louis", "State": "MO"}},
]
UNITS = [
    {"Id": 11, "PropertyId": 1, "UnitNumber": "1"},
    {"Id": 21, "PropertyId": 2, "UnitNumber": "2"},
]
USERS = [{"Id": 7, "FirstName": "Sam", "LastName": "Staff"}]
TENANT = {"Type": "RentalTenant", "Id": 99, "FirstName": "Jane", "LastName": "Doe"}


def req(id_, title, prop, unit, created, desc="", **extra):
    return {
        "Id": id_,
        "Title": title,
        "Description": desc,
        "Property": {"Id": prop, "Type": "Rental"},
        "UnitId": unit,
        "TaskStatus": "New",
        "Priority": "Normal",
        "Category": {"Id": 1, "Name": "Maintenance Request"},
        "CreatedDateTime": created,
        "RequestedByUserEntity": TENANT,
        **extra,
    }


REQUESTS = [
    req(
        1,
        "Ceiling fan and light at 200 Elm Avenue - 2",
        2,
        21,
        "2026-12-07T23:56:00Z",
        "Has not worked since I moved in",
    ),
    req(
        2,
        "Basement door at 200 Elm Avenue - 2",
        2,
        21,
        "2026-12-07T23:54:00Z",
        "The window has no glass so anyone can reach in and unlock it",
    ),
    req(
        3,
        "Garage door at 100 Oak Street - 1",
        1,
        11,
        "2026-12-07T18:45:00Z",
        "Opener never received",
    ),
]
TODOS = [
    {
        "Id": 50,
        "Title": "City of Miami Fire final inspection",
        "TaskStatus": "New",
        "Priority": "Normal",
        "DueDate": "2026-11-30",
        "CreatedDateTime": "2026-11-30T07:52:00Z",
        "AssignedToUserId": 7,
    },
    {
        "Id": 51,
        "Title": "Sheriff lockout date",
        "TaskStatus": "New",
        "Priority": "Normal",
        "CreatedDateTime": "2026-11-30T06:58:00Z",
    },
]


def report(with_names=False):
    return build_open_requests(REQUESTS, TODOS, 0, PROPS, UNITS, USERS, NOW, with_names)


def test_totals_add_up_and_zero_work_orders_still_lists_requests():
    out = report()
    t = out["totals"]
    assert t["open_work_orders"] == 0
    assert t["open_resident_requests"] == 3
    assert t["open_to_dos"] == 2
    assert t["overdue"] == 1  # the to-do due 2026-11-30
    assert t["possible_safety"] == 1
    assert t["unassigned"] == 4


def test_safety_first_and_only_on_resident_requests():
    out = report()
    first = out["resident_requests"][0]
    assert first["id"] == 2
    assert first["possible_safety"]
    assert "no glass" in first["safety_words"]
    assert "unlock" in first["safety_words"]
    # "Fire" in a team to-do and "lockout" are not alarms
    assert not any(r["possible_safety"] for r in out["to_dos"])


def test_overdue_to_do_first_with_staff_name():
    todo = report()["to_dos"][0]
    assert todo["id"] == 50
    assert todo["overdue"]
    assert todo["due"] == "2026-11-30"
    assert todo["assigned_to"] == "Sam Staff"


def test_rows_by_unit_with_short_title_and_age():
    r = {x["id"]: x for x in report()["resident_requests"]}
    assert r[1]["title"] == "Ceiling fan and light"
    assert r[1]["property"] == "200 Elm Avenue, St. Louis, MO"
    assert r[1]["unit"] == "2"
    assert r[3]["age_days"] == 0
    assert r[3]["created"] == "2026-12-07"


def test_names_only_when_asked():
    plain = report()
    assert "Jane" not in str(plain)
    assert "Doe" not in str(plain)
    named = report(with_names=True)
    assert {x["requested_by"] for x in named["resident_requests"]} == {"Jane Doe"}
    assert all("requested_by" not in x for x in named["to_dos"])


class FakeClient:
    def __init__(self):
        self.calls = []

    async def raw_request(self, method, path, path_params=None, query=None, body=None):
        assert method == "GET"
        self.calls.append((path, tuple((query or {}).get("statuses") or ())))
        data = {
            "/v1/rentals": PROPS,
            "/v1/rentals/units": UNITS,
            "/v1/tasks/residentrequests": REQUESTS,
            "/v1/tasks/todorequests": TODOS,
            "/v1/workorders": [],
            "/v1/users": USERS,
        }
        items = data[path]
        return {"items": items, "count": len(items)}


class FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn

        return deco


def test_tool_reads_open_tasks_with_get_only():
    mcp, client = FakeMCP(), FakeClient()
    register_report_tools(mcp, client)
    out = asyncio.run(mcp.tools["get_open_requests_report"]())
    assert out["totals"]["open_resident_requests"] == 3
    asked = dict(client.calls)
    for path in ("/v1/tasks/residentrequests", "/v1/tasks/todorequests", "/v1/workorders"):
        assert asked[path] == ("New", "InProgress")
    assert "Jane" not in str(out)


def test_plain_answer_is_written_by_code_exactly():
    out = report(with_names=True)
    assert out["answer"] == "\n".join(
        [
            "Yes: 1 to-do is past due and 3 repair requests from tenants are waiting. "
            "None of the repair requests is assigned to anyone yet.",
            "",
            "⚠️ **Needs attention first**",
            "• 200 Elm Avenue #2: Basement door (possible safety issue), reported Dec 7",
            "",
            "**To-dos past due**",
            "• City of Miami Fire final inspection: due Nov 30 (Sam Staff)",
            "",
            "**Repair requests from tenants**",
            "• 200 Elm Avenue #2 (2, since Dec 7, not assigned yet): Basement door, Ceiling fan and light",
            "• 100 Oak Street #1 (1, since Dec 7, not assigned yet): Garage door",
            "",
            "**Other open to-dos**",
            "• Sheriff lockout date: no due date (no owner)",
            "",
            "No repair order has been created yet.",
            "(Buildium, 10:00 AM ET)",
        ]
    )
    for word in ("Jane", "Doe", "unassigned", "work order", "resident request", "overdue", "|"):
        assert word not in out["answer"]


def test_report_section_for_the_morning_report():
    assert report()["report_section"] == "\n".join(
        [
            "3 open repair requests from tenants, 2 to-dos (1 past due), 0 repair orders",
            "- 200 Elm Avenue #2: 2 requests since Dec 7, not assigned yet: "
            "Basement door (possible safety issue), Ceiling fan and light",
            "- 100 Oak Street #1: 1 request since Dec 7, not assigned yet: Garage door",
            "- City of Miami Fire final inspection: due Nov 30 (past due), Sam Staff",
            "- Sheriff lockout date: open since Nov 30, no owner",
        ]
    )


def test_nothing_due_answer():
    out = build_open_requests([], [], 0, PROPS, UNITS, USERS, NOW)
    assert (
        out["answer"].splitlines()[0]
        == "Nothing is due: no repair requests from tenants and no past-due to-dos."
    )
    assert "repair order" not in out["answer"]


def test_answer_only_and_report_only_return_just_the_text():
    mcp, client = FakeMCP(), FakeClient()
    register_report_tools(mcp, client)
    only = asyncio.run(mcp.tools["get_open_requests_report"](answer_only=True))
    assert set(only) == {"answer", "how_to_answer"}
    assert only["answer"].startswith("Yes: 1 to-do is past due and 3 repair requests")
    section = asyncio.run(mcp.tools["get_open_requests_report"](report_only=True))
    assert set(section) == {"report_section", "how_to_answer"}
    assert "Jane" not in str(only) + str(section)
