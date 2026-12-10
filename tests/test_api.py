"""Integration tests: HTTP request -> FastAPI -> DeviceService -> SQLite -> response."""

from backend.models import Device, DeviceStatus, Ticket
from tests.conftest import ADMIN_HEADERS, Api

OLD_LAPTOP = {
    "asset_tag": "IT-9001",
    "serial": "SNTEST0001",
    "type": "laptop",
    "model": "Aster L14",
    "location": "Building A",
    "purchase_date": "2020-01-15",
    "warranty_end": "2023-01-15",
}


def test_api_ticket_flow(api: Api):
    client = api.client

    # Add a device.
    response = client.post("/devices", json=OLD_LAPTOP)
    assert response.status_code == 201
    device_id = response.json()["id"]

    # Open a ticket for it.
    response = client.post(
        f"/devices/{device_id}/tickets",
        json={"category": "battery", "description": "Battery drains fast"},
    )
    assert response.status_code == 201
    ticket = response.json()
    assert ticket["device_id"] == device_id
    assert ticket["closed_at"] is None

    # The detail shows the ticket and an updated assessment:
    # age > 5 y (+2), warranty expired (+1), 1 recent ticket (+0) = 3, MONITOR.
    response = client.get(f"/devices/{device_id}")
    assert response.status_code == 200
    detail = response.json()
    assert [t["id"] for t in detail["tickets"]] == [ticket["id"]]
    assert detail["status"] == "in_repair"
    assert detail["assessment"]["score"] == 3
    assert detail["assessment"]["verdict"] == "MONITOR"

    # The ticket is counted in the current month of the dashboard series.
    months = client.get("/stats/tickets-per-month").json()
    assert len(months) == 12
    assert months[-1]["opened"] == 1
    assert sum(m["opened"] for m in months) == 1

    # The rows really are in the database.
    with api.session_factory() as session:
        stored = session.get(Ticket, ticket["id"])
        assert stored is not None
        assert stored.device_id == device_id
        assert session.get(Device, device_id).status == DeviceStatus.IN_REPAIR

    # During maintenance, writes get 503 and reads still work.
    response = client.post("/admin/maintenance", json={"enabled": True}, headers=ADMIN_HEADERS)
    assert response.status_code == 200
    response = client.post(
        f"/devices/{device_id}/tickets",
        json={"category": "display", "description": "Dead pixels"},
    )
    assert response.status_code == 503
    assert "Retry-After" in response.headers
    assert client.get(f"/devices/{device_id}").status_code == 200

    # After maintenance the ticket can be closed and the device is active again.
    client.post("/admin/maintenance", json={"enabled": False}, headers=ADMIN_HEADERS)
    response = client.patch(f"/tickets/{ticket['id']}/close")
    assert response.status_code == 200
    assert response.json()["closed_at"] is not None
    assert client.get(f"/devices/{device_id}").json()["status"] == "active"


def test_api_error_responses(api: Api):
    client = api.client
    device_id = client.post("/devices", json=OLD_LAPTOP).json()["id"]

    # 404: unknown device or ticket
    assert client.get("/devices/999").status_code == 404
    assert client.patch("/tickets/999/close").status_code == 404

    # 409: duplicate asset tag; closing a ticket twice
    response = client.post("/devices", json=OLD_LAPTOP)
    assert response.status_code == 409
    assert "IT-9001" in response.json()["detail"]
    ticket_id = client.post(
        f"/devices/{device_id}/tickets", json={"category": "other", "description": "Hinge"}
    ).json()["id"]
    assert client.patch(f"/tickets/{ticket_id}/close").status_code == 200
    assert client.patch(f"/tickets/{ticket_id}/close").status_code == 409

    # 422: invalid body or filter
    bad_dates = {**OLD_LAPTOP, "asset_tag": "IT-9002", "warranty_end": "2019-01-01"}
    assert client.post("/devices", json=bad_dates).status_code == 422
    assert client.get("/devices", params={"verdict": "MAYBE"}).status_code == 422

    # 401: admin endpoints without the right token
    assert client.get("/admin/verify").status_code == 401
    assert client.get("/admin/verify", headers={"X-Admin-Token": "wrong"}).status_code == 401
