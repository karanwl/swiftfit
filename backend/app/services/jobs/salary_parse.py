

from __future__ import annotations

import re
from typing import NamedTuple

_ANNUAL_FACTORS = {"year": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}

_CURRENCY_SYMBOLS: tuple[tuple[str, str], ...] = (
    # Longest first: "C$" must beat "$", or every Canadian figure reads as USD.
    ("us$", "USD"), ("c$", "CAD"), ("ca$", "CAD"), ("a$", "AUD"), ("au$", "AUD"),
    ("nz$", "NZD"), ("s$", "SGD"), ("hk$", "HKD"), ("r$", "BRL"), ("mx$", "MXN"),
    ("$", "USD"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR"), ("¥", "JPY"),
    ("₱", "PHP"), ("₪", "ILS"), ("฿", "THB"), ("zł", "PLN"),
)
_CURRENCY_CODE_RE = re.compile(
    r"\b(USD|CAD|EUR|GBP|AUD|NZD|INR|SGD|HKD|JPY|CHF|SEK|NOK|DKK|PLN|BRL|MXN|ZAR|AED|PHP|ILS|THB"
    r"|COP|CLP|ARS|PEN|UYU|CRC|IDR|VND|KRW|TWD|MYR|RON|CZK|HUF|TRY|EGP|NGN"
    r"|KES|GHS|PKR|BDT|LKR|UAH|SAR|QAR|KWD|BHD|OMR|MAD|TND|RSD|BGN|ISK)\b"
)
_DOLLAR_COUNTRIES = {"CA": "CAD", "AU": "AUD", "NZ": "NZD", "SG": "SGD", "HK": "HKD", "MX": "MXN"}

_MAGNITUDE_BANDS: dict[str, tuple[float, float]] = {
    "USD": (150, 20_000), "CAD": (150, 20_000), "AUD": (150, 25_000),
    "NZD": (150, 25_000), "SGD": (150, 20_000), "EUR": (150, 18_000),
    "GBP": (130, 15_000), "CHF": (180, 25_000), "ILS": (350, 60_000),
    "INR": (3_000, 200_000), "JPY": (15_000, 2_000_000), "PHP": (1_200, 150_000),
    "THB": (1_200, 150_000), "ZAR": (1_200, 100_000), "MXN": (1_200, 100_000),
    "BRL": (350, 30_000), "SEK": (1_000, 150_000), "NOK": (1_000, 150_000),
    "DKK": (700, 100_000), "PLN": (350, 30_000), "HKD": (700, 100_000),
    "AED": (350, 40_000), "SAR": (350, 40_000), "QAR": (350, 40_000),
    "KWD": (30, 4_000), "BHD": (30, 4_000), "OMR": (30, 4_000),
    "MYR": (350, 25_000), "TWD": (2_000, 300_000), "RON": (350, 30_000),
    "CZK": (1_500, 200_000), "HUF": (12_000, 1_500_000), "ISK": (8_000, 2_000_000),
    "TRY": (2_000, 200_000), "UAH": (1_500, 150_000), "RSD": (3_000, 500_000),
    "BGN": (150, 15_000), "EGP": (1_500, 100_000), "MAD": (350, 40_000),
    "TND": (100, 12_000), "NGN": (30_000, 3_000_000), "GHS": (500, 40_000),
    "KES": (3_000, 400_000), "PKR": (15_000, 1_000_000), "BDT": (15_000, 1_000_000),
    "LKR": (15_000, 1_000_000),
    # Latin America and South-East Asia, where annual pay is routinely seven
    # or eight figures.
    "COP": (100_000, 10_000_000), "CLP": (15_000, 3_000_000),
    "ARS": (30_000, 3_000_000), "PEN": (150, 20_000), "UYU": (1_500, 200_000),
    "CRC": (15_000, 2_000_000), "IDR": (250_000, 30_000_000),
    "VND": (500_000, 60_000_000), "KRW": (30_000, 15_000_000),
}
_DEFAULT_BAND = (150, 20_000)

_PLAUSIBLE_ANNUAL_MIN_FACTOR = 0.25
_PLAUSIBLE_ANNUAL_MAX_FACTOR = 100
_MAX_RANGE_SPREAD = 20

_PERIOD_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hour", re.compile(r"(?:/\s*|per\s+|an?\s+)h(?:ou)?rs?\b|\bhourly\b|\bp/?h\b", re.I)),
    ("day", re.compile(r"(?:/\s*|per\s+|a\s+)days?\b|\bdaily\b|\bper diem\b|\bday rate\b", re.I)),
    ("week", re.compile(r"(?:/\s*|per\s+|a\s+)w(?:ee)?ks?\b|\bweekly\b", re.I)),
    ("month", re.compile(r"(?:/\s*|per\s+|a\s+)mo(?:nth)?s?\b|\bmonthly\b|\bp/?m\b", re.I)),
    ("year", re.compile(
        r"(?:/\s*|per\s+|a\s+)(?:y(?:ea)?rs?|annum)\b|\bannual(?:ly)?\b|\byearly\b|\bp\.?a\.?\b", re.I)),
)

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_AMOUNT_RE = re.compile(rf"(?P<num>{_NUMBER})\s*(?P<scale>[kKmM])?(?![\d.,])")


class ParsedSalary(NamedTuple):


    min_annual: int | None
    max_annual: int | None
    currency: str
    period: str

    @property
    def is_rankable(self) -> bool:
        return self.min_annual is not None or self.max_annual is not None


EMPTY = ParsedSalary(None, None, "", "")


def _detect_currency(text: str, country: str = "") -> str:
    if code := _CURRENCY_CODE_RE.search(text):
        return code.group(1).upper()
    lowered = text.lower()
    for symbol, currency in _CURRENCY_SYMBOLS:
        if symbol in lowered:
            if currency == "USD" and symbol == "$":
                return _DOLLAR_COUNTRIES.get((country or "").upper(), "USD")
            return currency
    return ""


def _detect_period(text: str) -> str:

    for period, pattern in _PERIOD_WORDS:
        if pattern.search(text):
            return period
    return ""


_SCALES = {"k": 1_000, "m": 1_000_000}


def _distribute_scale(raw: list[tuple[float, str | None]]) -> list[float]:

    factor = next((_SCALES[s.lower()] for _, s in reversed(raw) if s), 1)
    return [
        value * (_SCALES[scale.lower()] if scale else (factor if value < 1_000 else 1))
        for value, scale in raw
    ]


def _infer_period(amount: float, currency: str) -> str:

    low, high = _MAGNITUDE_BANDS.get(currency, _DEFAULT_BAND)
    if amount <= 0:
        return ""
    if amount < low:
        return "hour"
    if amount >= high:
        return "year"
    return ""


def parse_salary(text: str, *, country: str = "") -> ParsedSalary:

    text = (text or "").strip()
    if not text:
        return EMPTY

    raw: list[tuple[float, str | None]] = [
        (float(m.group("num").replace(",", "")), m.group("scale"))
        for m in _AMOUNT_RE.finditer(text)
    ]
    raw = [item for item in raw if item[0] > 0]
    if not raw:
        return EMPTY
    amounts = _distribute_scale(raw)

    currency = _detect_currency(text, country)
    period = _detect_period(text)

    low = min(amounts)
    high = max(amounts)
    if not period:
        period = _infer_period(high, currency)
    if not period:
        return ParsedSalary(None, None, currency, "")

    factor = _ANNUAL_FACTORS[period]
    min_annual = int(round(low * factor))
    max_annual = int(round(high * factor))
    if not _is_plausible(min_annual, max_annual, currency):
        return ParsedSalary(None, None, currency, period)
    return ParsedSalary(min_annual, max_annual, currency, period)


def _is_plausible(min_annual: int, max_annual: int, currency: str) -> bool:
    floor = _MAGNITUDE_BANDS.get(currency, _DEFAULT_BAND)[1]
    if not (floor * _PLAUSIBLE_ANNUAL_MIN_FACTOR <= max_annual <= floor * _PLAUSIBLE_ANNUAL_MAX_FACTOR):
        return False
    if min_annual > 0 and max_annual / min_annual > _MAX_RANGE_SPREAD:
        return False
    return True
