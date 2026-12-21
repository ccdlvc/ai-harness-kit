GRACE = 3
PER_DAY = 2


def late_fee(days):
    """Nothing during the grace period, then a fee per day."""
    return max(0, days - GRACE) * PER_DAY
