

from __future__ import annotations

import pytest

from app.services.jobs.salary_parse import parse_salary


def annual(text: str, country: str = "") -> tuple[int | None, int | None]:
    p = parse_salary(text, country=country)
    return p.min_annual, p.max_annual



@pytest.mark.parametrize(
    "text,expected",
    [
        ("$130,000", (130_000, 130_000)),
        ("$85,000-$100,000", (85_000, 100_000)),
        ("$23-$29", (47_840, 60_320)),          # bare, hourly by magnitude
        ("$38.75", (80_600, 80_600)),
        ("$19.70/hour", (40_976, 40_976)),
        ("$120,000 per year", (120_000, 120_000)),
        ("$75k - $85k", (75_000, 85_000)),
        ("75-85k", (75_000, 85_000)),
        ("$40/hr", (83_200, 83_200)),
        ("$6,500 per month", (78_000, 78_000)),
        ("£55,000 per annum", (55_000, 55_000)),
    ],
)
def test_canonical_annual_range(text: str, expected: tuple[int, int]) -> None:
    assert annual(text) == expected


def test_a_single_figure_is_stored_as_both_bounds() -> None:
    # So "pays at least X" and "pays at most Y" both see it.
    assert annual("$200,000") == (200_000, 200_000)


def test_an_hourly_rate_and_a_salary_become_comparable() -> None:
    lo, _ = annual("$65/hour")
    assert lo == 135_200
    assert lo > annual("$120,000")[0]



@pytest.mark.parametrize("text", ["$3,000", "$800", "$1,500 - $2,000"])
def test_the_ambiguous_middle_band_is_left_unranked(text: str) -> None:

    parsed = parse_salary(text)
    assert not parsed.is_rankable
    assert parsed.currency == "USD"


@pytest.mark.parametrize(
    "text",
    [
        "$1",                    # placeholder
        "$600/year",             # a stipend the upstream scan mislabelled as pay
        "$140/month",            # an allowance
        "$80,000-$120,000/hour", # the period belongs to a different figure
    ],
)
def test_implausible_figures_store_no_number(text: str) -> None:
    assert not parse_salary(text).is_rankable


def test_a_range_spanning_orders_of_magnitude_is_two_figures_not_one() -> None:
    # Real row: an hourly rate and its annual equivalent, with the low end of
    # one paired against the high end of the other.
    assert not parse_salary("$147-$117,600").is_rankable


def test_a_wide_but_genuine_sales_range_survives() -> None:
    # 12.5x. Commission-heavy OTE really is this wide, and it is a real offer.
    assert annual("$20,000-$250,000") == (20_000, 250_000)


def test_no_figure_at_all() -> None:
    assert not parse_salary("Competitive salary and equity").is_rankable
    assert not parse_salary("").is_rankable



def test_a_bare_dollar_takes_the_postings_own_country() -> None:
    assert parse_salary("$95,000", country="CA").currency == "CAD"
    assert parse_salary("$95,000", country="US").currency == "USD"
    assert parse_salary("$95,000").currency == "USD"


def test_an_explicit_code_beats_the_country() -> None:
    assert parse_salary("USD 180,000", country="CA").currency == "USD"


def test_prefixed_dollars_are_not_us_dollars() -> None:
    assert parse_salary("C$120,000").currency == "CAD"
    assert parse_salary("A$140,000").currency == "AUD"


def test_thresholds_are_currency_relative() -> None:
    # 300,000 INR/year is a real salary; 300,000 USD is too, but 40,000 INR
    # is not an annual figure and must not be read as one.
    assert parse_salary("₹1,200,000").period == "year"
    assert not parse_salary("₹40,000").is_rankable
