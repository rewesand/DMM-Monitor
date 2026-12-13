"""Default instrument names are independent of measurement functions."""

from collections.abc import Iterable


def suggested_label(model: str, existing_names: Iterable[str] = ()) -> str:
    """Choose the first unused model name, numbering duplicates from two."""
    # Reserve legacy numbered aliases without rewriting the user's saved names.
    taken = {name.strip().casefold().replace("\N{NUMERO SIGN}", "#") for name in existing_names}
    name = model.strip()
    number = 1
    while name.casefold() in taken:
        number += 1
        name = f"{model.strip()} #{number}"
    return name
