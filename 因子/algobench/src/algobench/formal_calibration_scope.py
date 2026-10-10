"""Authorized Open5m structural calibration date inventories."""

SELECTED_DATES_SHA256 = "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39"
FULL_DATES_SHA256 = "1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1"


def validate_date_inventory(count, sha256):
    if {200: SELECTED_DATES_SHA256, 601: FULL_DATES_SHA256}.get(count) != sha256:
        raise ValueError("requires the complete authorized 200- or 601-date SHA-256")


def calibration_scope(count):
    return "full_period_601_dates" if count == 601 else "L1_market_regime_selected_200_dates"
