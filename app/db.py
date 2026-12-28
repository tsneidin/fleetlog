import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import DB_PATH, ensure_dirs

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS fuel_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    asset_kinds TEXT NOT NULL DEFAULT 'auto,plane,boat',
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS service_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    asset_kinds TEXT NOT NULL DEFAULT 'auto,plane,boat',
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS expense_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    asset_kinds TEXT NOT NULL DEFAULT 'auto,plane,boat',
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS income_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'station' CHECK(kind IN ('station','fbo','marina','shop','other')),
    name TEXT NOT NULL,
    code TEXT,
    address TEXT,
    lat REAL,
    lon REAL,
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK(kind IN ('auto','plane','boat')),
    name TEXT NOT NULL,
    make TEXT,
    model TEXT,
    year INTEGER,
    identifier TEXT,
    vin_or_hin TEXT,
    meter_unit TEXT NOT NULL DEFAULT 'mi' CHECK(meter_unit IN ('mi','km','hobbs','tach','engine_hrs')),
    secondary_meter_unit TEXT CHECK(secondary_meter_unit IS NULL OR secondary_meter_unit IN ('mi','km','hobbs','tach','engine_hrs')),
    fuel_unit TEXT NOT NULL DEFAULT 'gal' CHECK(fuel_unit IN ('gal','L')),
    tank_capacity REAL,
    default_fuel_type_id INTEGER REFERENCES fuel_types(id) ON DELETE SET NULL,
    purchase_date TEXT,
    purchase_price REAL,
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT,
    external_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS fuel_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    logged_at TEXT NOT NULL,
    meter_reading REAL,
    secondary_meter_reading REAL,
    quantity REAL NOT NULL DEFAULT 0,
    unit_price REAL NOT NULL DEFAULT 0,
    total_cost REAL NOT NULL DEFAULT 0,
    discount REAL NOT NULL DEFAULT 0,
    full_tank INTEGER NOT NULL DEFAULT 1,
    missed_previous INTEGER NOT NULL DEFAULT 0,
    free_fill INTEGER NOT NULL DEFAULT 0,
    fuel_type_id INTEGER REFERENCES fuel_types(id) ON DELETE SET NULL,
    place_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    reason TEXT,
    notes TEXT,
    external_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_fuel_asset_date ON fuel_logs(asset_id, logged_at);

CREATE TABLE IF NOT EXISTS maintenance_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    logged_at TEXT NOT NULL,
    meter_reading REAL,
    secondary_meter_reading REAL,
    place_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    title TEXT,
    notes TEXT,
    total_cost REAL NOT NULL DEFAULT 0,
    invoice_ref TEXT,
    external_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_maint_asset_date ON maintenance_logs(asset_id, logged_at);

CREATE TABLE IF NOT EXISTS maintenance_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    maintenance_log_id INTEGER NOT NULL REFERENCES maintenance_logs(id) ON DELETE CASCADE,
    service_type_id INTEGER REFERENCES service_types(id) ON DELETE SET NULL,
    description TEXT,
    cost REAL NOT NULL DEFAULT 0,
    part_info TEXT,
    external_id TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    expense_type_id INTEGER REFERENCES expense_types(id) ON DELETE SET NULL,
    logged_at TEXT NOT NULL,
    meter_reading REAL,
    amount REAL NOT NULL DEFAULT 0,
    place_id INTEGER REFERENCES places(id) ON DELETE SET NULL,
    vendor TEXT,
    recurrence TEXT NOT NULL DEFAULT 'none' CHECK(recurrence IN ('none','monthly','quarterly','annual')),
    coverage_start TEXT,
    coverage_end TEXT,
    notes TEXT,
    external_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_expenses_asset_date ON expenses(asset_id, logged_at);

CREATE TABLE IF NOT EXISTS insurance_policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    carrier TEXT NOT NULL,
    policy_number TEXT,
    effective_date TEXT,
    expiration_date TEXT,
    premium REAL NOT NULL DEFAULT 0,
    deductible REAL,
    billing_cycle TEXT NOT NULL DEFAULT 'annual' CHECK(billing_cycle IN ('monthly','quarterly','semiannual','annual')),
    coverage_notes TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS income_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    income_type_id INTEGER REFERENCES income_types(id) ON DELETE SET NULL,
    logged_at TEXT NOT NULL,
    amount REAL NOT NULL DEFAULT 0,
    notes TEXT,
    external_id TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'maintenance' CHECK(category IN ('maintenance','inspection','insurance','registration','other')),
    due_date TEXT,
    due_meter REAL,
    repeat_months INTEGER,
    repeat_meter_interval REAL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','completed','dismissed')),
    last_completed_at TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK(entity_type IN ('fuel','maintenance','expense','policy','asset')),
    entity_id INTEGER NOT NULL,
    stored_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    mime_type TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_docs_entity ON documents(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS receipt_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stored_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    mime_type TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','parsed','filed','error')),
    ocr_engine TEXT,
    raw_text TEXT,
    extracted_json TEXT,
    error_message TEXT,
    linked_entity_type TEXT,
    linked_entity_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

SEED_FUEL_TYPES = [
    ("Gasoline", "auto,boat"),
    ("Gas Midgrade", "auto,boat"),
    ("Gas Premium", "auto,boat"),
    ("Ethanol", "auto"),
    ("Ethanol-Free 89", "boat,auto"),
    ("Ethanol-Free 91", "boat,auto"),
    ("Diesel", "auto,boat"),
    ("Marine Diesel", "boat"),
    ("100LL Avgas", "plane"),
    ("Jet-A", "plane"),
    ("Mogas", "plane"),
    ("LPG", "auto"),
    ("CNG", "auto"),
    ("Electric", "auto"),
]

SEED_SERVICE_TYPES = [
    ("Oil Change", "auto,plane,boat"),
    ("Oil Filter", "auto,plane,boat"),
    ("Air Filter", "auto,plane"),
    ("Cabin Air Filter", "auto"),
    ("Fuel Filter", "auto,plane,boat"),
    ("Battery", "auto,plane,boat"),
    ("Spark Plugs", "auto,plane,boat"),
    ("Belts", "auto,boat"),
    ("Cooling System", "auto,boat"),
    ("Transmission Fluid", "auto"),
    ("Transmission service", "auto"),
    ("Brake Pad", "auto"),
    ("Brake rotors", "auto"),
    ("Brake Fluid", "auto"),
    ("Brake Replacement", "auto"),
    ("New Tires", "auto,plane"),
    ("Rotate Tires", "auto"),
    ("Wheel Alignment", "auto"),
    ("Suspension System", "auto"),
    ("Steering System", "auto,boat"),
    ("Windshield Wipers", "auto"),
    ("Lights", "auto,plane,boat"),
    ("Inspection", "auto,plane,boat"),
    ("Labor Cost", "auto,plane,boat"),
    ("Annual Inspection", "plane"),
    ("100-Hour Inspection", "plane"),
    ("Pitot-Static / IFR Check", "plane"),
    ("Transponder Check", "plane"),
    ("ELT Battery", "plane"),
    ("Avionics", "plane"),
    ("Propeller Service", "plane"),
    ("Winterization", "boat"),
    ("De-Winterization", "boat"),
    ("Lower Unit Gear Oil", "boat"),
    ("Impeller / Water Pump", "boat"),
    ("Bottom Paint", "boat"),
    ("Anodes / Zincs", "boat"),
    ("Trailer Service", "boat"),
]

SEED_EXPENSE_TYPES = [
    ("Insurance", "auto,plane,boat"),
    ("Registration", "auto,plane,boat"),
    ("Tax", "auto,plane,boat"),
    ("Financing", "auto,plane,boat"),
    ("Parking", "auto"),
    ("Tolls", "auto"),
    ("Car Wash", "auto"),
    ("Fine", "auto,plane,boat"),
    ("Payment", "auto,plane,boat"),
    ("Reimbursement", "auto,plane,boat"),
    ("Hangar / Tie-Down", "plane"),
    ("Chart / Database Subscription", "plane"),
    ("Slip / Mooring", "boat"),
    ("Storage / Winterization", "boat,plane,auto"),
    ("Shrink Wrap", "boat"),
    ("Inspection Fees", "auto,plane,boat"),
    ("Safety Gear", "plane,boat,auto"),
    ("Towing / Trailer", "auto,boat"),
]

SEED_INCOME_TYPES = [
    "Refund",
    "Freight",
    "Ride",
    "Transport application",
    "Vehicle sale",
    "Charter / Rental",
    "Insurance Payout",
]


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


@contextmanager
def get_db(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    if db_path is None:
        ensure_dirs()
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.executemany(
            "INSERT OR IGNORE INTO fuel_types(name, asset_kinds) VALUES(?, ?)",
            SEED_FUEL_TYPES,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO service_types(name, asset_kinds) VALUES(?, ?)",
            SEED_SERVICE_TYPES,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO expense_types(name, asset_kinds) VALUES(?, ?)",
            SEED_EXPENSE_TYPES,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO income_types(name) VALUES(?)",
            [(n,) for n in SEED_INCOME_TYPES],
        )
