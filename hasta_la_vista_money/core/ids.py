"""Reading identifiers typed into a form field.

``str.isdigit`` accepts characters ``int`` refuses — a superscript two is a
digit but not a number — so a typed identifier is only converted when it is
ASCII digits, and the conversion itself is guarded as well. A broken value
has to end as a form error, never as a server error.
"""


def positive_int(value: str) -> int | None:
    """One positive identifier, or nothing when the text is not one."""
    if not (value.isascii() and value.isdigit()):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number > 0 else None
