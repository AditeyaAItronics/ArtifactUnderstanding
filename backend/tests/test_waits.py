import pytest

from app.waits import describe_wait


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "1 second"),
        (0.4, "1 second"),
        (4.2, "5 seconds"),
        (59, "59 seconds"),
        (60, "1 minute"),
        (864, "15 minutes"),
        (3600, "1 hour"),
        (3723.5, "2 hours"),
    ],
)
def test_describe_wait_rounds_up_to_a_friendly_unit(seconds: float, expected: str) -> None:
    assert describe_wait(seconds) == expected
