from datetime import timedelta

from entagon.utils import month_bounds, utcnow


def _position(auth, **overrides):
    body = {
        "platform_id": "binance",
        "environment": "paper",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 1,
        "entry_price": 100,
    }
    body.update(overrides)
    return body


def _trade(auth, **overrides):
    now = utcnow()
    closed = now - timedelta(hours=1)
    if closed.date() != now.date():
        # Near UTC midnight "an hour ago" is yesterday; the daily summary is keyed on the
        # closed date, so keep the sample trade inside today whatever the wall clock says.
        closed = now
    body = {
        "platform_id": "binance",
        "environment": "paper",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 1,
        "entry_price": 100,
        "exit_price": 110,
        "fees": 1,
        "opened_at": (closed - timedelta(hours=4)).isoformat(),
        "closed_at": closed.isoformat(),
    }
    body.update(overrides)
    return body


def test_balance_upsert_and_totals(client, auth):
    first = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[
            {
                "platform_id": "binance",
                "environment": "paper",
                "currency": "USDT",
                "free": 1000,
                "locked": 100,
            }
        ],
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["items"][0]["equity"] == 1100.0
    assert body["totals"] == [{"currency": "USDT", "equity": 1100.0}]

    second = client.put(
        "/api/v1/balances",
        headers=auth,
        json=[
            {
                "platform_id": "binance",
                "environment": "paper",
                "currency": "USDT",
                "free": 1200,
                "equity": 1200,
            }
        ],
    ).json()
    assert len(second["items"]) == 1
    assert second["totals"][0]["equity"] == 1200.0

    filtered = client.get("/api/v1/balances?environment=live", headers=auth).json()
    assert filtered["items"] == []


def test_duplicate_balance_rows_in_one_request(client, auth):
    row = {
        "platform_id": "binance",
        "environment": "paper",
        "currency": "USDT",
        "free": 1,
    }
    response = client.put("/api/v1/balances", headers=auth, json=[row, row])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "duplicate_balance"


def test_position_lifecycle_and_pnl(client, auth):
    created = client.post(
        "/api/v1/positions", headers=auth, json=_position(auth, quantity=2, mark_price=110)
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["unrealized_pnl"] == 20.0
    assert body["pnl_pct"] == 10.0
    assert body["status"] == "open"

    updated = client.patch(
        f"/api/v1/positions/{body['id']}", headers=auth, json={"mark_price": 90}
    )
    assert updated.status_code == 200
    assert updated.json()["unrealized_pnl"] == -20.0
    assert updated.json()["pnl_pct"] == -10.0


def test_short_position_pnl(client, auth):
    body = client.post(
        "/api/v1/positions",
        headers=auth,
        json=_position(auth, side="short", quantity=1, entry_price=100, mark_price=90),
    ).json()
    assert body["unrealized_pnl"] == 10.0


def test_live_position_requires_credential(client, auth):
    response = client.post(
        "/api/v1/positions", headers=auth, json=_position(auth, environment="live")
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "credential_required"
    assert error["details"]["environment"] == "live"


def test_negative_quantity_is_rejected(client, auth):
    response = client.post("/api/v1/positions", headers=auth, json=_position(auth, quantity=-1))
    assert response.status_code == 422


def test_position_pagination(client, auth):
    now = utcnow()
    ids = []
    for index in range(5):
        response = client.post(
            "/api/v1/positions",
            headers=auth,
            json=_position(auth, opened_at=(now - timedelta(minutes=index)).isoformat()),
        )
        assert response.status_code == 201
        ids.append(response.json()["id"])

    first = client.get("/api/v1/positions?limit=2", headers=auth).json()
    assert len(first["items"]) == 2
    assert first["items"][0]["id"] == ids[0]
    assert first["next_cursor"]

    second = client.get(
        f"/api/v1/positions?limit=2&cursor={first['next_cursor']}", headers=auth
    ).json()
    assert [row["id"] for row in second["items"]] == [ids[2], ids[3]]

    third = client.get(
        f"/api/v1/positions?limit=2&cursor={second['next_cursor']}", headers=auth
    ).json()
    assert [row["id"] for row in third["items"]] == [ids[4]]
    assert third["next_cursor"] is None


def test_invalid_cursor_is_400(client, auth):
    response = client.get("/api/v1/positions?cursor=garbage", headers=auth)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cursor"


def test_trade_pnl_and_listing(client, auth):
    created = client.post("/api/v1/trades", headers=auth, json=_trade(auth))
    assert created.status_code == 201, created.text
    assert created.json()["realized_pnl"] == 9.0

    short = client.post(
        "/api/v1/trades",
        headers=auth,
        json=_trade(auth, platform_id="bybit", side="short", exit_price=90, fees=0),
    )
    assert short.json()["realized_pnl"] == 10.0

    listing = client.get("/api/v1/trades?platform_id=binance", headers=auth).json()
    assert len(listing["items"]) == 1
    assert listing["items"][0]["realized_pnl"] == 9.0

    filtered = client.get(
        "/api/v1/trades?from=2000-01-01T00:00:00Z&to=2000-01-02T00:00:00Z", headers=auth
    ).json()
    assert filtered["items"] == []


def test_closed_before_opened_is_rejected(client, auth):
    now = utcnow()
    response = client.post(
        "/api/v1/trades",
        headers=auth,
        json=_trade(
            auth,
            opened_at=now.isoformat(),
            closed_at=(now - timedelta(hours=2)).isoformat(),
        ),
    )
    assert response.status_code == 422


def test_idempotent_position_post(client, auth):
    headers = {**auth, "Idempotency-Key": "idem-pos-1"}
    payload = _position(auth, external_id="order-1")
    first = client.post("/api/v1/positions", headers=headers, json=payload)
    second = client.post("/api/v1/positions", headers=headers, json=payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert len(client.get("/api/v1/positions", headers=auth).json()["items"]) == 1


def test_daily_and_monthly_summaries(client, auth):
    now = utcnow()
    today = now.date().isoformat()

    client.put(
        "/api/v1/balances",
        headers=auth,
        json=[
            {
                "platform_id": "binance",
                "environment": "paper",
                "currency": "USDT",
                "free": 1000,
                "equity": 1000,
            },
            {
                "platform_id": "exness",
                "environment": "paper",
                "currency": "USD",
                "free": 2000,
                "equity": 2000,
            },
        ],
    )

    for payload in (
        _trade(auth, exit_price=110, fees=1),  # +9 binance
        _trade(auth, exit_price=90, fees=0),  # -10? no: long 90 -> -10 binance
        _trade(auth, platform_id="exness", exit_price=105, fees=0),  # +5 exness
    ):
        assert client.post("/api/v1/trades", headers=auth, json=payload).status_code == 201

    daily = client.get(f"/api/v1/summaries/daily?date={today}", headers=auth)
    assert daily.status_code == 200, daily.text
    body = daily.json()
    assert body["granularity"] == "daily"
    assert body["totals"]["capital"] == 3000.0
    assert body["totals"]["take_profit"] == 14.0
    assert body["totals"]["stop_loss"] == -10.0
    assert body["totals"]["realized_pnl"] == 4.0
    assert body["totals"]["trades"] == 3

    binance = next(row for row in body["platforms"] if row["platform_id"] == "binance")
    assert binance["win_rate"] == 0.5
    assert binance["capital"] == 1000.0

    month_start, _ = month_bounds(now.year, now.month)
    previous_close = month_start - timedelta(hours=2)
    client.post(
        "/api/v1/trades",
        headers=auth,
        json=_trade(
            auth,
            opened_at=(previous_close - timedelta(hours=1)).isoformat(),
            closed_at=previous_close.isoformat(),
        ),
    )
    monthly = client.get(
        f"/api/v1/summaries/monthly?month={now.year}-{now.month:02d}", headers=auth
    ).json()
    assert monthly["totals"]["trades"] == 3

    bad = client.get("/api/v1/summaries/monthly?month=2025-13", headers=auth)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_month"


def test_overview_composes_platforms(client, auth):
    client.put(
        "/api/v1/balances",
        headers=auth,
        json=[
            {
                "platform_id": "binance",
                "environment": "paper",
                "currency": "USDT",
                "free": 500,
                "equity": 500,
            }
        ],
    )
    client.post("/api/v1/positions", headers=auth, json=_position(auth, mark_price=120))
    body = client.get("/api/v1/overview", headers=auth).json()
    assert body["balances_total"] == 500.0
    assert body["open_positions"] == 1
    assert body["unrealized_pnl"] == 20.0
    platform = next(p for p in body["platforms"] if p["platform_id"] == "binance")
    assert platform["name"] == "Binance"
    assert platform["open_positions"] == 1
    assert platform["environments"] == ["paper"]
