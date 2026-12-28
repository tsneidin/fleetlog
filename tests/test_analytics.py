from app.analytics import compute_fuel_efficiency, haversine_miles


def test_auto_mpg_partial_and_missed():
    rows = [
        {"id": 1, "logged_at": "2026-01-01", "meter_reading": 10000, "quantity": 10, "unit_price": 3.0, "total_cost": 30, "full_tank": 1, "missed_previous": 0},
        {"id": 2, "logged_at": "2026-01-10", "meter_reading": 10150, "quantity": 5, "unit_price": 3.0, "total_cost": 15, "full_tank": 0, "missed_previous": 0},
        {"id": 3, "logged_at": "2026-01-20", "meter_reading": 10400, "quantity": 15, "unit_price": 3.0, "total_cost": 45, "full_tank": 1, "missed_previous": 0},
        {"id": 4, "logged_at": "2026-02-01", "meter_reading": 11000, "quantity": 10, "unit_price": 3.0, "total_cost": 30, "full_tank": 1, "missed_previous": 1},
    ]
    res = compute_fuel_efficiency(rows, "auto")
    assert res["unit"] == "MPG"
    assert res["points"][2]["efficiency"] == 20.0
    assert res["points"][3]["efficiency"] is None


def test_plane_gph():
    rows = [
        {"id": 1, "logged_at": "2026-05-01", "meter_reading": 100.0, "quantity": 20, "unit_price": 6.5, "total_cost": 130, "full_tank": 1, "missed_previous": 0},
        {"id": 2, "logged_at": "2026-05-05", "meter_reading": 102.5, "quantity": 25, "unit_price": 6.5, "total_cost": 162.5, "full_tank": 1, "missed_previous": 0},
    ]
    res = compute_fuel_efficiency(rows, "plane")
    assert res["unit"] == "GPH"
    assert res["avg_efficiency"] == 10.0
    assert haversine_miles(43.07, -89.40, 43.07, -89.40) == 0.0
