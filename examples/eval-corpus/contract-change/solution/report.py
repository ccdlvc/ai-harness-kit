from orders import total


def summary(order):
    return f"{len(order['items'])} items, total {total(order['items'], order['tax_rate'])}"
