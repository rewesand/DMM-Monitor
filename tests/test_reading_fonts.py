"""Verify the typeface of numbers and units independently of the size needed to fit."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QFontMetricsF, QPainter, QTextLayout
from PySide6.QtWidgets import QApplication

from dmm_monitor import panel_controls
from dmm_monitor.frontpanel import Panel
from dmm_monitor.session_data import Sample, Session
from dmm_monitor.smoothed_trend import TrendResult
from dmm_monitor.trace_workspace import TraceWorkspace, _fit_number


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    registered = []
    if "WINDIR" in os.environ:
        # Windows offscreen can start with an empty font database. Use local fonts if present.
        for family, filename in (("Bahnschrift", "bahnschrift.ttf"), ("Segoe UI", "segoeui.ttf")):
            path = Path(os.environ["WINDIR"], "Fonts", filename)
            if family not in QFontDatabase.families() and path.is_file():
                font_id = QFontDatabase.addApplicationFont(str(path))
                if font_id >= 0:
                    registered.append(font_id)
    widget = Panel()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    try:
        yield widget
    finally:
        widget.close()
        app.processEvents()
        for font_id in registered:
            QFontDatabase.removeApplicationFont(font_id)


def _assert_overview_style(font, reference):
    # QFontInfo alone can report the same fallback for every request on a headless runner.
    assert font.families() == reference.families()
    assert font.styleHint() == reference.styleHint()
    assert font.weight() == reference.weight() == QFont.Weight.Normal
    assert font.style() == reference.style() == QFont.Style.StyleNormal
    tag = QFont.Tag.fromString("tnum")
    assert font.featureValue(tag) == reference.featureValue(tag) == 1
    assert font.pixelSize() > 0
    scaled = QFont(reference)
    scaled.setPixelSize(font.pixelSize())
    actual, expected = QFontInfo(font), QFontInfo(scaled)
    assert actual.family() == expected.family()
    assert actual.weight() == expected.weight()
    assert actual.styleName() == expected.styleName()
    if "Bahnschrift" in QFontDatabase.families():
        assert actual.family() == "Bahnschrift"
        assert actual.weight() == QFont.Weight.Normal


def _check_painted_number(label):
    # A long reading may shrink again at paint time. Capture the face and the final transform.
    drawn = []

    class CapturePainter(QPainter):
        def drawText(self, rect, alignment, text):
            drawn.append((rect.right(), text, self.font(), self.worldTransform().m11()))
            return super().drawText(rect, alignment, text)

    with patch.object(panel_controls, "QPainter", CapturePainter):
        label.grab()
    # A separately painted minus sign belongs to the left of the digits.
    assert "".join(part for _, part, _, _ in sorted(drawn)) == label.text()
    reference, _, _ = _fit_number(label.text(), 24, 450, label)
    for _, _, font, scale in drawn:
        _assert_overview_style(font, reference)
        assert QFontMetricsF(font, label).horizontalAdvance(label.text()) * scale <= label.width() + 1


def _check_readings(panel, pairs):
    QApplication.processEvents()
    QApplication.processEvents()
    reference, _, _ = _fit_number("-01.234 567 8 V", 28, 460, panel)
    assert reference.family() == "Bahnschrift"
    for number, unit in [(panel._reading, panel._unit), *pairs]:
        for label in (number, unit):
            assert label.isVisible() and label.width() > 0
            assert label.text() not in ("", "—")
            _assert_overview_style(label.font(), reference)
        assert not number.geometry().intersects(unit.geometry())


def test_all_ten_digits_have_equal_advance_in_a_shaped_reading(panel):
    digits = "0123456789"
    for size in (11, 14, 23, 37, 77):
        font, _, _ = _fit_number(digits, size, 1200, panel)
        assert font.featureValue(QFont.Tag.fromString("tnum")) == 1
        if not QFontInfo(font).family():
            # A fontless Qt plugin can only verify the requested OpenType feature.
            continue
        layout = QTextLayout(digits, font, panel)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(1200)
        layout.endLayout()
        positions = [line.cursorToX(i)[0] for i in range(len(digits) + 1)]
        advances = [b - a for a, b in zip(positions, positions[1:])]
        assert min(advances) > 0
        assert max(advances) - min(advances) <= 1 / 64, (size, advances)


def test_reading_and_all_eight_statistics_match_overview_as_the_panel_resizes(panel):
    panel.install_workspace(TraceWorkspace())
    panel.show()
    panel.set_measurements([], reading="-01.234 567 8", reading_unit="V")
    session = Session()
    for i, value in enumerate((-1.235, -1.232, -1.2345678)):
        session.append(Sample(i, value, "34410A", "VOLT:DC", "10 V", "V"))
    trace = SimpleNamespace(series=session.latest_key, reference=0.0, color="#64befe")
    trend = TrendResult(span=0.0007, delta=-0.0004, residual_rms=0.000018)
    noise = {"extra_label": "NS 0.005–0.05 Hz", "extra": "12.345 678 9", "extra_unit": "µV"}
    table = panel.overview_stats
    table.display(session.window_stats(), trace, trend, ns_frame=noise)
    assert len(table.cells) == 8
    for mode, width in (("chart", 1350), ("shared", 860), ("spectrum", 630), ("xy", 1180), ("chart", 710)):
        panel.resize(width, 720)
        panel.set_plot_options(mode=mode)
        _check_readings(panel, [(cell.value, cell.unit) for cell in table.cells.values()])
        assert panel._reading.text() == "-01.234 567 8"
        assert panel._unit.text() == "V"
        assert table.cells["ns"].value.text() == noise["extra"]
        assert table.cells["ns"].unit.text() == "µV"
        _check_painted_number(table.cells["ns"].value)


def test_standalone_readouts_keep_the_regular_face_when_painting_long_signed_numbers(panel):
    panel.resize(630, 400)
    panel.show()
    panel.set_plot_options(mode="spectrum")
    text = "-00.000 000 1"
    panel.set_measurements(
        [], reading=text, reading_unit="V", unit="nV", minimum=text, average=text, maximum=text
    )
    _check_readings(panel, zip(panel._stat_values, panel.stat_units, strict=True))

    for label in (panel._reading, *panel._stat_values):
        _check_painted_number(label)
