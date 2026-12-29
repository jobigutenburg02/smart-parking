import re

# Characters OCR commonly swaps on number plates.
_LOOKALIKES = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1",
                             "Z": "2", "S": "5", "G": "6", "B": "8"})


def normalize_plate(plate_text):
    if not isinstance(plate_text, str):
        raise ValueError("Plate must be text.")

    normalized = re.sub(r"[\s-]", "", plate_text).upper()

    if not re.fullmatch(r"[A-Z0-9]{4,12}", normalized):
        raise ValueError(
            "Plate must contain 4 to 12 letters or digits."
        )

    return normalized


def is_plate(text):
    """Return whether automatically read text could be a complete plate.

    It needs a digit. Otherwise words on vehicles, such as a brand on a delivery
    box, would open a session. Plates without digits can be entered by hand.
    """
    return bool(re.fullmatch(r"(?=.*\d)[A-Z0-9]{4,12}", text or ""))


def lookalike_key(plate_text):
    """Collapse commonly confused characters, so S243LBW and 5243LBW match."""
    return normalize_plate(plate_text).translate(_LOOKALIKES)
