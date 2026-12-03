"""Wait validators. The JSON parser rejects types the HTML form never receives."""

from waitwise.validation import parse_json_wait_minutes, parse_wait_minutes


def test_form_accepts_bounds_and_rejects_decimals_and_range():
    assert parse_wait_minutes("0").minutes == 0
    assert parse_wait_minutes("240").minutes == 240
    assert parse_wait_minutes(" 15 ").minutes == 15

    decimal = parse_wait_minutes("12.5")
    assert decimal.ok is False
    assert decimal.error == "Enter a whole number of minutes, without decimals."

    for raw in ("-1", "241"):
        parsed = parse_wait_minutes(raw)
        assert parsed.ok is False
        assert parsed.error == "Enter a wait from 0 through 240 minutes."


def test_oversized_form_input_returns_the_range_error():
    parsed = parse_wait_minutes("9" * 5000)
    assert parsed.ok is False
    assert parsed.minutes is None
    assert parsed.error == "Enter a wait from 0 through 240 minutes."


def test_json_distinguishes_integer_boolean_and_string():
    assert parse_json_wait_minutes(0).minutes == 0
    assert parse_json_wait_minutes(240).minutes == 240
    assert parse_json_wait_minutes(15).minutes == 15

    boolean = parse_json_wait_minutes(True)
    assert boolean.ok is False
    assert "not a boolean" in boolean.error

    text = parse_json_wait_minutes("15")
    assert text.ok is False
    assert "not a string" in text.error

    decimal = parse_json_wait_minutes(15.0)
    assert decimal.ok is False
    assert "not a decimal" in decimal.error

    assert parse_json_wait_minutes(241).ok is False
    assert parse_json_wait_minutes(None).error == "wait_minutes is required."
