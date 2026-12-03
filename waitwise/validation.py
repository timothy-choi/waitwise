"""Validate a wait-report form value before it touches the database."""

from dataclasses import dataclass


@dataclass(frozen=True)
class WaitMinutesParse:
    minutes: int | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def parse_wait_minutes(raw: object) -> WaitMinutesParse:
    """Accept a whole number of minutes from 0 through 240, inclusive."""
    if raw is None:
        return WaitMinutesParse(error="Enter a wait time in minutes.")

    text = str(raw).strip()
    if text == "":
        return WaitMinutesParse(error="Enter a wait time in minutes.")

    if text.startswith("-") and text[1:].isdecimal():
        return WaitMinutesParse(error="Enter a wait from 0 through 240 minutes.")

    if not text.isdecimal():
        return WaitMinutesParse(
            error="Enter a whole number of minutes, without decimals."
        )

    try:
        minutes = int(text)
    except ValueError:
        return WaitMinutesParse(error="Enter a wait from 0 through 240 minutes.")
    if minutes > 240:
        return WaitMinutesParse(error="Enter a wait from 0 through 240 minutes.")

    return WaitMinutesParse(minutes=minutes)
