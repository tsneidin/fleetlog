import csv
import io
import json
import mimetypes
import secrets
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeSerializer

from app.analytics import asset_dashboard_data, fleet_overview, haversine_miles
from app.config import (
    ALLOWED_IMAGE_EXTS,
    ALLOWED_UPLOAD_EXTS,
    API_TOKEN,
    APP_PASSWORD,
    APP_VERSION,
    DB_PATH,
    INBOX_DIR,
    MAX_UPLOAD_BYTES,
    SECRET_KEY,
    UPLOADS_DIR,
    ensure_dirs,
)
from app.db import get_db, init_db
from app.importer import import_drivvo_text
from app.ocr import analyze_receipt

APP_DIR = Path(__file__).parent
app = FastAPI(title="FleetLog", version=APP_VERSION)
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
templates.env.globals["app_version"] = APP_VERSION
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

serializer = URLSafeSerializer(SECRET_KEY, salt="fleetlog-session")
SESSION_COOKIE = "fleetlog_session"


@app.on_event("startup")
def _startup() -> None:
    ensure_dirs()
    init_db()


def _is_authenticated(request: Request) -> bool:
    if not APP_PASSWORD:
        return True
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        try:
            data = serializer.loads(token)
            if data.get("auth") is True:
                return True
        except BadSignature:
            pass
    if API_TOKEN:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and secrets.compare_digest(auth[7:].strip(), API_TOKEN):
            return True
    return False


def _require_auth(request: Request) -> None:
    if not _is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required")


def _safe_save_upload(upload: UploadFile, target_dir: Path, images_only: bool = False) -> tuple[str, str, str, int]:
    original = Path(upload.filename or "upload.jpg").name
    ext = Path(original).suffix.lower()
    allowed = ALLOWED_IMAGE_EXTS if images_only else ALLOWED_UPLOAD_EXTS
    if ext not in allowed:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")
    stored_name = f"{uuid.uuid4().hex}{ext}"
    dest = (target_dir / stored_name).resolve()
    if dest.parent != target_dir.resolve():
        raise HTTPException(status_code=400, detail="Invalid path")
    total = 0
    with dest.open("wb") as out:
        while chunk := upload.file.read(65536):
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="File exceeds upload limit")
            out.write(chunk)
    mime = upload.content_type or mimetypes.guess_type(original)[0] or "application/octet-stream"
    return stored_name, original, mime, total


def _ref_data(conn) -> dict[str, Any]:
    return {
        "assets": [dict(r) for r in conn.execute("SELECT * FROM assets WHERE active = 1 ORDER BY kind, name").fetchall()],
        "fuel_types": [dict(r) for r in conn.execute("SELECT * FROM fuel_types ORDER BY name").fetchall()],
        "service_types": [dict(r) for r in conn.execute("SELECT * FROM service_types ORDER BY name").fetchall()],
        "expense_types": [dict(r) for r in conn.execute("SELECT * FROM expense_types ORDER BY name").fetchall()],
        "places": [dict(r) for r in conn.execute("SELECT * FROM places ORDER BY name").fetchall()],
    }


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- Health & Auth ----------

@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": APP_VERSION}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if not APP_PASSWORD or _is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
def login_submit(request: Request, password: str = Form(...)):
    if not APP_PASSWORD or secrets.compare_digest(password, APP_PASSWORD):
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(SESSION_COOKIE, serializer.dumps({"auth": True}), httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
        return resp
    return templates.TemplateResponse(request, "login.html", {"error": "Invalid password"}, status_code=401)


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


def _guard_page(request: Request):
    if not _is_authenticated(request):
        return RedirectResponse("/login", status_code=302)
    return None


# ---------- Pages ----------

@app.get("/", response_class=HTMLResponse)
def dashboard_page(request: Request):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        overview = fleet_overview(conn)
        refs = _ref_data(conn)
    return templates.TemplateResponse(request, "dashboard.html", {"overview": overview, "refs": refs, "auth_enabled": bool(APP_PASSWORD)})


@app.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_page(request: Request, asset_id: int):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone():
            raise HTTPException(404, "Asset not found")
        data = asset_dashboard_data(conn, asset_id)
        refs = _ref_data(conn)
    return templates.TemplateResponse(request, "asset.html", {"data": data, "refs": refs})


@app.get("/assets/{asset_id}/dossier", response_class=HTMLResponse)
def asset_dossier_page(request: Request, asset_id: int):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone():
            raise HTTPException(404, "Asset not found")
        data = asset_dashboard_data(conn, asset_id)
    return templates.TemplateResponse(request, "dossier.html", {"data": data})


@app.get("/log", response_class=HTMLResponse)
def quick_log_page(request: Request, asset_id: int | None = None, tab: str = "fuel", inbox_id: int | None = None):
    if (r := _guard_page(request)):
        return r
    inbox_item = None
    prefill: dict[str, Any] = {}
    with get_db() as conn:
        refs = _ref_data(conn)
        if inbox_id:
            row = conn.execute("SELECT * FROM receipt_inbox WHERE id = ?", (inbox_id,)).fetchone()
            if row:
                inbox_item = dict(row)
                if row["extracted_json"]:
                    prefill = json.loads(row["extracted_json"])
                    if prefill.get("doc_type") in ("fuel", "maintenance", "expense"):
                        tab = prefill["doc_type"]
    selected_asset_id = asset_id or (refs["assets"][0]["id"] if refs["assets"] else None)
    return templates.TemplateResponse(
        request,
        "log.html",
        {"refs": refs, "selected_asset_id": selected_asset_id, "tab": tab, "inbox_item": inbox_item, "prefill": prefill, "today": datetime.now().strftime("%Y-%m-%dT%H:%M")},
    )


@app.get("/inbox", response_class=HTMLResponse)
def inbox_page(request: Request):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        items = [dict(r) for r in conn.execute("SELECT * FROM receipt_inbox ORDER BY id DESC").fetchall()]
        for it in items:
            it["extracted"] = json.loads(it["extracted_json"]) if it.get("extracted_json") else {}
        refs = _ref_data(conn)
    return templates.TemplateResponse(request, "inbox.html", {"items": items, "refs": refs})


@app.get("/insurance", response_class=HTMLResponse)
def insurance_page(request: Request):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        policies = [
            dict(r)
            for r in conn.execute(
                """SELECT p.*, a.name AS asset_name, a.kind AS asset_kind
                   FROM insurance_policies p LEFT JOIN assets a ON a.id = p.asset_id
                   ORDER BY p.active DESC, p.expiration_date ASC"""
            ).fetchall()
        ]
        reminders = [
            dict(r)
            for r in conn.execute(
                """SELECT r.*, a.name AS asset_name, a.meter_unit
                   FROM reminders r JOIN assets a ON a.id = r.asset_id
                   WHERE r.status = 'active' ORDER BY r.due_date ASC, r.due_meter ASC"""
            ).fetchall()
        ]
        refs = _ref_data(conn)
    return templates.TemplateResponse(request, "insurance.html", {"policies": policies, "reminders": reminders, "refs": refs})


@app.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request, asset_id: int | None = None, reason: str = "", year: str = ""):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        refs = _ref_data(conn)
        clauses = ["1=1"]
        params: list[Any] = []
        if asset_id:
            clauses.append("f.asset_id = ?")
            params.append(asset_id)
        if reason:
            clauses.append("f.reason = ?")
            params.append(reason)
        if year:
            clauses.append("substr(f.logged_at,1,4) = ?")
            params.append(year)
        fuel = [
            dict(r)
            for r in conn.execute(
                f"""SELECT f.*, a.name AS asset_name, p.name AS place_name
                    FROM fuel_logs f JOIN assets a ON a.id = f.asset_id
                    LEFT JOIN places p ON p.id = f.place_id
                    WHERE {' AND '.join(clauses)} ORDER BY f.logged_at DESC""",
                params,
            ).fetchall()
        ]
        years = [r[0] for r in conn.execute("SELECT DISTINCT substr(logged_at,1,4) y FROM fuel_logs ORDER BY y DESC").fetchall()]
        reasons = [r[0] for r in conn.execute("SELECT DISTINCT reason FROM fuel_logs WHERE reason IS NOT NULL AND reason != '' ORDER BY reason").fetchall()]
    total_cost = round(sum(float(f["total_cost"] or 0) for f in fuel), 2)
    total_qty = round(sum(float(f["quantity"] or 0) for f in fuel), 2)
    return templates.TemplateResponse(
        request,
        "reports.html",
        {"refs": refs, "fuel": fuel, "years": years, "reasons": reasons, "filter_asset": asset_id, "filter_reason": reason, "filter_year": year, "total_cost": total_cost, "total_qty": total_qty},
    )


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    if (r := _guard_page(request)):
        return r
    with get_db() as conn:
        refs = _ref_data(conn)
    return templates.TemplateResponse(request, "settings.html", {"refs": refs})


# ---------- API: Assets ----------

@app.get("/api/assets", dependencies=[Depends(_require_auth)])
def list_assets():
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM assets ORDER BY active DESC, kind, name").fetchall()]


@app.post("/api/assets", dependencies=[Depends(_require_auth)])
def create_asset(
    kind: str = Form(...),
    name: str = Form(...),
    make: str = Form(""),
    model: str = Form(""),
    year: str = Form(""),
    identifier: str = Form(""),
    vin_or_hin: str = Form(""),
    meter_unit: str = Form("mi"),
    secondary_meter_unit: str = Form(""),
    tank_capacity: str = Form(""),
    notes: str = Form(""),
):
    if kind not in ("auto", "plane", "boat"):
        raise HTTPException(400, "Invalid kind")
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO assets(kind, name, make, model, year, identifier, vin_or_hin, meter_unit, secondary_meter_unit, tank_capacity, notes)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                kind, name.strip(), make.strip() or None, model.strip() or None,
                int(year) if year.strip().isdigit() else None,
                identifier.strip() or None, vin_or_hin.strip() or None,
                meter_unit, secondary_meter_unit or None,
                float(tank_capacity) if tank_capacity.strip() else None,
                notes.strip() or None,
            ),
        )
        aid = int(cur.lastrowid)
    return {"id": aid}


@app.delete("/api/assets/{asset_id}", dependencies=[Depends(_require_auth)])
def delete_asset(asset_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
    return {"ok": True}


# ---------- API: Fuel / Maintenance / Expenses ----------

def _attach_file_to_entity(conn, entity_type: str, entity_id: int, upload: UploadFile | None, inbox_id: int | None):
    if upload and upload.filename:
        stored, orig, mime, size = _safe_save_upload(upload, UPLOADS_DIR)
        conn.execute(
            "INSERT INTO documents(entity_type, entity_id, stored_name, original_name, mime_type, size_bytes) VALUES(?,?,?,?,?,?)",
            (entity_type, entity_id, stored, orig, mime, size),
        )
    if inbox_id:
        row = conn.execute("SELECT * FROM receipt_inbox WHERE id = ?", (inbox_id,)).fetchone()
        if row:
            src = INBOX_DIR / row["stored_name"]
            if src.exists():
                dest = UPLOADS_DIR / row["stored_name"]
                shutil.copy2(src, dest)
                conn.execute(
                    "INSERT INTO documents(entity_type, entity_id, stored_name, original_name, mime_type, size_bytes) VALUES(?,?,?,?,?,?)",
                    (entity_type, entity_id, row["stored_name"], row["original_name"], row["mime_type"], row["size_bytes"]),
                )
            conn.execute(
                "UPDATE receipt_inbox SET status='filed', linked_entity_type=?, linked_entity_id=? WHERE id=?",
                (entity_type, entity_id, inbox_id),
            )


@app.post("/api/fuel", dependencies=[Depends(_require_auth)])
def create_fuel(
    asset_id: int = Form(...),
    logged_at: str = Form(""),
    meter_reading: str = Form(""),
    secondary_meter_reading: str = Form(""),
    quantity: str = Form(""),
    unit_price: str = Form(""),
    total_cost: str = Form(""),
    full_tank: str = Form("0"),
    missed_previous: str = Form("0"),
    fuel_type_id: str = Form(""),
    place_id: str = Form(""),
    new_place_name: str = Form(""),
    reason: str = Form(""),
    notes: str = Form(""),
    inbox_id: str = Form(""),
    receipt: UploadFile | None = File(None),
):
    q = float(quantity) if quantity.strip() else 0.0
    p = float(unit_price) if unit_price.strip() else 0.0
    t = float(total_cost) if total_cost.strip() else 0.0
    if q <= 0 and t > 0 and p > 0:
        q = round(t / p, 3)
    elif p <= 0 and t > 0 and q > 0:
        p = round(t / q, 3)
    elif t <= 0 and q > 0 and p > 0:
        t = round(q * p, 2)

    with get_db() as conn:
        pid = int(place_id) if place_id.strip().isdigit() else None
        if not pid and new_place_name.strip():
            arow = conn.execute("SELECT kind FROM assets WHERE id = ?", (asset_id,)).fetchone()
            pkind = {"plane": "fbo", "boat": "marina"}.get(arow["kind"] if arow else "auto", "station")
            cur = conn.execute("INSERT INTO places(kind, name) VALUES(?, ?)", (pkind, new_place_name.strip()))
            pid = int(cur.lastrowid)
        cur = conn.execute(
            """INSERT INTO fuel_logs(
                asset_id, logged_at, meter_reading, secondary_meter_reading,
                quantity, unit_price, total_cost, full_tank, missed_previous,
                fuel_type_id, place_id, reason, notes
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                asset_id,
                (logged_at.strip().replace("T", " ") or _now_str()),
                float(meter_reading) if meter_reading.strip() else None,
                float(secondary_meter_reading) if secondary_meter_reading.strip() else None,
                q, p, t,
                1 if full_tank in ("1", "true", "on") else 0,
                1 if missed_previous in ("1", "true", "on") else 0,
                int(fuel_type_id) if fuel_type_id.strip().isdigit() else None,
                pid,
                reason.strip() or None,
                notes.strip() or None,
            ),
        )
        fid = int(cur.lastrowid)
        _attach_file_to_entity(conn, "fuel", fid, receipt, int(inbox_id) if inbox_id.strip().isdigit() else None)
    return {"id": fid, "asset_id": asset_id}


@app.delete("/api/fuel/{fuel_id}", dependencies=[Depends(_require_auth)])
def delete_fuel(fuel_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM fuel_logs WHERE id = ?", (fuel_id,))
    return {"ok": True}


@app.post("/api/maintenance", dependencies=[Depends(_require_auth)])
def create_maintenance(
    asset_id: int = Form(...),
    logged_at: str = Form(""),
    meter_reading: str = Form(""),
    place_id: str = Form(""),
    new_place_name: str = Form(""),
    title: str = Form(""),
    total_cost: str = Form(""),
    notes: str = Form(""),
    invoice_ref: str = Form(""),
    items_json: str = Form("[]"),
    inbox_id: str = Form(""),
    receipt: UploadFile | None = File(None),
):
    items = json.loads(items_json) if items_json.strip() else []
    item_total = sum(float(i.get("cost") or 0) for i in items if isinstance(i, dict))
    t = float(total_cost) if total_cost.strip() else item_total

    with get_db() as conn:
        pid = int(place_id) if place_id.strip().isdigit() else None
        if not pid and new_place_name.strip():
            cur = conn.execute("INSERT INTO places(kind, name) VALUES('shop', ?)", (new_place_name.strip(),))
            pid = int(cur.lastrowid)
        cur = conn.execute(
            """INSERT INTO maintenance_logs(asset_id, logged_at, meter_reading, place_id, title, notes, total_cost, invoice_ref)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                asset_id,
                (logged_at.strip().replace("T", " ") or _now_str()),
                float(meter_reading) if meter_reading.strip() else None,
                pid,
                title.strip() or "Maintenance",
                notes.strip() or None,
                round(t, 2),
                invoice_ref.strip() or None,
            ),
        )
        mid = int(cur.lastrowid)
        for it in items:
            if not isinstance(it, dict) or not (it.get("description") or it.get("service_type_id")):
                continue
            conn.execute(
                "INSERT INTO maintenance_items(maintenance_log_id, service_type_id, description, cost) VALUES(?,?,?,?)",
                (mid, it.get("service_type_id") or None, it.get("description") or "", round(float(it.get("cost") or 0), 2)),
            )
        _attach_file_to_entity(conn, "maintenance", mid, receipt, int(inbox_id) if inbox_id.strip().isdigit() else None)
    return {"id": mid, "asset_id": asset_id}


@app.delete("/api/maintenance/{maint_id}", dependencies=[Depends(_require_auth)])
def delete_maintenance(maint_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM maintenance_logs WHERE id = ?", (maint_id,))
    return {"ok": True}


@app.post("/api/expenses", dependencies=[Depends(_require_auth)])
def create_expense(
    asset_id: int = Form(...),
    expense_type_id: str = Form(""),
    logged_at: str = Form(""),
    amount: str = Form("0"),
    vendor: str = Form(""),
    recurrence: str = Form("none"),
    coverage_start: str = Form(""),
    coverage_end: str = Form(""),
    notes: str = Form(""),
    inbox_id: str = Form(""),
    receipt: UploadFile | None = File(None),
):
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO expenses(asset_id, expense_type_id, logged_at, amount, vendor, recurrence, coverage_start, coverage_end, notes)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                asset_id,
                int(expense_type_id) if expense_type_id.strip().isdigit() else None,
                (logged_at.strip().replace("T", " ") or _now_str()),
                float(amount or 0),
                vendor.strip() or None,
                recurrence if recurrence in ("none", "monthly", "quarterly", "annual") else "none",
                coverage_start.strip() or None,
                coverage_end.strip() or None,
                notes.strip() or None,
            ),
        )
        eid = int(cur.lastrowid)
        _attach_file_to_entity(conn, "expense", eid, receipt, int(inbox_id) if inbox_id.strip().isdigit() else None)
    return {"id": eid, "asset_id": asset_id}


@app.delete("/api/expenses/{expense_id}", dependencies=[Depends(_require_auth)])
def delete_expense(expense_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    return {"ok": True}


# ---------- API: Insurance Policies & Reminders ----------

@app.post("/api/policies", dependencies=[Depends(_require_auth)])
def create_policy(
    asset_id: str = Form(""),
    carrier: str = Form(...),
    policy_number: str = Form(""),
    effective_date: str = Form(""),
    expiration_date: str = Form(""),
    premium: str = Form("0"),
    deductible: str = Form(""),
    billing_cycle: str = Form("annual"),
    coverage_notes: str = Form(""),
):
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO insurance_policies(asset_id, carrier, policy_number, effective_date, expiration_date, premium, deductible, billing_cycle, coverage_notes)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                int(asset_id) if asset_id.strip().isdigit() else None,
                carrier.strip(),
                policy_number.strip() or None,
                effective_date.strip() or None,
                expiration_date.strip() or None,
                float(premium or 0),
                float(deductible) if deductible.strip() else None,
                billing_cycle if billing_cycle in ("monthly", "quarterly", "semiannual", "annual") else "annual",
                coverage_notes.strip() or None,
            ),
        )
        pid = int(cur.lastrowid)
    return {"id": pid}


@app.delete("/api/policies/{policy_id}", dependencies=[Depends(_require_auth)])
def delete_policy(policy_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM insurance_policies WHERE id = ?", (policy_id,))
    return {"ok": True}


@app.post("/api/reminders", dependencies=[Depends(_require_auth)])
def create_reminder(
    asset_id: int = Form(...),
    title: str = Form(...),
    category: str = Form("maintenance"),
    due_date: str = Form(""),
    due_meter: str = Form(""),
    repeat_months: str = Form(""),
    repeat_meter_interval: str = Form(""),
    notes: str = Form(""),
):
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO reminders(asset_id, title, category, due_date, due_meter, repeat_months, repeat_meter_interval, notes)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                asset_id, title.strip(),
                category if category in ("maintenance", "inspection", "insurance", "registration", "other") else "maintenance",
                due_date.strip() or None,
                float(due_meter) if due_meter.strip() else None,
                int(repeat_months) if repeat_months.strip().isdigit() else None,
                float(repeat_meter_interval) if repeat_meter_interval.strip() else None,
                notes.strip() or None,
            ),
        )
        rid = int(cur.lastrowid)
    return {"id": rid}


@app.post("/api/reminders/{reminder_id}/complete", dependencies=[Depends(_require_auth)])
def complete_reminder(reminder_id: int):
    with get_db() as conn:
        conn.execute("UPDATE reminders SET status='completed', last_completed_at=datetime('now') WHERE id=?", (reminder_id,))
    return {"ok": True}


# ---------- API: Places & Nearest Match ----------

def _lookup_nearby_osm(lat: float, lon: float, asset_kind: str) -> list[dict[str, Any]]:
    import httpx

    if asset_kind == "plane":
        query = f'[out:json][timeout:4];(node["aeroway"="aerodrome"](around:16000,{lat},{lon});way["aeroway"="aerodrome"](around:16000,{lat},{lon}););out center 5;'
    else:
        query = f'[out:json][timeout:4];(node["amenity"="fuel"](around:3000,{lat},{lon});way["amenity"="fuel"](around:3000,{lat},{lon}););out center 5;'
    try:
        resp = httpx.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            headers={"User-Agent": "FleetLog/1.0"},
            timeout=4.0,
        )
        resp.raise_for_status()
        elements = resp.json().get("elements", [])
    except Exception:
        return []

    found = []
    for el in elements:
        tags = el.get("tags") or {}
        elat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
        elon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
        if elat is None or elon is None:
            continue
        code = (tags.get("icao") or tags.get("faa") or tags.get("ref") or "").strip() if asset_kind == "plane" else ""
        base_name = (tags.get("name") or tags.get("brand") or "").strip()
        if not base_name and not code:
            continue
        name = f"{base_name} ({code})" if (base_name and code and code not in base_name) else (base_name or code)
        dist = haversine_miles(lat, lon, float(elat), float(elon))
        found.append({
            "id": None,
            "name": name,
            "code": code or None,
            "kind": "fbo" if asset_kind == "plane" else "station",
            "distance_mi": round(dist, 2),
            "source": "osm",
        })
    found.sort(key=lambda x: x["distance_mi"])
    return found


@app.get("/api/nearest-place", dependencies=[Depends(_require_auth)])
def nearest_place(
    lat: float = Query(...),
    lon: float = Query(...),
    kind: str = Query("auto"),
    limit: int = 25,
):
    allowed_kinds = ("fbo",) if kind == "plane" else ("marina", "station") if kind == "boat" else ("station",)
    placeholders = ",".join("?" for _ in allowed_kinds)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT * FROM places WHERE lat IS NOT NULL AND lon IS NOT NULL AND kind IN ({placeholders})",
            allowed_kinds,
        ).fetchall()
    scored = []
    for r in rows:
        dist = haversine_miles(lat, lon, float(r["lat"]), float(r["lon"]))
        scored.append({
            "id": r["id"],
            "name": r["name"],
            "code": r["code"],
            "kind": r["kind"],
            "distance_mi": round(dist, 2),
            "source": "saved",
        })
    scored.sort(key=lambda x: x["distance_mi"])

    close_thresh = 2.0 if kind == "plane" else 0.5
    if not scored or scored[0]["distance_mi"] > close_thresh:
        osm = _lookup_nearby_osm(lat, lon, kind)
        seen = {s["name"].lower() for s in scored}
        for o in osm:
            if o["name"].lower() not in seen:
                scored.append(o)
                seen.add(o["name"].lower())
        scored.sort(key=lambda x: x["distance_mi"])
    return scored[:limit]


# ---------- API: Receipt Inbox & OCR ----------

@app.post("/api/inbox", dependencies=[Depends(_require_auth)])
def upload_to_inbox(file: UploadFile = File(...)):
    ensure_dirs()
    stored, orig, mime, size = _safe_save_upload(file, INBOX_DIR, images_only=True)
    engine, raw_text, extracted = analyze_receipt(INBOX_DIR / stored, mime)
    status = "parsed" if extracted else "pending"
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO receipt_inbox(stored_name, original_name, mime_type, size_bytes, status, ocr_engine, raw_text, extracted_json)
               VALUES(?,?,?,?,?,?,?,?)""",
            (stored, orig, mime, size, status, engine, raw_text, json.dumps(extracted)),
        )
        iid = int(cur.lastrowid)
    return {"id": iid, "engine": engine, "extracted": extracted}


@app.get("/api/inbox/{inbox_id}/image", dependencies=[Depends(_require_auth)])
def inbox_image(inbox_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT stored_name, mime_type FROM receipt_inbox WHERE id = ?", (inbox_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    path = (INBOX_DIR / row["stored_name"]).resolve()
    if path.parent != INBOX_DIR.resolve() or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type=row["mime_type"] or "image/jpeg")


@app.delete("/api/inbox/{inbox_id}", dependencies=[Depends(_require_auth)])
def delete_inbox_item(inbox_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT stored_name FROM receipt_inbox WHERE id = ?", (inbox_id,)).fetchone()
        if row:
            (INBOX_DIR / row["stored_name"]).unlink(missing_ok=True)
        conn.execute("DELETE FROM receipt_inbox WHERE id = ?", (inbox_id,))
    return {"ok": True}


@app.get("/api/documents/{doc_id}", dependencies=[Depends(_require_auth)])
def get_document(doc_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT stored_name, original_name, mime_type FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    path = (UPLOADS_DIR / row["stored_name"]).resolve()
    if path.parent != UPLOADS_DIR.resolve() or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type=row["mime_type"] or "application/octet-stream", filename=row["original_name"])


# ---------- API: Import / Export / Backup ----------

@app.post("/api/import/drivvo", dependencies=[Depends(_require_auth)])
def api_import_drivvo(file: UploadFile = File(...), dry_run: str = Form("0")):
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "CSV too large")
    text = raw.decode("utf-8-sig", errors="replace")
    summary = import_drivvo_text(text, dry_run=dry_run in ("1", "true", "on"))
    return summary.to_dict()


@app.get("/api/export/csv", dependencies=[Depends(_require_auth)])
def export_csv(asset_id: int | None = None, reason: str = "", year: str = ""):
    clauses = ["1=1"]
    params: list[Any] = []
    if asset_id:
        clauses.append("f.asset_id = ?")
        params.append(asset_id)
    if reason:
        clauses.append("f.reason = ?")
        params.append(reason)
    if year:
        clauses.append("substr(f.logged_at,1,4) = ?")
        params.append(year)
    with get_db() as conn:
        rows = conn.execute(
            f"""SELECT a.name AS asset, f.logged_at, f.meter_reading, f.quantity, f.unit_price,
                       f.total_cost, f.full_tank, f.reason, p.name AS station, f.notes
                FROM fuel_logs f JOIN assets a ON a.id = f.asset_id
                LEFT JOIN places p ON p.id = f.place_id
                WHERE {' AND '.join(clauses)} ORDER BY f.logged_at""",
            params,
        ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["asset", "logged_at", "meter_reading", "quantity", "unit_price", "total_cost", "full_tank", "reason", "station", "notes"])
    for r in rows:
        w.writerow(list(r))
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="fleetlog-fuel.csv"'},
    )


@app.get("/api/backup", dependencies=[Depends(_require_auth)])
def download_backup():
    if not DB_PATH.exists():
        raise HTTPException(404, "Database not initialized")
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    shutil.copy2(DB_PATH, tmp.name)
    return FileResponse(tmp.name, media_type="application/octet-stream", filename="fleetlog-backup.db")
