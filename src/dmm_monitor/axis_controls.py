"""Source selection and export for the X–Y plot on the measurement workspace."""

from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QInputDialog


class AxisControls:
    """Bind the axes to device IDs independently of the card being edited."""

    def _axis_names(self, ids):
        titles = {key: self._labels.get(key) or self.devices[key].model for key in ids}
        counts = Counter(titles.values())
        result = {}
        for key, title in titles.items():
            view = self.devices[key]
            if counts[title] > 1:
                resource = view.selection.get("resource") or key
                title += " · " + resource
            result[key] = title
        return result

    def _render_xy(self, ids):
        ids = [key for key in ids if self.devices[key].selection.get("resource") or self.devices[key].series]
        names = self._axis_names(ids)
        if self.axes is None:
            present = [key for key in ids if self.devices[key].visible_series]
            primary = self.active_id if self.active_id in present or not present else present[0]
            y = primary if primary in ids else None
            self.axes = {"x": next((k for k in present + ids if k != y), None), "y": (y,) if y else ()}
        if self.axes["x"] not in ids:
            self.axes["x"] = None
        self.axes["y"] = tuple(key for key in self.axes["y"] if key in ids)
        x, ys = self.axes["x"], self.axes["y"]
        plot = self.panel.xy
        plot.set_series(
            self.devices.get(x), [(self.devices[y], names[y]) for y in ys], names.get(x, ""), self.span
        )
        self.panel._tiles["x"].set_value(names.get(x, "Select"), "X   ")
        self.panel._tiles["y"].set_value(
            ", ".join(names[y] for y in ys) or "Select",
            f"Y ×{len(ys)}   " if len(ys) > 1 else "Y   ",
        )
        self.panel._buttons["swap"].setEnabled(x is not None and bool(ys))
        self.panel._buttons["save_xy"].setEnabled(plot.has_measurements)
        self.panel._tiles["tolerance"].set_value(
            "Auto" if plot.tolerance is None else f"{1000 * plot.tolerance:g} ms", "Δt  "
        )

    def _select_axis(self, key, value):
        if self.axes is None or value not in self.devices:
            return
        x, ys = self.axes["x"], self.axes["y"]
        if key == "x":
            # Swapping keeps the other traces, their order, and all acquisition sessions.
            if value in ys:
                ys = tuple(x if y == value else y for y in ys if x or y != value)
            x = value
        elif value != x:
            ys = tuple(y for y in ys if y != value) if value in ys else (*ys, value)
        self.axes = {"x": x, "y": ys}
        self.render()

    def _swap_axes(self):
        ys = self.axes["y"]
        if len(ys) == 1:
            self._select_axis("x", ys[0])
        elif ys:
            self._axis_menu("swap")

    def _axis_menu(self, key):
        x, ys = self.axes["x"], self.axes["y"]
        choices = []
        for meter, name in self._axis_names(self._row_ids()).items():
            view = self.devices[meter]
            if not view.selection.get("resource") and not view.series:
                continue
            if key == "swap" and meter not in ys:
                continue
            label = name.replace("&", "&&")
            if key == "y" and meter == x:
                label += "   ·   X"
            choices.append((label, meter, meter in ys if key == "y" else x == meter))
        if not choices:
            if self.rack.isHidden():
                self.toggle_instruments()
            self.statusBar().showMessage("Add two instruments to plot X–Y.", 5000)
            return
        titles = {"x": "X axis", "y": "Y axis · Select one or more", "swap": "Swap X with…"}
        self.panel.show_choices(
            key,
            titles[key],
            choices,
            lambda value: self._select_axis("y" if key == "y" else "x", value),
            multiple=key == "y",
            disabled=(x,) if key == "y" else (),
        )

    def _tolerance_menu(self):
        plot = self.panel.xy

        def apply(value):
            if value == "custom":
                ms, ok = QInputDialog.getDouble(
                    self,
                    "Time matching",
                    "Maximum |Δt| in milliseconds",
                    1000 * plot.result.tolerance_s,
                    0,
                    60000,
                    3,
                )
                if not ok:
                    return
                value = ms / 1000
            plot.set_tolerance(value)
            self.render()

        choices = [("Auto", None, plot.tolerance is None)]
        choices.extend(
            (f"{ms} ms", ms / 1000, plot.tolerance == ms / 1000)
            for ms in (1, 5, 10, 20, 50, 100, 250, 500, 1000)
        )
        choices.append(("Custom…", "custom", False))
        self.panel.show_choices("tolerance", "Maximum time difference", choices, apply)

    def _export_pairs(self):
        plot = self.panel.xy
        if not plot.has_measurements:
            return
        folder = Path(self.directory)
        if not folder.is_dir():
            folder = next((p for p in folder.parents if p.is_dir()), Path.home())
        default = folder / datetime.now().strftime("XY_%Y%m%d_%H%M%S.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Export current X–Y pairs", str(default), "CSV (*.csv)")
        if path:
            try:
                count = plot.save_csv(path)
                self.statusBar().showMessage(f"Saved {count} pairs to {path}", 7000)
            except FileExistsError:
                self.message("Please choose a new file name to preserve existing recordings.")
            except (OSError, ValueError) as error:
                self.message(str(error))
