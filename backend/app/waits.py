import math


def describe_wait(seconds: float) -> str:
    """A wait as people say it, rounded up: "5 seconds", "15 minutes", "2 hours"."""
    seconds = max(seconds, 0.0)
    if seconds < 60:
        count, unit = max(1, math.ceil(seconds)), "second"
    elif seconds < 3600:
        count, unit = math.ceil(seconds / 60), "minute"
    else:
        count, unit = math.ceil(seconds / 3600), "hour"
    return f"{count} {unit}{'' if count == 1 else 's'}"
