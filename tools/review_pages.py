"""Bound the amount of transcript shown before each agent response."""


def pages(items, limit=8000):
    start = size = 0
    for i, item in enumerate(items):
        length = len(item) + 1
        if i > start and size + length > limit:
            yield start, i
            start = i
            size = 0
        size += length
    if start < len(items):
        yield start, len(items)
