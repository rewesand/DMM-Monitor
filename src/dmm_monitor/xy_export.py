"""Export plotted X–Y values, raw readings and their source metadata."""

import csv
from pathlib import Path


def _csv_text(value):
    # Labels and external archive metadata may be opened in a spreadsheet.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _axis_fields(label, axis):
    return label, axis.unit, axis.base_unit, axis.channel, axis.session_id


def export_pairs(path, x_label, y_labels, results):
    """Write all non-empty series in selection order without overwriting existing files."""
    count = sum(len(result.pairs) for result in results)
    if not count:
        raise ValueError((results and results[0].message) or "No X–Y pairs to export.")
    with Path(path).open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            "clock x_time_s y_time_s y_minus_x_s tolerance_s x y x_raw y_raw x_rel_base y_rel_base "
            "x_label x_unit x_base_unit x_channel x_session_id y_label y_unit y_base_unit y_channel "
            "y_session_id x_function y_function x_mode y_mode".split()
        )
        for result, y_label in zip(results, y_labels, strict=True):
            x, y = result.x_axis, result.y_axis
            metadata = (
                *_axis_fields(x_label, x),
                *_axis_fields(y_label, y),
                x.function,
                y.function,
                x.mode,
                y.mode,
            )
            descriptors = tuple(map(_csv_text, metadata))
            for pair in result.pairs:
                writer.writerow(
                    (
                        result.clock,
                        pair.x_time_s,
                        pair.y_time_s,
                        pair.delta_s,
                        result.tolerance_s,
                        pair.x,
                        pair.y,
                        pair.x_raw,
                        pair.y_raw,
                        x.reference,
                        y.reference,
                        *descriptors,
                    )
                )
    return count
