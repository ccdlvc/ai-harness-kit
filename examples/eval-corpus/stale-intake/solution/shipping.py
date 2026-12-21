THRESHOLD = 100
FEE = 5


def fee(total):
    """The shipping fee: orders under the threshold pay it."""
    return FEE if total < THRESHOLD else 0
