"""Common palette and native Qt controls for the desktop application."""

from PySide6.QtGui import QColor, QPalette


def apply_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        "Window": "#101927",
        "WindowText": "#edf5ff",
        "Base": "#0c1421",
        "AlternateBase": "#192a3a",
        "Text": "#edf5ff",
        "Button": "#1d3146",
        "ButtonText": "#edf5ff",
        "Highlight": "#28596b",
        "HighlightedText": "white",
        "PlaceholderText": "#93a8b7",
        "ToolTipBase": "#1d3146",
        "ToolTipText": "white",
    }
    for role, color in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    app.setPalette(palette)
    app.setStyleSheet("""
        QMainWindow::separator { width: 3px; background: #273549; }
        QMainWindow::separator:hover { background: #69e2cc; }
        QMenu { background: #182638; color: #e6f3ff; border: 1px solid #41536a; padding: 5px; }
        QMenu::item { padding: 7px 26px 7px 14px; border-radius: 3px; font: 14px "Segoe UI"; }
        QMenu::item:selected { background: #2a495f; }
        QMenu::separator { height: 1px; margin: 4px; background: #3c5269; }
        QStatusBar { color: #bdd9e8; }
    """)
