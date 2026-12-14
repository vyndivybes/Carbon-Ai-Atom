"""
core/galaxy_window.py
=====================
PyQt6 WebGL Window Controller for Carbon AI Atom's 3D Knowledge Galaxy & H.O.L.O. 3D Deck.
Bridges `KnowledgeGalaxyEngine` and live MediaPipe hand-gesture tracking (`gesture_utils.py`)
into `assets/knowledge_galaxy/index.html`.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from PyQt6.QtCore import QCoreApplication, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core.knowledge_galaxy import KnowledgeGalaxyEngine

logger = logging.getLogger("GalaxyWindow")

try:
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    WEB_ENGINE_AVAILABLE = True
except Exception:
    QWebEngineView = None  # type: ignore[assignment]
    WEB_ENGINE_AVAILABLE = False


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


GALAXY_HTML_FILE = _base_dir() / "assets" / "knowledge_galaxy" / "index.html"


class GalaxyWindow(QWidget):
    """Interactive 3D Knowledge Galaxy & H.O.L.O. Spatial 3D Model Overlay."""

    _cmd_sig = pyqtSignal(dict)
    _instance: Optional[GalaxyWindow] = None

    @classmethod
    def get_instance(cls, parent: Optional[QWidget] = None) -> GalaxyWindow:
        if cls._instance is None:
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("GalaxyWindow must be initialized on the Qt GUI thread.")
            cls._instance = GalaxyWindow(parent)
        elif parent is not None and cls._instance.parent() != parent:
            try:
                cls._instance.setParent(parent)
            except Exception:
                pass
        return cls._instance

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        GalaxyWindow._instance = self
        self._engine = KnowledgeGalaxyEngine.get_instance()
        self._page_ready = False
        self._pending_js: list[str] = []

        self.setWindowTitle("Carbon AI Atom — 3D Knowledge Galaxy & H.O.L.O. Deck")
        self.resize(1060, 720)
        self.setStyleSheet("background-color: #020305; color: #f4f6f8;")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        top_bar = QWidget(self)
        top_bar.setFixedHeight(38)
        top_bar.setStyleSheet(
            "background: #070a10; border-bottom: 1px solid rgba(0, 229, 255, 0.25);"
        )
        bar_layout = QHBoxLayout(top_bar)
        bar_layout.setContentsMargins(14, 4, 14, 4)

        title_lbl = QLabel("⚛ CARBON KNOWLEDGE GALAXY  ·  H.O.L.O. 3D SPATIAL DECK")
        title_lbl.setStyleSheet("color: #00e5ff; font-size: 11px; font-weight: 700; letter-spacing: 1.2px;")
        bar_layout.addWidget(title_lbl)
        bar_layout.addStretch(1)

        refresh_btn = QPushButton("↻ Sync Vault")
        refresh_btn.setStyleSheet(
            "QPushButton { background: rgba(0,229,255,0.12); color: #80ffff; border: 1px solid rgba(0,229,255,0.3); "
            "border-radius: 6px; padding: 3px 10px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(0,229,255,0.24); }"
        )
        refresh_btn.clicked.connect(self.sync_graph)
        bar_layout.addWidget(refresh_btn)

        close_btn = QPushButton("✕")
        close_btn.setFixedWidth(28)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #8e949d; border: none; font-size: 13px; }"
            "QPushButton:hover { color: #ff3b30; }"
        )
        close_btn.clicked.connect(self.hide)
        bar_layout.addWidget(close_btn)
        root.addWidget(top_bar)

        if WEB_ENGINE_AVAILABLE and QWebEngineView is not None:
            self._web = QWebEngineView(self)
            self._web.loadFinished.connect(self._on_load_finished)
            self._web.setUrl(QUrl.fromLocalFile(str(GALAXY_HTML_FILE.resolve())))
            root.addWidget(self._web, 1)
        else:
            self._web = None
            fallback = QLabel("PyQt6-WebEngine is required to render the 3D Knowledge Galaxy.")
            fallback.setAlignment(Qt.AlignmentFlag.AlignCenter)
            root.addWidget(fallback, 1)

        self._cmd_sig.connect(self._handle_command_on_gui)

    def _on_load_finished(self, ok: bool) -> None:
        self._page_ready = bool(ok)
        if self._page_ready:
            self.sync_graph()
            while self._pending_js:
                self._run_js(self._pending_js.pop(0))

    def _run_js(self, script: str) -> None:
        if self._web is None:
            return
        if not self._page_ready:
            self._pending_js.append(script)
            return
        self._web.page().runJavaScript(script)

    def dispatch(self, payload: Dict[str, Any]) -> None:
        """Thread-safe command dispatcher from voice/tool worker threads."""
        self._cmd_sig.emit(dict(payload))

    def _handle_command_on_gui(self, cmd: Dict[str, Any]) -> None:
        action = cmd.get("action", "open")
        if action in ("open", "show"):
            self.show()
            self.raise_()
            self.sync_graph()
            if cmd.get("mode"):
                self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.switchMode({json.dumps(cmd['mode'])});")
        elif action == "fly_to":
            self.show()
            self.raise_()
            nid = cmd.get("node_id", "")
            content = cmd.get("content", "")
            self._run_js(
                f"window.CarbonGalaxy && window.CarbonGalaxy.flyToNode({json.dumps(nid)}, {json.dumps(content)});"
            )
        elif action == "spawn_star":
            self.show()
            self.raise_()
            node = cmd.get("node")
            if node:
                self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.spawnStar({json.dumps(node)});")
        elif action == "holo_explode":
            self.show()
            self.raise_()
            model_id = cmd.get("model_id")
            factor = float(cmd.get("factor", 0.65))
            self._run_js("window.CarbonGalaxy && window.CarbonGalaxy.switchMode('holo');")
            if model_id:
                self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.selectHoloModel({json.dumps(model_id)});")
            QTimer.singleShot(
                80,
                lambda: self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.setExplodeFactor({factor});"),
            )
        elif action == "gesture":
            self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.applyGesture({json.dumps(cmd)});")

    def sync_graph(self) -> None:
        payload = self._engine.build_graph()
        self._run_js(f"window.CarbonGalaxy && window.CarbonGalaxy.loadGraph({json.dumps(payload)});")
