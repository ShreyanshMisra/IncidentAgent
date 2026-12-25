def test_confirm_happy_path(client):
    resp = client.post("/api/checkout/confirm", json={"order_id": 1})
    assert resp.status_code == 200
