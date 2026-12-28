import math
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[: len(fmt) + 2 if "%H" in fmt else 10], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _month_key(s: str | None) -> str:
    return (s or "")[:7] or "unknown"


def _year_key(s: str | None) -> str:
    return (s or "")[:4] or "unknown"


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def compute_fuel_efficiency(
    fuel_rows: list[dict[str, Any]], asset_kind: str = "auto"
) -> dict[str, Any]:
    ordered = sorted(fuel_rows, key=lambda r: (r["logged_at"], r.get("meter_reading") or 0))
    points: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []

    is_hourly = asset_kind in ("plane", "boat")
    prev_full_meter: float | None = None
    accum_gal = 0.0
    valid_vals: list[float] = []

    for r in ordered:
        meter = r.get("meter_reading")
        qty = float(r.get("quantity") or 0)
        full = bool(r.get("full_tank"))
        missed = bool(r.get("missed_previous"))
        eff: float | None = None

        if missed:
            prev_full_meter = meter if (full and meter is not None) else None
            accum_gal = 0.0
        elif prev_full_meter is None:
            if full and meter is not None:
                prev_full_meter = meter
            accum_gal = 0.0
        else:
            accum_gal += qty
            if full and meter is not None and meter > prev_full_meter and accum_gal > 0:
                delta = meter - prev_full_meter
                raw_eff = (accum_gal / delta) if is_hourly else (delta / accum_gal)
                # Guard against obvious typos (e.g., 500 MPG or 0.5 MPG)
                if (is_hourly and 0.5 <= raw_eff <= 250) or (not is_hourly and 2.0 <= raw_eff <= 150):
                    eff = round(raw_eff, 2)
                    valid_vals.append(eff)
                prev_full_meter = meter
                accum_gal = 0.0

        rolling = None
        if len(valid_vals) >= 2:
            window = valid_vals[-6:]
            rolling = round(sum(window) / len(window), 2)
            if eff is not None and len(valid_vals) >= 4:
                drop_threshold = rolling * (1.15 if is_hourly else 0.85)
                if (is_hourly and eff > drop_threshold) or (not is_hourly and eff < drop_threshold):
                    anomalies.append({
                        "date": (r.get("logged_at") or "")[:10],
                        "meter": meter,
                        "value": eff,
                        "rolling": rolling,
                        "unit": "GPH" if is_hourly else "MPG",
                        "message": f"{eff} {'GPH' if is_hourly else 'MPG'} vs {rolling} rolling avg",
                    })

        points.append({
            "id": r.get("id"),
            "date": (r.get("logged_at") or "")[:10],
            "meter": meter,
            "quantity": round(qty, 3),
            "unit_price": round(float(r.get("unit_price") or 0), 3),
            "total_cost": round(float(r.get("total_cost") or 0), 2),
            "place_name": r.get("place_name"),
            "efficiency": eff,
            "rolling": rolling,
            "full_tank": full,
            "missed_previous": missed,
        })

    # Overall span calculation
    meters = [float(r["meter_reading"]) for r in ordered if r.get("meter_reading") is not None]
    total_qty = sum(float(r.get("quantity") or 0) for r in ordered)
    total_cost = sum(float(r.get("total_cost") or 0) for r in ordered)
    prices = [float(r["unit_price"]) for r in ordered if float(r.get("unit_price") or 0) > 0]

    meter_span = (max(meters) - min(meters)) if len(meters) >= 2 else 0.0
    avg_eff = (
        round(sum(valid_vals) / len(valid_vals), 2)
        if valid_vals
        else (
            round((total_qty / meter_span) if is_hourly else (meter_span / total_qty), 2)
            if meter_span > 0 and total_qty > 0
            else None
        )
    )

    dt_first = _parse_dt(ordered[0]["logged_at"]) if ordered else None
    dt_last = _parse_dt(ordered[-1]["logged_at"]) if ordered else None
    years = ((dt_last - dt_first).days / 365.25) if (dt_first and dt_last and dt_last > dt_first) else 0.0
    meter_per_year = round(meter_span / years, 1) if years > 0.05 else 0.0

    return {
        "unit": "GPH" if is_hourly else "MPG",
        "points": points,
        "anomalies": anomalies[-5:],
        "avg_efficiency": avg_eff,
        "total_quantity": round(total_qty, 2),
        "total_cost": round(total_cost, 2),
        "avg_price": round(total_cost / total_qty, 3) if total_qty > 0 else 0.0,
        "min_price": round(min(prices), 3) if prices else 0.0,
        "max_price": round(max(prices), 3) if prices else 0.0,
        "meter_min": min(meters) if meters else None,
        "meter_max": max(meters) if meters else None,
        "meter_span": round(meter_span, 1),
        "years_tracked": round(years, 1),
        "meter_per_year": meter_per_year,
        "fuel_cost_per_unit": round(total_cost / meter_span, 3) if meter_span > 0 else None,
    }


def _expense_bucket(name: str | None) -> str:
    n = (name or "").lower()
    if "insur" in n:
        return "insurance"
    if any(k in n for k in ("hangar", "slip", "mooring", "storage", "winter", "shrink")):
        return "storage"
    if any(k in n for k in ("regis", "tax", "fine", "toll", "parking")):
        return "registration_tax"
    return "other"


def asset_dashboard_data(conn: sqlite3.Connection, asset_id: int) -> dict[str, Any]:
    asset = dict(conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone())
    fuel_rows = [
        dict(r)
        for r in conn.execute(
            """SELECT f.*, p.name AS place_name, p.lat AS place_lat, p.lon AS place_lon,
                      p.code AS place_code, ft.name AS fuel_type_name
               FROM fuel_logs f
               LEFT JOIN places p ON p.id = f.place_id
               LEFT JOIN fuel_types ft ON ft.id = f.fuel_type_id
               WHERE f.asset_id = ?
               ORDER BY f.logged_at DESC""",
            (asset_id,),
        ).fetchall()
    ]
    maint_rows = [
        dict(r)
        for r in conn.execute(
            """SELECT m.*, p.name AS place_name
               FROM maintenance_logs m
               LEFT JOIN places p ON p.id = m.place_id
               WHERE m.asset_id = ?
               ORDER BY m.logged_at DESC""",
            (asset_id,),
        ).fetchall()
    ]
    for m in maint_rows:
        m["items"] = [
            dict(i)
            for i in conn.execute(
                """SELECT mi.*, st.name AS service_type_name
                   FROM maintenance_items mi
                   LEFT JOIN service_types st ON st.id = mi.service_type_id
                   WHERE mi.maintenance_log_id = ?""",
                (m["id"],),
            ).fetchall()
        ]
    expense_rows = [
        dict(r)
        for r in conn.execute(
            """SELECT e.*, et.name AS expense_type_name, p.name AS place_name
               FROM expenses e
               LEFT JOIN expense_types et ON et.id = e.expense_type_id
               LEFT JOIN places p ON p.id = e.place_id
               WHERE e.asset_id = ?
               ORDER BY e.logged_at DESC""",
            (asset_id,),
        ).fetchall()
    ]
    policies = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM insurance_policies WHERE asset_id = ? ORDER BY active DESC, expiration_date ASC",
            (asset_id,),
        ).fetchall()
    ]
    reminders = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM reminders WHERE asset_id = ? AND status = 'active' ORDER BY due_date ASC, due_meter ASC",
            (asset_id,),
        ).fetchall()
    ]

    eff = compute_fuel_efficiency(fuel_rows, asset["kind"])

    # Totals & yearly breakdown
    yearly: dict[str, dict[str, float]] = defaultdict(
        lambda: {"fuel": 0.0, "maintenance": 0.0, "insurance": 0.0, "storage": 0.0, "registration_tax": 0.0, "other": 0.0}
    )
    usage_by_year: dict[str, list[float]] = defaultdict(list)
    reason_totals: dict[str, dict[str, Any]] = defaultdict(lambda: {"fills": 0, "cost": 0.0, "qty": 0.0})
    station_stats: dict[str, dict[str, Any]] = {}

    for f in fuel_rows:
        y = _year_key(f["logged_at"])
        cost = float(f["total_cost"] or 0)
        qty = float(f["quantity"] or 0)
        yearly[y]["fuel"] += cost
        if f.get("meter_reading") is not None:
            usage_by_year[y].append(float(f["meter_reading"]))
        reason = f.get("reason") or "Personal / Untagged"
        reason_totals[reason]["fills"] += 1
        reason_totals[reason]["cost"] += cost
        reason_totals[reason]["qty"] += qty

        if f.get("place_name"):
            key = f["place_name"]
            st = station_stats.setdefault(
                key,
                {
                    "name": key,
                    "code": f.get("place_code"),
                    "lat": f.get("place_lat"),
                    "lon": f.get("place_lon"),
                    "fills": 0,
                    "total_cost": 0.0,
                    "total_qty": 0.0,
                    "last_price": 0.0,
                    "last_date": "",
                },
            )
            st["fills"] += 1
            st["total_cost"] += cost
            st["total_qty"] += qty
            if f["logged_at"] >= st["last_date"]:
                st["last_date"] = f["logged_at"]
                st["last_price"] = round(float(f.get("unit_price") or 0), 3)

    maint_total = 0.0
    for m in maint_rows:
        cost = float(m["total_cost"] or 0)
        maint_total += cost
        yearly[_year_key(m["logged_at"])]["maintenance"] += cost
        if m.get("meter_reading") is not None:
            usage_by_year[_year_key(m["logged_at"])].append(float(m["meter_reading"]))

    exp_totals: dict[str, float] = defaultdict(float)
    for e in expense_rows:
        amt = float(e["amount"] or 0)
        b = _expense_bucket(e.get("expense_type_name"))
        exp_totals[b] += amt
        yearly[_year_key(e["logged_at"])][b] += amt

    # Insurance annual run-rate (for wet vs dry plane cost / TCO visibility)
    annual_ins_policy = sum(
        float(p["premium"] or 0)
        * {"monthly": 12, "quarterly": 4, "semiannual": 2, "annual": 1}.get(p.get("billing_cycle", "annual"), 1)
        for p in policies
        if p.get("active")
    )

    grand_total = eff["total_cost"] + maint_total + sum(exp_totals.values())
    span = eff["meter_span"]
    cost_per_unit = round(grand_total / span, 3) if span > 0 else None

    # Usage delta per year (for bar chart)
    usage_years = []
    for y in sorted(usage_by_year.keys()):
        ms = usage_by_year[y]
        usage_years.append({"year": y, "delta": round(max(ms) - min(ms), 1) if len(ms) >= 2 else 0.0})

    # Leaderboard sorted by fills
    leaderboard = []
    for st in station_stats.values():
        avg_p = round(st["total_cost"] / st["total_qty"], 3) if st["total_qty"] > 0 else 0.0
        leaderboard.append({**st, "avg_price": avg_p, "total_cost": round(st["total_cost"], 2), "total_qty": round(st["total_qty"], 1)})
    leaderboard.sort(key=lambda s: (-s["fills"], s["avg_price"]))

    # Reminder forecasts using meter pace
    latest_meter = eff["meter_max"]
    today = date.today()
    for rem in reminders:
        status = "ok"
        forecast = None
        if rem.get("due_date"):
            try:
                dd = date.fromisoformat(rem["due_date"][:10])
                days = (dd - today).days
                rem["days_until"] = days
                if days < 0:
                    status = "overdue"
                elif days <= 30:
                    status = "soon"
            except ValueError:
                pass
        if rem.get("due_meter") is not None and latest_meter is not None:
            left = float(rem["due_meter"]) - latest_meter
            rem["meter_until"] = round(left, 1)
            if left <= 0:
                status = "overdue"
            elif left <= (25 if asset["kind"] in ("plane", "boat") else 1000):
                status = "soon" if status == "ok" else status
            if left > 0 and eff["meter_per_year"] > 0:
                months_left = (left / eff["meter_per_year"]) * 12
                forecast = f"~{months_left:.1f} mo at current pace"
        rem["urgency"] = status
        rem["forecast"] = forecast

    # Category totals for donut
    category_totals = {
        "Fuel": round(eff["total_cost"], 2),
        "Maintenance": round(maint_total, 2),
        "Insurance": round(exp_totals["insurance"], 2),
        "Storage/Hangar/Slip": round(exp_totals["storage"], 2),
        "Reg/Tax": round(exp_totals["registration_tax"], 2),
        "Other": round(exp_totals["other"], 2),
    }

    # Wet vs Dry hourly cost (especially meaningful for plane/boat)
    wet_hourly = None
    dry_hourly = None
    if asset["kind"] in ("plane", "boat") and eff["meter_per_year"] > 0:
        annual_fixed = annual_ins_policy + (exp_totals["storage"] / max(eff["years_tracked"], 1))
        annual_var_no_fuel = maint_total / max(eff["years_tracked"], 1)
        fuel_per_hr = eff["fuel_cost_per_unit"] or 0.0
        dry_hourly = round((annual_fixed + annual_var_no_fuel) / eff["meter_per_year"], 2)
        wet_hourly = round(dry_hourly + fuel_per_hr, 2)

    return {
        "asset": asset,
        "eff": eff,
        "latest_meter": latest_meter,
        "maint_total": round(maint_total, 2),
        "exp_total": round(sum(exp_totals.values()), 2),
        "grand_total": round(grand_total, 2),
        "cost_per_unit": cost_per_unit,
        "wet_hourly": wet_hourly,
        "dry_hourly": dry_hourly,
        "annual_ins_policy": round(annual_ins_policy, 2),
        "yearly": [{"year": y, **{k: round(v, 2) for k, v in yearly[y].items()}} for y in sorted(yearly.keys())],
        "usage_years": usage_years,
        "category_totals": category_totals,
        "reason_totals": [
            {"reason": k, "fills": v["fills"], "cost": round(v["cost"], 2), "qty": round(v["qty"], 1)}
            for k, v in sorted(reason_totals.items(), key=lambda x: -x[1]["cost"])
        ],
        "leaderboard": leaderboard,
        "fuel_rows": fuel_rows,
        "maint_rows": maint_rows,
        "expense_rows": expense_rows,
        "policies": policies,
        "reminders": reminders,
        "map_places": [s for s in leaderboard if s.get("lat") is not None and s.get("lon") is not None],
    }


def fleet_overview(conn: sqlite3.Connection) -> dict[str, Any]:
    assets = [dict(r) for r in conn.execute("SELECT * FROM assets WHERE active = 1 ORDER BY kind, name").fetchall()]
    current_year = str(date.today().year)
    ytd_fuel = float(
        conn.execute("SELECT COALESCE(SUM(total_cost),0) FROM fuel_logs WHERE substr(logged_at,1,4)=?", (current_year,)).fetchone()[0]
    )
    ytd_maint = float(
        conn.execute("SELECT COALESCE(SUM(total_cost),0) FROM maintenance_logs WHERE substr(logged_at,1,4)=?", (current_year,)).fetchone()[0]
    )
    ytd_exp = float(
        conn.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE substr(logged_at,1,4)=?", (current_year,)).fetchone()[0]
    )
    all_fuel = float(conn.execute("SELECT COALESCE(SUM(total_cost),0) FROM fuel_logs").fetchone()[0])
    all_maint = float(conn.execute("SELECT COALESCE(SUM(total_cost),0) FROM maintenance_logs").fetchone()[0])
    all_exp = float(conn.execute("SELECT COALESCE(SUM(amount),0) FROM expenses").fetchone()[0])
    inbox_pending = int(
        conn.execute("SELECT COUNT(*) FROM receipt_inbox WHERE status IN ('pending','parsed')").fetchone()[0]
    )

    cards = []
    attention = []
    for a in assets:
        d = asset_dashboard_data(conn, a["id"])
        cards.append({
            "asset": a,
            "latest_meter": d["latest_meter"],
            "avg_efficiency": d["eff"]["avg_efficiency"],
            "eff_unit": d["eff"]["unit"],
            "grand_total": d["grand_total"],
            "cost_per_unit": d["cost_per_unit"],
            "fills_count": len(d["fuel_rows"]),
            "maint_count": len(d["maint_rows"]),
            "next_reminder": d["reminders"][0] if d["reminders"] else None,
        })
        for rem in d["reminders"]:
            if rem["urgency"] in ("overdue", "soon"):
                attention.append({"asset_name": a["name"], "asset_id": a["id"], "kind": "reminder", "title": rem["title"], "urgency": rem["urgency"], "detail": rem.get("due_date") or f"{rem.get('due_meter')} {a['meter_unit']}"})

    # Policy expirations within 60 days
    cutoff = (date.today() + timedelta(days=60)).isoformat()
    expiring_policies = conn.execute(
        """SELECT p.*, a.name AS asset_name FROM insurance_policies p
           LEFT JOIN assets a ON a.id = p.asset_id
           WHERE p.active = 1 AND p.expiration_date IS NOT NULL AND p.expiration_date <= ?
           ORDER BY p.expiration_date ASC""",
        (cutoff,),
    ).fetchall()
    for p in expiring_policies:
        days = (date.fromisoformat(p["expiration_date"][:10]) - date.today()).days
        attention.append({
            "asset_name": p["asset_name"] or "Fleet",
            "asset_id": p["asset_id"],
            "kind": "policy",
            "title": f"{p['carrier']} policy renewal",
            "urgency": "overdue" if days < 0 else "soon",
            "detail": f"Expires {p['expiration_date'][:10]} ({days}d)",
        })

    return {
        "cards": cards,
        "ytd_total": round(ytd_fuel + ytd_maint + ytd_exp, 2),
        "ytd_fuel": round(ytd_fuel, 2),
        "ytd_maint": round(ytd_maint, 2),
        "ytd_exp": round(ytd_exp, 2),
        "all_total": round(all_fuel + all_maint + all_exp, 2),
        "all_fuel": round(all_fuel, 2),
        "all_maint": round(all_maint, 2),
        "all_exp": round(all_exp, 2),
        "inbox_pending": inbox_pending,
        "attention": attention[:10],
    }
