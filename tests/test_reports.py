"""Offline tests for the unit status report (made-up Buildium data, no network)."""

import asyncio
from datetime import date

from mcp_server_buildium.tools.reports import build_unit_status, register_report_tools

TODAY = date(2026, 12, 4)
PROPS = [
    {
        "Id": 1,
        "Address": {"AddressLine1": "3136-3138 Chippewa Drive", "City": "St. Louis", "State": "MO"},
        "NumberUnits": 2,
    },
    {
        "Id": 2,
        "Address": {"AddressLine1": "7222 Pennsylvania Avenue", "City": "St. Louis", "State": "MO"},
        "NumberUnits": 2,
    },
    {
        "Id": 3,
        "Address": {"AddressLine1": "851 NE 1st Avenue", "City": "Miami", "State": "FL"},
        "NumberUnits": 1,
    },
    {
        "Id": 4,
        "Address": {"AddressLine1": "2925 Gasconade", "City": "St. Louis", "State": "MO"},
        "NumberUnits": 1,
    },
    {
        "Id": 5,
        "Address": {"AddressLine1": "3529 Grace Avenue", "City": "St. Louis", "State": "MO"},
        "NumberUnits": 3,
    },
]
UNITS = [
    {"Id": 11, "PropertyId": 1, "UnitNumber": "3136", "IsUnitOccupied": False, "MarketRent": 1800},
    {"Id": 12, "PropertyId": 1, "UnitNumber": "3138", "IsUnitOccupied": True, "MarketRent": 1800},
    {"Id": 21, "PropertyId": 2, "UnitNumber": "1F", "IsUnitOccupied": False, "MarketRent": 950},
    {"Id": 22, "PropertyId": 2, "UnitNumber": "2F", "IsUnitOccupied": False, "MarketRent": 950},
    {"Id": 31, "PropertyId": 3, "UnitNumber": "5105", "IsUnitOccupied": True, "MarketRent": 8000},
    {"Id": 51, "PropertyId": 5, "UnitNumber": "1F", "IsUnitOccupied": True, "MarketRent": 1050},
    {
        "Id": 52,
        "PropertyId": 5,
        "UnitNumber": "2F",
        "IsUnitOccupied": False,
        "IsUnitListed": True,
        "MarketRent": 1500,
    },
]
LEASES = [
    # 3136: ended 12/1 but still Active, unit not occupied -> unclear
    {
        "Id": 163437,
        "UnitId": 11,
        "LeaseStatus": "Active",
        "LeaseType": "Fixed",
        "LeaseFromDate": "2025-12-01",
        "LeaseToDate": "2026-12-01",
        "AccountDetails": {"Rent": 1800},
    },
    # 3138: active, eviction pending
    {
        "Id": 2,
        "UnitId": 12,
        "LeaseStatus": "Active",
        "LeaseType": "Fixed",
        "LeaseFromDate": "2026-01-01",
        "LeaseToDate": "2026-12-31",
        "IsEvictionPending": True,
        "AccountDetails": {"Rent": 1800},
    },
    # 7222 1F: past lease ended 2026-10-31 -> vacant 34 days
    {
        "Id": 3,
        "UnitId": 21,
        "LeaseStatus": "Past",
        "LeaseFromDate": "2025-11-01",
        "LeaseToDate": "2026-10-31",
    },
    # 7222 2F: future lease
    {
        "Id": 4,
        "UnitId": 22,
        "LeaseStatus": "Future",
        "LeaseFromDate": "2027-01-01",
        "LeaseToDate": "2027-12-31",
    },
    # 5105: fixed, ends 2027-01-18
    {
        "Id": 5,
        "UnitId": 31,
        "LeaseStatus": "Active",
        "LeaseType": "Fixed",
        "LeaseFromDate": "2026-01-19",
        "LeaseToDate": "2027-01-18",
        "AccountDetails": {"Rent": 8000},
    },
    # Grace 1F: at will after its end date -> still occupied
    {
        "Id": 6,
        "UnitId": 51,
        "LeaseStatus": "Active",
        "LeaseType": "AtWill",
        "LeaseFromDate": "2024-01-01",
        "LeaseToDate": "2025-01-01",
        "AccountDetails": {"Rent": 1050},
    },
]
BALANCES = [
    {"LeaseId": 2, "UnitId": 12, "TotalBalance": 2500},
    {"LeaseId": 5, "UnitId": 31, "TotalBalance": 8000},
    {"LeaseId": 6, "UnitId": 51, "TotalBalance": 1050},
    {"LeaseId": 163437, "UnitId": 11, "TotalBalance": 1800},
]


def report(**kw):
    return build_unit_status(PROPS, UNITS, LEASES, BALANCES, TODAY, **kw)


def by_unit(r):
    return {(x["property"].split(",")[0], x["unit"]): x for x in r["units"]}


def test_every_unit_gets_exactly_one_status_and_counts_add_up():
    r = report()
    assert r["totals"]["units"] == 7 == sum(r["totals"]["by_status"].values())
    assert r["totals"]["by_status"] == {
        "eviction pending": 1,
        "occupied": 2,
        "unclear": 1,
        "vacant": 2,
        "vacant, lease signed": 1,
    }
    assert r["totals"]["open_balance"] == 13350.0


def test_each_case():
    u = by_unit(report())
    chip = u[("3136-3138 Chippewa Drive", "3136")]
    assert chip["status"] == "unclear"
    assert "ended 2026-12-01 but is still marked Active" in chip["reason"]
    assert u[("3136-3138 Chippewa Drive", "3138")]["status"] == "eviction pending"
    assert u[("7222 Pennsylvania Avenue", "1F")]["status"] == "vacant"
    assert u[("7222 Pennsylvania Avenue", "1F")]["days_vacant"] == 34
    assert u[("7222 Pennsylvania Avenue", "2F")]["status"] == "vacant, lease signed"
    assert u[("7222 Pennsylvania Avenue", "2F")]["lease_starts"] == "2027-01-01"
    assert u[("851 NE 1st Avenue", "5105")]["status"] == "occupied"
    assert u[("851 NE 1st Avenue", "5105")]["lease_end"] == "2027-01-18"
    assert u[("3529 Grace Avenue", "1F")]["status"] == "occupied"
    assert u[("3529 Grace Avenue", "1F")]["lease_end"] == "month-to-month"
    grace = u[("3529 Grace Avenue", "2F")]
    assert grace["status"] == "vacant"
    assert grace["listed"]
    assert grace["monthly_rent"] == 1500


def test_data_to_fix():
    fix = report()["data_to_fix"]
    assert any("2925 Gasconade" in f and "no unit record" in f for f in fix)
    assert any("3529 Grace Avenue" in f and "lists 3 units but Buildium has 2" in f for f in fix)
    assert any("lease 163437 ended 2026-12-01" in f for f in fix)
    assert not any(
        "lease 6 " in f for f in fix
    )  # an at-will lease past its end date is not a data problem


def test_filters_and_no_tenant_names():
    r = report(prop_filter="chippewa")
    assert {x["unit"] for x in r["units"]} == {"3136", "3138"}
    assert r["totals"]["units"] == 2
    assert {x["unit"] for x in report(status_filter="vacant")["units"]} == {"1F", "2F"}
    leases = [dict(x, CurrentTenants=[{"FirstName": "Jane", "LastName": "Doe"}]) for x in LEASES]
    out = str(build_unit_status(PROPS, UNITS, leases, BALANCES, TODAY))
    assert "Jane" not in out
    assert "Doe" not in out


def test_same_data_same_report():
    a, b = report(), report()
    a.pop("read_at")
    b.pop("read_at")
    assert a == b


class FakeClient:
    def __init__(self):
        self.calls = []

    async def raw_request(self, method, path, path_params=None, query=None, body=None):
        assert method == "GET"
        self.calls.append(path)
        data = {
            "/v1/rentals": PROPS,
            "/v1/rentals/units": UNITS,
            "/v1/leases/outstandingbalances": BALANCES,
        }
        if path == "/v1/leases":
            wanted = set(query["leasestatuses"])
            items = [x for x in LEASES if x["LeaseStatus"] in wanted]
        else:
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


def test_tool_reads_buildium_with_get_only_and_returns_the_report():
    mcp, client = FakeMCP(), FakeClient()
    register_report_tools(mcp, client)
    out = asyncio.run(mcp.tools["get_unit_status_report"]())
    assert out["totals"]["units"] == 7
    assert "how_to_answer" in out
    assert set(client.calls) == {
        "/v1/rentals",
        "/v1/rentals/units",
        "/v1/leases",
        "/v1/leases/outstandingbalances",
    }
