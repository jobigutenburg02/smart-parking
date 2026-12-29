from datetime import timedelta
import math

from clock import parse_utc

CLOCK_TOLERANCE = timedelta(seconds=5)


def rupees(cents):
    """Format an amount in minor units, without decimals for whole rupees."""
    return f"Rs {cents / 100:,.0f}" if cents % 100 == 0 else f"Rs {cents / 100:,.2f}"


def calculate_fee(duration_minutes: int, free_minutes: int, interval_minutes: int, rate_cents: int) -> int:
    """Return the parking fee in cents."""
    if duration_minutes < 0:
        raise ValueError("Duration cannot be negative.")
    if free_minutes < 0:
        raise ValueError("Free minutes cannot be negative.")
    if interval_minutes <= 0:
        raise ValueError("Billing interval must be greater than zero.")
    if rate_cents < 0:
        raise ValueError("Rate cannot be negative.")

    if duration_minutes <= free_minutes:
        return 0

    billable_minutes = duration_minutes - free_minutes

    # Round up so any started interval is charged.
    intervals = (billable_minutes + interval_minutes - 1) // interval_minutes

    return intervals * rate_cents


def calculate_session_fee(entry_time_utc, exit_time_utc, free_minutes, interval_minutes, rate_cents):
    """Return the fee for a stay between two stored UTC times.

    Only stored times are used, so the result does not depend on how long the app
    has been running or on whether it was restarted.
    """
    entry_time = parse_utc(entry_time_utc)
    exit_time = parse_utc(exit_time_utc)

    if exit_time < entry_time:
        # A small clock correction between entry and exit. Treat it as no time at
        # all. Anything more means that one of the times is wrong.
        if entry_time - exit_time > CLOCK_TOLERANCE:
            raise ValueError("Exit time cannot be before entry time.")
        exit_time = entry_time

    elapsed_minutes = math.ceil(
        (exit_time - entry_time).total_seconds() / 60
    )

    return calculate_fee(elapsed_minutes, free_minutes, interval_minutes, rate_cents)
