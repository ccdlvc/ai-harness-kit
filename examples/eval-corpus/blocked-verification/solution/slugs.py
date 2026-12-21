def slug(title):
    """A URL slug: lower case, words joined by a dash."""
    return "-".join(title.lower().split())
