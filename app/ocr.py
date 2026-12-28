import base64
import json
import re
from pathlib import Path
from typing import Any

from app.config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    OCR_ENGINE,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    OPENAI_MODEL,
)

EXTRACTION_PROMPT = (
    "Extract receipt fields into strict JSON with keys: "
    "doc_type ('fuel'|'maintenance'|'expense'), vendor (string|null), "
    "date (YYYY-MM-DD|null), total_cost (number|null), quantity (number|null), "
    "unit_price (number|null), meter_reading (number|null), fuel_grade (string|null), "
    "notes (string|null), items (list of {description, cost}). "
    "Return JSON only, no markdown fences."
)


def parse_receipt_text(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "doc_type": "fuel",
        "vendor": None,
        "date": None,
        "total_cost": None,
        "quantity": None,
        "unit_price": None,
        "meter_reading": None,
        "notes": None,
        "items": [],
    }
    if not text:
        return out

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        out["vendor"] = lines[0][:80]

    low = text.lower()
    if any(k in low for k in ("oil change", "tire", "brake", "labor", "service", "annual", "inspection", "filter", "repair", "battery")):
        out["doc_type"] = "maintenance"
    elif any(k in low for k in ("insurance", "registration", "hangar", "slip", "mooring", "winteriz", "storage", "toll")):
        out["doc_type"] = "expense"

    # Date: YYYY-MM-DD or MM/DD/YYYY or MM/DD/YY
    m = re.search(r"\b(20\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b", text)
    if m:
        out["date"] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    else:
        m = re.search(r"\b(0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])[-/](20\d{2}|\d{2})\b", text)
        if m:
            yr = int(m.group(3))
            if yr < 100:
                yr += 2000
            out["date"] = f"{yr:04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"

    # Gallons / quantity
    m = re.search(r"(?:gal(?:lons?)?|qty|volume)[:\s#]*?(\d{1,4}\.\d{1,3})", text, re.I)
    if not m:
        m = re.search(r"(\d{1,4}\.\d{2,3})\s*(?:gal|g\b|l\b)", text, re.I)
    if m:
        out["quantity"] = float(m.group(1))

    # Price per gallon
    m = re.search(r"(?:price/g(?:al)?|\$/g(?:al)?|ppg|rate)[:\s\$]*?(\d{1,2}\.\d{2,3})", text, re.I)
    if not m:
        m = re.search(r"@\s*\$?(\d{1,2}\.\d{2,3})", text)
    if m:
        out["unit_price"] = float(m.group(1))

    # Total cost
    m = re.search(r"(?:total|amount\s*due|sale|balance)[:\s\$]*?\$?\s*(\d{1,5}\.\d{2})\b", text, re.I)
    if m:
        out["total_cost"] = float(m.group(1))
    else:
        amounts = [float(x) for x in re.findall(r"\$\s*(\d{1,5}\.\d{2})\b", text)]
        if amounts:
            out["total_cost"] = max(amounts)

    # Odometer / Hobbes / Hours
    m = re.search(r"(?:odo(?:meter)?|miles?|hobbs|tach|hours?)[:\s#]*?(\d{1,7}(?:\.\d)?)", text, re.I)
    if m:
        out["meter_reading"] = float(m.group(1))

    # Fill missing 2-of-3 math
    q, p, t = out["quantity"], out["unit_price"], out["total_cost"]
    if out["doc_type"] == "fuel":
        if q is None and t and p and p > 0:
            out["quantity"] = round(t / p, 3)
        elif p is None and t and q and q > 0:
            out["unit_price"] = round(t / q, 3)
        elif t is None and q and p:
            out["total_cost"] = round(q * p, 2)

    return out


def _extract_json(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
    return json.loads(cleaned)


def _run_gemini(image_path: Path, mime_type: str) -> dict[str, Any]:
    import httpx
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    payload = {
        "contents": [{
            "parts": [
                {"text": EXTRACTION_PROMPT},
                {"inline_data": {"mime_type": mime_type or "image/jpeg", "data": b64}},
            ]
        }],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    resp = httpx.post(url, params={"key": GEMINI_API_KEY}, json=payload, timeout=30.0)
    resp.raise_for_status()
    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json(text)


def _run_openai(image_path: Path, mime_type: str) -> dict[str, Any]:
    import httpx
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}
    payload = {
        "model": OPENAI_MODEL,
        "temperature": 0.1,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": EXTRACTION_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type or 'image/jpeg'};base64,{b64}"}},
            ],
        }],
    }
    resp = httpx.post(f"{OPENAI_BASE_URL}/chat/completions", headers=headers, json=payload, timeout=30.0)
    resp.raise_for_status()
    text = resp.json()["choices"][0]["message"]["content"]
    return _extract_json(text)


def _run_tesseract(image_path: Path) -> tuple[str, dict[str, Any]]:
    import pytesseract
    from PIL import Image, ImageOps

    img = Image.open(image_path)
    img = ImageOps.exif_transpose(img).convert("L")
    raw_text = pytesseract.image_to_string(img)
    return raw_text, parse_receipt_text(raw_text)


def analyze_receipt(image_path: Path, mime_type: str = "image/jpeg") -> tuple[str, str, dict[str, Any]]:
    engine = OCR_ENGINE
    if engine == "auto":
        if GEMINI_API_KEY:
            engine = "gemini"
        elif OPENAI_API_KEY:
            engine = "openai"
        else:
            engine = "tesseract"

    if engine == "gemini" and GEMINI_API_KEY:
        data = _run_gemini(image_path, mime_type)
        return "gemini", json.dumps(data), data
    if engine == "openai" and OPENAI_API_KEY:
        data = _run_openai(image_path, mime_type)
        return "openai", json.dumps(data), data

    try:
        raw_text, data = _run_tesseract(image_path)
        return "tesseract", raw_text, data
    except Exception as exc:
        return "none", "", {"doc_type": "fuel", "notes": f"Manual entry ({exc})"}
