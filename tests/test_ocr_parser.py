from app.ocr import parse_receipt_text


def test_parse_fuel_receipt():
    raw = """KWIK TRIP #960
    08/14/2026
    14.520 GAL @ $3.199
    TOTAL $46.45
    ODO: 120450"""
    d = parse_receipt_text(raw)
    assert d["doc_type"] == "fuel"
    assert d["vendor"] == "KWIK TRIP #960"
    assert d["date"] == "2026-08-14"
    assert d["quantity"] == 14.52
    assert d["unit_price"] == 3.199
    assert d["total_cost"] == 46.45
    assert d["meter_reading"] == 120450.0


def test_parse_math_fallback():
    raw = "MOBIL\n2026-10-01\nPRICE/GAL $2.500\nTOTAL $50.00"
    d = parse_receipt_text(raw)
    assert d["quantity"] == 20.0
