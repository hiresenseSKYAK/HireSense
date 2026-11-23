"""Turn a posted pay rate into the single salary figure HireSense stores.

Most jobs store a yearly figure. A summer internship (or any internship whose
posting states how long it lasts) stores what it pays for that period instead:
a 12-week, 40-hour internship at $25/hour stores $12,000, not $52,000.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

WEEKS_PER_YEAR = 52
FULL_TIME_HOURS_PER_WEEK = 40
PART_TIME_HOURS_PER_WEEK = 20
# Typical U.S. summer internship (late May/June to August) when the posting gives no length.
SUMMER_INTERNSHIP_WEEKS = 12
MAX_STORED_PAY = 500_000
# A yearly figure below this is a misread rate, not a salary.
MIN_ANNUAL_PAY = 10_000
# The smallest believable total for a shorter internship period.
MIN_PERIOD_PAY = 500
# Amounts this large are yearly (or monthly) figures, never hourly/daily/weekly pay.
MIN_YEARLY_LOOKING_AMOUNT = 15_000

# Pay-period multipliers per year, as used by the crawler parsers.
HOURLY, DAILY, WEEKLY, MONTHLY, YEARLY = 2080, 260, 52, 12, 1


@dataclass(frozen=True)
class PayPeriod:
    weeks: float = WEEKS_PER_YEAR
    hours_per_week: float = FULL_TIME_HOURS_PER_WEEK
    reason: str = "full year"

    @property
    def is_full_year(self) -> bool:
        return self.weeks >= WEEKS_PER_YEAR


FULL_YEAR = PayPeriod()

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20,
}
_NUM = r"(\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"
_RANGE_SEP = r"\s*(?:-|–|—|to)\s*"
_SUMMER_TITLE = re.compile(r"\bsummer\b", re.IGNORECASE)
_SUMMER_DESCRIPTION = re.compile(
    r"\bsummer\s+(?:20\d\d\s+)?(?:intern(?:s|ship|ships)?|co[ -]?op|program|analyst|associate|session|term)\b"
    r"|\b(?:this|the|next)\s+summer\b|\bsummer\s+20\d\d\b",
    re.IGNORECASE,
)
# "N weeks" that is about time off, notice, or required experience is not a length.
_NOT_DURATION_AFTER = (
    r"(?!\s*(?:of\s+)?(?:pto|paid\s+(?:time|leave|vacation)|vacation|notice|holiday|leave|"
    r"parental|sick|experience|exp\b|prior|related|relevant|professional|work\s+experience))"
)
_DURATION_WEEKS = re.compile(
    rf"\b{_NUM}(?:{_RANGE_SEP}{_NUM})?[\s-]*(?:\(\d{{1,2}}\)\s*)?weeks?\b{_NOT_DURATION_AFTER}",
    re.IGNORECASE,
)
_DURATION_MONTHS = re.compile(
    rf"\b{_NUM}(?:{_RANGE_SEP}{_NUM})?[\s-]*(?:\(\d{{1,2}}\)\s*)?months?\b{_NOT_DURATION_AFTER}",
    re.IGNORECASE,
)
# Phrases that make a "N weeks/months" mention about the internship's length.
_DURATION_CONTEXT = re.compile(
    r"intern|co[ -]?op|program|summer|duration|long|assignment|term|session|period|runs?|lasts?",
    re.IGNORECASE,
)
_NOT_DURATION_BEFORE = re.compile(r"(?:every|per|each|within|after|first|last|past|before|up to)\s*$", re.IGNORECASE)
_HOURS_PER_WEEK = re.compile(
    r"\b(\d{1,2})(?:" + _RANGE_SEP + r"(\d{1,2}))?\s*\+?\s*(?:hours|hrs)\s*"
    r"(?:(?:per|a|each|every)\s+week|/\s*(?:week|wk)|weekly)\b",
    re.IGNORECASE,
)


def _number(token: str | None) -> float | None:
    if not token:
        return None
    token = token.lower()
    if token.isdigit():
        return float(token)
    return float(_NUMBER_WORDS[token]) if token in _NUMBER_WORDS else None


def _midpoint(low: str | None, high: str | None) -> float | None:
    values = [value for value in (_number(low), _number(high)) if value is not None]
    if not values:
        return None
    return (min(values) + max(values)) / 2


def _duration_weeks(text: str) -> float | None:
    for pattern, scale, low, high in (
        (_DURATION_WEEKS, 1.0, 4, 26),
        (_DURATION_MONTHS, WEEKS_PER_YEAR / 12, 1, 6),
    ):
        for match in pattern.finditer(text):
            if _NOT_DURATION_BEFORE.search(text[max(0, match.start() - 12):match.start()]):
                continue
            window = text[max(0, match.start() - 80):match.end() + 80]
            if not _DURATION_CONTEXT.search(window):
                continue
            value = _midpoint(match.group(1), match.group(2))
            if value is not None and low <= value <= high:
                return value * scale
    return None


def _hours_per_week(text: str) -> float | None:
    for match in _HOURS_PER_WEEK.finditer(text):
        value = _midpoint(match.group(1), match.group(2))
        if value is not None and 5 <= value <= 60:
            return value
    return None


def is_summer_internship(title: object, description: object = "") -> bool:
    return bool(
        _SUMMER_TITLE.search(str(title or ""))
        or _SUMMER_DESCRIPTION.search(str(description or ""))
    )


def internship_pay_period(
    title: object,
    description: object = "",
    employment_types: tuple[str, ...] | list[str] = (),
) -> PayPeriod:
    """How long an internship pays for, from the posting's own wording.

    A stated length ("10-week program") always wins. A summer internship with no
    stated length uses SUMMER_INTERNSHIP_WEEKS. Otherwise the internship is
    treated as year-round, like any job. Hours per week come from the posting,
    else 20 for part-time-only postings, else 40.
    """
    title_text = " ".join(str(title or "").split())
    text = " ".join(str(description or "").split())
    kinds = {str(kind).upper() for kind in employment_types or ()}

    hours = _hours_per_week(text)
    if hours is None:
        part_time_only = "PART_TIME" in kinds and "FULL_TIME" not in kinds
        hours = PART_TIME_HOURS_PER_WEEK if part_time_only else FULL_TIME_HOURS_PER_WEEK

    weeks = _duration_weeks(title_text) or _duration_weeks(text)
    if weeks is not None:
        return PayPeriod(weeks, hours, f"stated length {weeks:g} weeks")
    if is_summer_internship(title_text, text):
        return PayPeriod(SUMMER_INTERNSHIP_WEEKS, hours, "summer internship")
    return PayPeriod(WEEKS_PER_YEAR, hours, "year-round")


def pay_for_period(amount: float | None, multiplier: int, period: PayPeriod = FULL_YEAR) -> int | None:
    """Convert a posted rate to the stored figure for ``period``.

    ``multiplier`` is the rate's periods per year (HOURLY, DAILY, WEEKLY,
    MONTHLY or YEARLY). Returns None for an implausible result, so callers can
    try another source of pay.
    """
    if amount is None or amount <= 0:
        return None
    if multiplier not in (YEARLY, MONTHLY) and amount >= MIN_YEARLY_LOOKING_AMOUNT:
        multiplier = YEARLY

    weeks = min(period.weeks, WEEKS_PER_YEAR)
    if multiplier == HOURLY:
        total = amount * period.hours_per_week * weeks
    elif multiplier == DAILY:
        total = amount * (period.hours_per_week / 8) * weeks
    elif multiplier == WEEKLY:
        total = amount * weeks
    elif multiplier == MONTHLY:
        total = amount * 12 * weeks / WEEKS_PER_YEAR
    else:
        total = amount * weeks / WEEKS_PER_YEAR

    floor = MIN_ANNUAL_PAY if weeks >= WEEKS_PER_YEAR else MIN_PERIOD_PAY
    if total < floor or total > MAX_STORED_PAY:
        return None
    return int(round(total))
