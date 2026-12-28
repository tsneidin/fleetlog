import csv
import io
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db import get_db, init_db


def _f(val: str | None) -> float:
    if not val:
        return 0.0
    try:
        return float(val.strip())
    except ValueError:
        return 0.0


def _b(val: str | None) -> int:
    return 1 if (val or "").strip().lower() in ("true", "1", "yes") else 0


@dataclass
class ImportSummary:
    dry_run: bool = True
    vehicles: int = 0
    stations: int = 0
    shops: int = 0
    refuels: int = 0
    refuels_skipped: int = 0
    services: int = 0
    service_items: int = 0
    expenses: int = 0
    incomes: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "vehicles": self.vehicles,
            "stations": self.stations,
            "shops": self.shops,
            "refuels": self.refuels,
            "refuels_skipped": self.refuels_skipped,
            "services": self.services,
            "service_items": self.service_items,
            "expenses": self.expenses,
            "incomes": self.incomes,
            "warnings": self.warnings,
        }


def _upsert_named_type(
    conn: sqlite3.Connection, table: str, name: str, external_id: str | None = None
) -> int:
    name = name.strip()
    if external_id:
        row = conn.execute(
            f"SELECT id FROM {table} WHERE external_id = ?", (external_id,)
        ).fetchone()
        if row:
            return int(row["id"])
    row = conn.execute(
        f"SELECT id FROM {table} WHERE lower(name) = lower(?)", (name,)
    ).fetchone()
    if row:
        if external_id:
            conn.execute(
                f"UPDATE {table} SET external_id = COALESCE(external_id, ?) WHERE id = ?",
                (external_id, row["id"]),
            )
        return int(row["id"])
    cur = conn.execute(
        f"INSERT INTO {table}(name, external_id) VALUES(?, ?)", (name, external_id)
    )
    return int(cur.lastrowid)


def parse_drivvo_csv(text: str) -> dict[str, list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    buckets: dict[str, list[dict[str, str]]] = {
        "stations": [],
        "places": [],
        "vehicles": [],
        "fuel_types": [],
        "service_types": [],
        "expense_types": [],
        "income_types": [],
        "reasons": [],
        "refuels": [],
        "services": [],
        "service_links": [],
        "expenses": [],
        "incomes": [],
    }
    for r in reader:
        if r.get("email") and r.get("sobrenome"):
            continue
        if r.get("id_conquista") or r.get("id_badge"):
            continue
        if r.get("id_abastecimento"):
            buckets["refuels"].append(r)
        elif r.get("id_servico") and r.get("id_servico_tipo_servico"):
            buckets["service_links"].append(r)
        elif r.get("id_servico"):
            buckets["services"].append(r)
        elif r.get("id_posto_combustivel"):
            buckets["stations"].append(r)
        elif r.get("id_local") and not r.get("data"):
            buckets["places"].append(r)
        elif r.get("id_veiculo") and not r.get("data"):
            buckets["vehicles"].append(r)
        elif r.get("id_combustivel") and not r.get("data"):
            buckets["fuel_types"].append(r)
        elif r.get("id_tipo_servico") and not r.get("data"):
            buckets["service_types"].append(r)
        elif r.get("id_tipo_despesa") and not r.get("data"):
            buckets["expense_types"].append(r)
        elif r.get("id_tipo_receita") and not r.get("data"):
            buckets["income_types"].append(r)
        elif r.get("id_tipo_motivo") and not r.get("data"):
            buckets["reasons"].append(r)
        elif r.get("id_tipo_despesa") and r.get("data"):
            buckets["expenses"].append(r)
        elif r.get("id_tipo_receita") and r.get("data"):
            buckets["incomes"].append(r)
    return buckets


def import_drivvo_text(
    text: str, dry_run: bool = False, db_path: Path | None = None
) -> ImportSummary:
    buckets = parse_drivvo_csv(text)
    summary = ImportSummary(dry_run=dry_run)

    summary.vehicles = len(buckets["vehicles"])
    summary.stations = len(buckets["stations"])
    summary.shops = len(buckets["places"])
    summary.refuels = len(buckets["refuels"])
    summary.services = len(buckets["services"])
    summary.service_items = len(buckets["service_links"])
    summary.expenses = len(buckets["expenses"])
    summary.incomes = len(buckets["incomes"])

    if not buckets["vehicles"] and not buckets["refuels"] and not buckets["services"]:
        summary.warnings.append("No Drivvo vehicle, refuel, or service rows detected.")

    if dry_run:
        return summary

    init_db(db_path)
    with get_db(db_path) as conn:
        fuel_type_map: dict[str, int] = {}
        for r in buckets["fuel_types"]:
            ext = f"drivvo:fuel:{r['id_combustivel']}"
            fuel_type_map[r["id_combustivel"]] = _upsert_named_type(
                conn, "fuel_types", r.get("nome") or f"Fuel {r['id_combustivel']}", ext
            )

        service_type_map: dict[str, int] = {}
        for r in buckets["service_types"]:
            ext = f"drivvo:stype:{r['id_tipo_servico']}"
            service_type_map[r["id_tipo_servico"]] = _upsert_named_type(
                conn, "service_types", r.get("nome") or f"Service {r['id_tipo_servico']}", ext
            )

        expense_type_map: dict[str, int] = {}
        for r in buckets["expense_types"]:
            ext = f"drivvo:etype:{r['id_tipo_despesa']}"
            expense_type_map[r["id_tipo_despesa"]] = _upsert_named_type(
                conn, "expense_types", r.get("nome") or f"Expense {r['id_tipo_despesa']}", ext
            )

        income_type_map: dict[str, int] = {}
        for r in buckets["income_types"]:
            ext = f"drivvo:itype:{r['id_tipo_receita']}"
            income_type_map[r["id_tipo_receita"]] = _upsert_named_type(
                conn, "income_types", r.get("nome") or f"Income {r['id_tipo_receita']}", ext
            )

        reason_map: dict[str, str] = {
            r["id_tipo_motivo"]: (r.get("nome") or "").strip()
            for r in buckets["reasons"]
        }

        station_map: dict[str, int] = {}
        for r in buckets["stations"]:
            ext = f"drivvo:station:{r['id_posto_combustivel']}"
            existing = conn.execute(
                "SELECT id FROM places WHERE external_id = ?", (ext,)
            ).fetchone()
            if existing:
                station_map[r["id_posto_combustivel"]] = int(existing["id"])
                continue
            lat = _f(r.get("latitude")) if r.get("latitude") else None
            lon = _f(r.get("longitude")) if r.get("longitude") else None
            cur = conn.execute(
                "INSERT INTO places(kind, name, address, lat, lon, external_id) VALUES('station', ?, ?, ?, ?, ?)",
                ((r.get("nome") or "Station").strip(), (r.get("endereco") or "").strip() or None, lat, lon, ext),
            )
            station_map[r["id_posto_combustivel"]] = int(cur.lastrowid)

        place_map: dict[str, int] = {}
        for r in buckets["places"]:
            ext = f"drivvo:place:{r['id_local']}"
            existing = conn.execute(
                "SELECT id FROM places WHERE external_id = ?", (ext,)
            ).fetchone()
            if existing:
                place_map[r["id_local"]] = int(existing["id"])
                continue
            lat = _f(r.get("latitude")) if r.get("latitude") else None
            lon = _f(r.get("longitude")) if r.get("longitude") else None
            cur = conn.execute(
                "INSERT INTO places(kind, name, address, lat, lon, external_id) VALUES('shop', ?, ?, ?, ?, ?)",
                ((r.get("nome") or "Service Shop").strip(), (r.get("endereco") or "").strip() or None, lat, lon, ext),
            )
            place_map[r["id_local"]] = int(cur.lastrowid)

        vehicle_map: dict[str, int] = {}
        for r in buckets["vehicles"]:
            ext = f"drivvo:vehicle:{r['id_veiculo']}"
            existing = conn.execute(
                "SELECT id FROM assets WHERE external_id = ?", (ext,)
            ).fetchone()
            if existing:
                vehicle_map[r["id_veiculo"]] = int(existing["id"])
                continue
            year = int(r["ano"]) if (r.get("ano") or "").isdigit() else None
            model = (r.get("modelo") or "").strip() or None
            name = (r.get("nome") or model or f"Vehicle {r['id_veiculo']}").strip()
            meter_unit = "mi" if (r.get("unidade_distancia") or "").strip() == "2" else "km"
            tank = _f(r.get("volume_tanque")) or None
            cur = conn.execute(
                """INSERT INTO assets(
                    kind, name, make, model, year, identifier, meter_unit,
                    fuel_unit, tank_capacity, active, external_id
                ) VALUES('auto', ?, ?, ?, ?, ?, ?, 'gal', ?, ?, ?)""",
                (
                    name,
                    (r.get("marca") or "").strip() or None,
                    model,
                    year,
                    (r.get("placa") or "").strip() or None,
                    meter_unit,
                    tank,
                    1 if (r.get("ativo") or "true").lower() == "true" else 0,
                    ext,
                ),
            )
            vehicle_map[r["id_veiculo"]] = int(cur.lastrowid)

        # Fallback default asset if refuels reference an id not in vehicles
        for r in buckets["refuels"]:
            ext = f"drivvo:refuel:{r['id_abastecimento']}"
            if conn.execute("SELECT 1 FROM fuel_logs WHERE external_id = ?", (ext,)).fetchone():
                summary.refuels_skipped += 1
                continue
            asset_id = vehicle_map.get(r.get("id_veiculo", ""))
            if not asset_id:
                summary.warnings.append(f"Refuel {r['id_abastecimento']} skipped: missing vehicle.")
                summary.refuels_skipped += 1
                continue
            total_cost = _f(r.get("valor_total"))
            unit_price = _f(r.get("preco"))
            volume = _f(r.get("volume"))
            if volume <= 0 and total_cost > 0 and unit_price > 0:
                volume = round(total_cost / unit_price, 3)
            elif total_cost <= 0 and volume > 0 and unit_price > 0:
                total_cost = round(volume * unit_price, 2)
            meter = _f(r.get("odometro")) if r.get("odometro") else None
            conn.execute(
                """INSERT INTO fuel_logs(
                    asset_id, logged_at, meter_reading, quantity, unit_price, total_cost,
                    discount, full_tank, missed_previous, free_fill, fuel_type_id,
                    place_id, reason, notes, external_id
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    asset_id,
                    (r.get("data") or "").strip(),
                    meter,
                    volume,
                    unit_price,
                    total_cost,
                    _f(r.get("desconto")),
                    _b(r.get("tanque_cheio")),
                    _b(r.get("esqueceu_anterior")),
                    _b(r.get("sem_custo")),
                    fuel_type_map.get(r.get("id_combustivel", "")),
                    station_map.get(r.get("id_posto_combustivel", "")),
                    reason_map.get(r.get("id_tipo_motivo", "")) or None,
                    (r.get("observacao") or "").strip() or None,
                    ext,
                ),
            )

        links_by_service: dict[str, list[dict[str, str]]] = {}
        for l in buckets["service_links"]:
            links_by_service.setdefault(l["id_servico"], []).append(l)

        for r in buckets["services"]:
            sid = r["id_servico"]
            ext = f"drivvo:service:{sid}"
            if conn.execute("SELECT 1 FROM maintenance_logs WHERE external_id = ?", (ext,)).fetchone():
                continue
            asset_id = vehicle_map.get(r.get("id_veiculo", ""))
            if not asset_id:
                continue
            linked = links_by_service.get(sid, [])
            item_total = sum(_f(l.get("valor")) for l in linked)
            total_cost = _f(r.get("valor_total")) or item_total
            meter = _f(r.get("odometro")) if r.get("odometro") else None
            title = (r.get("titulo") or "").strip()
            if not title and linked:
                # Build concise title from linked service type names
                names = []
                for l in linked:
                    st_id = service_type_map.get(l.get("id_tipo_servico", ""))
                    if st_id:
                        row = conn.execute("SELECT name FROM service_types WHERE id = ?", (st_id,)).fetchone()
                        if row and row["name"] not in names:
                            names.append(row["name"])
                title = ", ".join(names) if names else "Service"
            cur = conn.execute(
                """INSERT INTO maintenance_logs(
                    asset_id, logged_at, meter_reading, place_id, title, notes, total_cost, external_id
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    asset_id,
                    (r.get("data") or "").strip(),
                    meter,
                    place_map.get(r.get("id_local", "")),
                    title or "Service",
                    (r.get("observacao") or "").strip() or None,
                    round(total_cost, 2),
                    ext,
                ),
            )
            maint_id = int(cur.lastrowid)
            for l in linked:
                st_id = service_type_map.get(l.get("id_tipo_servico", ""))
                st_name = None
                if st_id:
                    row = conn.execute("SELECT name FROM service_types WHERE id = ?", (st_id,)).fetchone()
                    st_name = row["name"] if row else None
                conn.execute(
                    """INSERT INTO maintenance_items(
                        maintenance_log_id, service_type_id, description, cost, external_id
                    ) VALUES(?, ?, ?, ?, ?)""",
                    (
                        maint_id,
                        st_id,
                        st_name,
                        round(_f(l.get("valor")), 2),
                        f"drivvo:slink:{l['id_servico_tipo_servico']}",
                    ),
                )

        for r in buckets["expenses"]:
            ext = f"drivvo:expense:{r.get('id_tipo_despesa')}:{r.get('data')}:{r.get('valor_total')}"
            if conn.execute("SELECT 1 FROM expenses WHERE external_id = ?", (ext,)).fetchone():
                continue
            asset_id = vehicle_map.get(r.get("id_veiculo", ""))
            if not asset_id:
                continue
            conn.execute(
                """INSERT INTO expenses(asset_id, expense_type_id, logged_at, meter_reading, amount, notes, external_id)
                VALUES(?, ?, ?, ?, ?, ?, ?)""",
                (
                    asset_id,
                    expense_type_map.get(r.get("id_tipo_despesa", "")),
                    (r.get("data") or "").strip(),
                    _f(r.get("odometro")) if r.get("odometro") else None,
                    _f(r.get("valor_total")) or _f(r.get("valor")),
                    (r.get("observacao") or "").strip() or None,
                    ext,
                ),
            )

    return summary


def import_drivvo_file(
    csv_path: Path, dry_run: bool = False, db_path: Path | None = None
) -> ImportSummary:
    text = csv_path.read_text(encoding="utf-8-sig")
    return import_drivvo_text(text, dry_run=dry_run, db_path=db_path)


if __name__ == "__main__":
    import argparse, json

    parser = argparse.ArgumentParser(description="Import Drivvo CSV into FleetLog SQLite DB")
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--db", type=Path, default=None)
    args = parser.parse_args()
    print(json.dumps(import_drivvo_file(args.csv_path, dry_run=args.dry_run, db_path=args.db).to_dict(), indent=2))
