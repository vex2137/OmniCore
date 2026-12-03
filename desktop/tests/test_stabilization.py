"""Layout checks use real native widgets, never infer hardware/desktop support."""

import json
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from omnicore.desktop.config import DesktopConfig
from omnicore.desktop.themes import PALETTES, contrast_ratio, readable_accent


def test_palette_contrast():
    for colors in PALETTES.values():
        bg, panel, field, fg, muted, _ = colors
        assert min(contrast_ratio(fg, surface) for surface in (bg, panel, field)) >= 4.5
        assert contrast_ratio(muted, bg) >= 4.5
        for chosen in ("#000000", "#ffffff", "#24aabb", "#6957d9"):
            adjusted = readable_accent(chosen, fg, (bg, panel, field))
            assert min(contrast_ratio(adjusted, surface) for surface in (bg, panel, field)) >= 4.5


def test_scale_is_logical_and_survives_restart(desktop, tmp_path, monkeypatch):
    w = desktop
    monkeypatch.setenv("QT_SCALE_FACTOR", "2")
    for scale in (80, 100, 150, 175, 200, 100):
        w.ui_scale.setValue(scale)
        assert f"font: {round(14 * scale / 100)}px" in w.styleSheet()
        assert os.environ["QT_SCALE_FACTOR"] == "2"
    w.ui_scale.setValue(200)
    path = tmp_path / "prefs.json"
    w.config.save(path)
    assert DesktopConfig.load(path).ui_scale == 200


def test_major_views_resolution_and_scale_matrix(desktop, qtbot):
    w = desktop
    w.onboarding.hide()
    from test_desktop import fixture_gguf, request

    from omnicore.desktop.config import data_path

    for name in ("Model testowy z długą nazwą", "Drugi model"):
        path = data_path() / "models" / (name + ".gguf")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fixture_gguf())
        request(w, "POST", "/api/v1/text/models/import", {"path": str(path)})
    w.refresh_models()
    record = request(w, "POST", "/api/v1/text/conversations", {"title": "Rozmowa do oceny układu"})
    for role, content in (
        ("user", "Sprawdź układ przy dużym tekście."),
        (
            "assistant",
            "## Przykładowa historia\n\n- Pierwszy punkt\n- Drugi punkt\n\n"
            "```python\nprint('layout')\n```",
        ),
    ):
        request(
            w,
            "POST",
            f"/api/v1/text/conversations/{record['id']}/messages",
            {"role": role, "content": content},
        )
    w.refresh_conversations(record["id"])
    qtbot.waitUntil(lambda: len(w.messages) == 2 and len(w.models) == 2)
    output = os.environ.get("OMNICORE_STABILITY_OUTPUT")
    destination = Path(output) if output else None
    if destination:
        destination.mkdir(parents=True, exist_ok=True)
    report = []
    views = (
        (0, None, "chat"),
        (1, 0, "models"),
        (1, 1, "hugging-face"),
        (1, 2, "transfers"),
        (2, None, "settings"),
        (3, None, "diagnostics"),
    )
    for scale in (80, 100, 125, 150, 175, 200):
        w.ui_scale.setValue(scale)
        for width, height in ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440)):
            for page, tab, name in views:
                w.navigate(page)
                if tab is not None:
                    w.model_tabs.setCurrentIndex(tab)
                w.resize(width, height)
                qtbot.wait(40)
                sample = {
                    "scale": scale,
                    "view": name,
                    "requested": [width, height],
                    "actual": [w.width(), w.height()],
                }
                report.append(sample)
                if destination:
                    w.grab().save(str(destination / f"{name}-{width}x{height}-{scale}.png"))
                assert w.width() == width and w.height() == height, sample
                assert w.conversation_list.height() >= 150, sample
                # Visible top-level action buttons must fit their text. Scrolled content
                # is checked through its native viewport rather than forced into the window.
                for button in w.findChildren(QPushButton):
                    if button.isVisible() and button.text() and not w.config.sidebar_compact:
                        assert button.width() >= button.minimumSizeHint().width(), (
                            sample,
                            button.text(),
                            button.width(),
                            button.minimumSizeHint().width(),
                        )
    if destination:
        w.navigate(0)
        w.toggle_sidebar()
        qtbot.wait(80)
        w.grab().save(str(destination / "compact-150.png"))
        (destination / "matrix.json").write_text(json.dumps(report, indent=2))


def test_large_histories_and_catalogs_remain_bounded(desktop, qtbot, monkeypatch):
    from datetime import UTC, datetime
    from time import perf_counter

    w = desktop
    # Synthetic catalog/history data exercise presentation only, never inference.
    monkeypatch.setattr(w.api, "request", lambda *args, **kwargs: None)
    w.models = [
        dict(
            id=str(i),
            backend="llama.cpp",
            name=f"Model {i:04d} — długi opis",
            size_bytes=i,
            compatibility="unverified",
            format="GGUF",
            location="/fixture",
            metadata={},
        )
        for i in range(1000)
    ]
    started = perf_counter()
    w.refresh_model_table()
    model_seconds = perf_counter() - started
    assert w.model_table.rowCount() == 1000
    w.model_sort.setCurrentIndex(w.model_sort.findData("sort_size"))
    assert w.model_table.item(0, 0).data(Qt.UserRole) == "999"
    w.model_search.setText("Model 0999")
    assert w.model_table.rowCount() == 1
    now = datetime.now(UTC).isoformat()
    w.conversations = [
        dict(id=str(i), title=f"Rozmowa {i}", updated_at=now, pinned=i < 10) for i in range(5000)
    ]
    started = perf_counter()
    w._fill_conversations()
    history_seconds = perf_counter() - started
    assert w.conversation_list.count() == 5000
    assert w.conversation_list.itemWidget(w.conversation_list.item(0)) is not None
    w.toggle_history_group("today")
    assert w.conversation_list.item(11).isHidden()
    messages = [dict(id=str(i), role="user", content=f"Message {i}") for i in range(10000)]
    w.transcript.set_messages(messages, w.tr)
    assert len(w.transcript.cards) == 60
    assert w.transcript.more.isVisible()
    w.navigate(1)
    qtbot.wait(60)
    w.model_search.setFocus()
    assert w.model_search.hasFocus()
    assert w.model_search.accessibleName()
    output = os.environ.get("OMNICORE_STABILITY_OUTPUT")
    if output:
        Path(output).mkdir(parents=True, exist_ok=True)
        Path(output, "large-catalog.json").write_text(
            json.dumps(
                {
                    "model_rows": 1000,
                    "history_rows": 5000,
                    "messages": 10000,
                    "rendered_messages": len(w.transcript.cards),
                    "model_seconds": model_seconds,
                    "history_seconds": history_seconds,
                },
                indent=2,
            )
        )


def test_external_dpr_does_not_rescale_logical_fonts(desktop):
    from PySide6.QtWidgets import QApplication

    w = desktop
    w.ui_scale.setValue(150)
    assert w.model_search.font().pixelSize() == 21
    expected = os.environ.get("OMNICORE_EXPECT_DPR")
    if expected:
        assert QApplication.primaryScreen().devicePixelRatio() == float(expected)
    output = os.environ.get("OMNICORE_STABILITY_OUTPUT")
    if output:
        Path(output).mkdir(parents=True, exist_ok=True)
        Path(output, "dpi.json").write_text(
            json.dumps(
                {
                    "screen_dpr": QApplication.primaryScreen().devicePixelRatio(),
                    "scale_percent": w.config.ui_scale,
                    "logical_font_pixels": w.model_search.font().pixelSize(),
                },
                indent=2,
            )
        )


def test_sidebar_and_transfer_empty_state(desktop, qtbot, tmp_path):
    w = desktop
    assert w.sidebar_toggle.width() <= 32
    assert w.sidebar_width.parentWidget() is not w.history_panel
    w.shell.moveSplitter(280, 1)
    qtbot.waitUntil(lambda: w.config.sidebar_width == w.sidebar.width())
    assert 200 <= w.sidebar.width() <= 360
    path = tmp_path / "prefs.json"
    w.config.save(path)
    assert DesktopConfig.load(path).sidebar_width == w.sidebar.width()
    w.downloads = []
    w._show_download_progress()
    assert not w.transfers_empty.isHidden()
    assert w.download_progress.isHidden() and w.download_list.isHidden()
    w.downloads = [{"id": "transfer", "state": "running", "percent": 42}]
    w.download_list.addItem("transfer", "transfer")
    w._show_download_progress()
    assert w.transfers_empty.isHidden()
    assert not w.download_progress.isHidden()
    assert w.download_progress.value() == 42


def test_keyboard_search_from_compact_mode(desktop, qtbot):
    w = desktop
    w.toggle_sidebar()
    assert w.config.sidebar_compact
    qtbot.keyClick(w, Qt.Key_F, Qt.ControlModifier)
    qtbot.waitUntil(lambda: w.history_search.hasFocus())
    assert not w.config.sidebar_compact
    qtbot.keyClick(w.history_search, Qt.Key_Tab)
    assert w.history_search_close.hasFocus()
    assert w.history_search_close.accessibleName()


def test_beta3_all_history_headers_fit_at_narrow_widths(desktop, qtbot):
    from datetime import UTC, datetime, timedelta

    w = desktop
    now = datetime.now(UTC)
    w.conversations = [
        {
            "id": str(index),
            "title": "Historia o długiej nazwie " * 4,
            "pinned": index == 0,
            "updated_at": (now - timedelta(days=age)).isoformat(),
        }
        for index, age in enumerate((0, 0, 1, 3, 10, 60))
    ]
    w.onboarding.hide()
    w.resize(1280, 720)
    for locale in ("pl-PL", "en-US"):
        w.language.setCurrentIndex(w.language.findData(locale))
        for scale in (80, 100, 125, 150, 175, 200):
            w.ui_scale.setValue(scale)
            widths = (
                (200, 240)
                if scale <= 150
                else (min(360, round(200 * scale / 150)), min(360, round(240 * scale / 150)))
            )
            for width in widths:
                w.sidebar_width.setValue(width)
                w._fill_conversations()
                qtbot.wait(20)
                headings = w.conversation_list.findChildren(QPushButton, "historyHeading")
                assert len(headings) == 6
                for heading in headings:
                    assert " ".join(heading.text().split()) == "▾ " + heading.accessibleName()
                    for line in heading.text().splitlines():
                        assert (
                            heading.width() >= heading.fontMetrics().horizontalAdvance(line) + 4
                        ), (locale, scale, width, heading.text(), heading.width())
                    assert heading.height() >= (
                        len(heading.text().splitlines()) * heading.fontMetrics().lineSpacing() + 4
                    )
    output = os.environ.get("OMNICORE_STABILITY_OUTPUT")
    if output:
        Path(output).mkdir(parents=True, exist_ok=True)
        w.language.setCurrentIndex(w.language.findData("pl-PL"))
        qtbot.wait(80)
        w.grab().save(str(Path(output) / "history-groups-150.png"))


def test_beta3_compact_sidebar_scales_proportionally(desktop, qtbot):
    w = desktop
    w.resize(1280, 760)
    w.sidebar_width.setValue(320)
    w.toggle_sidebar()
    assert w.config.sidebar_compact
    for scale in (80, 90, 100, 125, 150, 175, 200):
        w.ui_scale.setValue(scale)
        qtbot.wait(30)
        expected_sidebar = max(1, round(56 * scale / 100))
        expected_btn = max(1, round(36 * scale / 100))
        assert w.sidebar.width() == expected_sidebar
        if scale == 100:
            assert w.sidebar.width() == 56
            assert 34 <= w.sidebar_toggle.width() <= 38
        centers = []
        for btn in (w.sidebar_toggle, w.new_button, *w.nav):
            assert btn.isVisible()
            assert btn.width() == expected_btn
            assert btn.height() == expected_btn
            assert btn.width() < w.sidebar.width()
            assert btn.width() >= btn.minimumSizeHint().width()
            assert btn.height() >= btn.minimumSizeHint().height()
            centers.append(btn.geometry().center().x())
        assert max(centers) - min(centers) <= 1


def test_beta3_qss_arrow_icons_for_all_themes(desktop, qtbot):
    import re

    w = desktop
    for theme in ("system", "light", "midnight", "graphite", "oled", "ocean", "forest"):
        w.theme.setCurrentIndex(w.theme.findData(theme))
        qtbot.wait(10)
        qss = w.styleSheet()
        assert "QComboBox::down-arrow" in qss
        assert "QSpinBox::up-arrow" in qss
        assert "QSpinBox::down-arrow" in qss
        urls = re.findall(r'image:\s*url\("([^"]+)"\)', qss)
        assert len(urls) >= 6
        for path_str in urls:
            p = Path(path_str)
            assert p.is_file() and p.stat().st_size > 0


def test_beta3_settings_form_bounded_and_compact(desktop, qtbot):
    w = desktop
    w.resize(1440, 900)
    w.navigate(2)
    qtbot.wait(40)
    assert w.settings_container.maximumWidth() == 850
    assert w.settings_container.width() <= 850
    assert w.accent_button.width() < 300
    assert w.updates.check.width() < 300
    w.ui_scale.setValue(125)
    qtbot.wait(30)
    assert w.settings_container.maximumWidth() == round(850 * 1.25)


def test_checkboxes_match_card_surface_across_themes_and_scales(desktop, qtbot):
    from PySide6.QtGui import QColor

    from omnicore.desktop.themes import resolve_theme_tokens

    w = desktop
    w.onboarding.hide()
    w.resize(1440, 900)
    w.navigate(2)
    w.advanced_toggle.setChecked(True)
    qtbot.wait(30)
    assert w.advanced_settings.isVisible()

    for theme in ("system", "light", "midnight", "graphite", "oled", "ocean", "forest"):
        w.theme.setCurrentIndex(w.theme.findData(theme))
        qtbot.wait(20)
        qss = w.styleSheet()
        assert "QCheckBox" in qss
        assert "background: transparent" in qss
        assert "QCheckBox::indicator:checked" in qss
        assert "QCheckBox::indicator:disabled" in qss
        assert "QCheckBox:focus" in qss
        tokens = resolve_theme_tokens(
            theme, system_dark=w._theme_dark, custom_accent=w.config.accent
        )
        expected_panel = QColor(tokens.panel)

        for box in (w.ollama_enabled, w.thinking):
            assert box.isVisible()
            for checked in (False, True):
                box.setChecked(checked)
                box.setEnabled(True)
                qtbot.wait(10)
                shot = w.advanced_settings.grab().toImage()
                origin = box.mapTo(w.advanced_settings, box.rect().topRight())
                # Sample composited pixel inside the checkbox away from indicator/text.
                sample_px = shot.pixelColor(
                    max(0, origin.x() - 3), min(shot.height() - 1, origin.y() + 3)
                )
                assert abs(sample_px.red() - expected_panel.red()) <= 3
                assert abs(sample_px.green() - expected_panel.green()) <= 3
                assert abs(sample_px.blue() - expected_panel.blue()) <= 3
                if tokens.bg != tokens.panel:
                    assert sample_px != QColor(tokens.bg)
            box.setEnabled(False)
            qtbot.wait(5)
            assert not box.isEnabled()
            box.setEnabled(True)

    for scale in (80, 100, 125, 150, 175, 200):
        w.ui_scale.setValue(scale)
        qtbot.wait(20)
        for box in (w.ollama_enabled, w.thinking):
            assert box.width() >= box.minimumSizeHint().width(), (scale, box.text())


def test_user_and_assistant_bubble_sizing_wrapping_across_scales_themes_and_drawer(desktop, qtbot):
    from test_desktop import request

    from omnicore.desktop.transcript import SafeMarkdown

    w = desktop
    w.onboarding.hide()
    short_samples = [
        "Hi",
        "siema co tam agent",
        "Hello, how are you today?",
        "Zażółć gęślą jaźń",
        "Cześć 🚀🎉",
    ]
    long_url = "https://example.com/" + "/".join(["segment"] * 18)
    long_sentence = (
        "This is a deliberately long two hundred character user message designed to verify "
        "clean wrapping inside the OmniCore desktop chat viewport at roughly seventy percent width "
        "without horizontal overflow."
    )
    multi_paragraph = "First paragraph with enough context.\n\nSecond paragraph following cleanly."
    code_msg = "```python\nprint('omnicore-1.0.0')\n```"

    record = request(w, "POST", "/api/v1/text/conversations", {"title": "Bubble Matrix"})
    all_user = [*short_samples, long_sentence, multi_paragraph, long_url, code_msg]
    for text in all_user:
        request(
            w,
            "POST",
            f"/api/v1/text/conversations/{record['id']}/messages",
            {"role": "user", "content": text},
        )
    request(
        w,
        "POST",
        f"/api/v1/text/conversations/{record['id']}/messages",
        {
            "role": "assistant",
            "content": "Siema! Wszystko działa 😎 W czym mogę Ci pomóc?\n\n" + long_url,
        },
    )
    w.navigate(0)
    w.refresh_conversations(record["id"])
    qtbot.waitUntil(lambda: len(w.transcript.cards) == len(all_user) + 1)

    for theme in ("system", "light", "midnight", "graphite", "oled", "ocean", "forest"):
        w.theme.setCurrentIndex(w.theme.findData(theme))
        qtbot.wait(5)

    for drawer_open in (False, True):
        if w.context_button.isChecked() != drawer_open:
            w.context_button.click()
        for width, height in ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440)):
            for scale in (80, 100, 125, 150, 175, 200):
                w.ui_scale.setValue(scale)
                w.resize(width, height)
                qtbot.wait(20)
                vp_w = w.transcript.viewport().width()
                max_allowed = w.transcript._user_bubble_limit() + 4
                assert w.transcript.horizontalScrollBar().maximum() == 0

                for idx, _ in enumerate(short_samples):
                    card = w.transcript.cards[idx]
                    md = card.findChild(SafeMarkdown)
                    assert md is not None
                    block = md.document().begin()
                    natural_w = md.fontMetrics().horizontalAdvance(short_samples[idx])
                    if natural_w + 16 <= md.viewport().width():
                        assert block.layout().lineCount() == 1, (
                            drawer_open,
                            width,
                            scale,
                            short_samples[idx],
                            md.width(),
                            md.viewport().width(),
                        )
                    assert card.bubble.width() <= max_allowed

                for idx in range(len(short_samples), len(short_samples) + 3):
                    card = w.transcript.cards[idx]
                    assert card.bubble.width() <= max_allowed, (
                        drawer_open,
                        width,
                        scale,
                        idx,
                        card.bubble.width(),
                        max_allowed,
                        vp_w,
                    )
