# macOS: NSPanel без key window, клик-проход на окно внизу (Chrome), все Spaces + FullScreenAuxiliary.
# pip install pyobjc-framework-Cocoa
#
# Захват экрана (OBS и др.): по умолчанию ставится NSWindowSharingNone — окно не отдаётся в часть
# legacy Quartz-захватов окон. Запись всего дисплея через Screen Capture Kit OBS может всё равно
# показывать панель — тогда в OBS используйте «Захват окна» только нужного приложения или выведите
# ASSISTANT_PEEK_VISIBLE_ON_RECORDING=1, если нужно явное участие в шэринге.
#

from __future__ import annotations

import os
import warnings
from typing import Any, Optional

_panel: Optional[Any] = None
_label: Optional[Any] = None


def _apply_exclude_from_screen_capture(panel: Any) -> None:
    """Просим систему не включать панель в шэринг окон (частично помогает против записи «окно за окном»)."""
    if os.getenv("ASSISTANT_PEEK_VISIBLE_ON_RECORDING", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return
    try:
        from AppKit import NSWindowSharingNone  # type: ignore[import-not-found]

        if hasattr(panel, "setSharingType_"):
            panel.setSharingType_(int(NSWindowSharingNone))
    except Exception:
        try:
            if hasattr(panel, "setSharingType_"):
                panel.setSharingType_(0)
        except Exception:
            pass


def _build_panel() -> tuple[Any, Any]:
    from AppKit import (  # type: ignore[import-not-found]
        NSBackingStoreBuffered,
        NSColor,
        NSFont,
        NSLineBreakByWordWrapping,
        NSPanel,
        NSPopUpMenuWindowLevel,
        NSMakeRect,
        NSScreen,
        NSTextField,
        NSWindowCollectionBehaviorCanJoinAllSpaces,
        NSWindowCollectionBehaviorFullScreenAuxiliary,
        NSWindowCollectionBehaviorStationary,
        NSWindowStyleMaskBorderless,
        NSWindowStyleMaskNonactivatingPanel,
    )

    w, h = 720.0, 160.0
    screen = NSScreen.mainScreen()
    vf = screen.visibleFrame() if screen is not None else NSMakeRect(0, 0, 1200, 800)
    # Окно — снизу по центру: в Cocoa (x,y) — левый нижний угол, y = нижняя кромка окна
    x = vf.origin.x + (vf.size.width - w) * 0.5
    y = vf.origin.y + 20.0
    rect = NSMakeRect(x, y, w, h)

    style = int(NSWindowStyleMaskBorderless) | int(NSWindowStyleMaskNonactivatingPanel)
    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        rect, style, NSBackingStoreBuffered, False
    )
    b = (
        int(NSWindowCollectionBehaviorCanJoinAllSpaces)
        | int(NSWindowCollectionBehaviorStationary)
        | int(NSWindowCollectionBehaviorFullScreenAuxiliary)
    )
    try:
        panel.setCollectionBehavior_(b)
    except Exception:
        try:
            panel.setCollectionBehavior_(
                int(NSWindowCollectionBehaviorCanJoinAllSpaces)
                | int(NSWindowCollectionBehaviorFullScreenAuxiliary)
            )
        except Exception:
            pass

    try:
        panel.setLevel_(int(NSPopUpMenuWindowLevel))
    except Exception:
        pass
    panel.setOpaque_(False)
    try:
        panel.setBackgroundColor_(
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.06, 0.06, 0.06, 0.45)
        )
    except Exception:
        panel.setBackgroundColor_(NSColor.colorWithRed_green_blue_alpha_(0.06, 0.06, 0.06, 0.45))
    # Меньше — заметно прозрачнее; фон дублирует с лёгкой плотностью
    panel.setAlphaValue_(0.64)
    panel.setIgnoresMouseEvents_(True)
    for setter in ("setCanBeKey_", "setCanBecomeKey_"):
        if hasattr(panel, setter):
            try:
                getattr(panel, setter)(False)  # type: ignore[operator]
            except (TypeError, ValueError, AttributeError):
                pass
    if hasattr(panel, "setHidesOnDeactivate_"):
        try:
            panel.setHidesOnDeactivate_(False)
        except (TypeError, ValueError, AttributeError):
            pass
    if hasattr(panel, "setIsReleasedWhenClosed_"):
        panel.setIsReleasedWhenClosed_(False)

    label: Any
    if hasattr(NSTextField, "wrappingLabelWithString_"):
        label = NSTextField.wrappingLabelWithString_(" ")  # type: ignore[call-arg, misc]
    else:
        label = NSTextField.alloc().initWithFrame_(NSMakeRect(18, 18, w - 36, h - 36))

    label.setTextColor_(NSColor.whiteColor())
    label.setFont_(NSFont.systemFontOfSize_(20))
    for na, a in (("setBackgroundColor_", NSColor.clearColor), ("setBezeled_", False), ("setBordered_", False), ("setEditable_", False), ("setSelectable_", False), ("setDrawsBackground_", False)):
        if hasattr(label, na):
            try:
                getattr(label, na)(a() if callable(a) else a)  # type: ignore[operator]
            except (TypeError, ValueError, AttributeError):
                pass
    if hasattr(label, "setLineBreakMode_"):
        try:
            label.setLineBreakMode_(NSLineBreakByWordWrapping)
        except (TypeError, ValueError, AttributeError):
            pass
    if hasattr(label, "setMaximumNumberOfLines_"):
        try:
            label.setMaximumNumberOfLines_(0)
        except (TypeError, ValueError, AttributeError):
            pass
    if hasattr(label, "setFrame_"):
        label.setFrame_(((18, 18), (w - 36, h - 36)))
    cv = panel.contentView()
    if cv is not None and hasattr(cv, "addSubview_"):
        cv.addSubview_(label)  # type: ignore[call-arg]
    if hasattr(label, "setPreferredMaxLayoutWidth_"):
        try:
            label.setPreferredMaxLayoutWidth_(w - 40)
        except (TypeError, ValueError, AttributeError):
            pass

    _apply_exclude_from_screen_capture(panel)

    return panel, label


def _content_size_cocoa(
    t: str,
    max_w: float,
    line_height: float = 25.0,
) -> tuple[float, float, float, int]:
    """(ширина окна, высота, ширина для переноса, эфф.число строк) — компактно для короткого текста."""
    pad = 32.0
    # ~11 pt на знак в System 20, грубая оценка одной строки
    cpx = 11.0
    has_nl = "\n" in t
    lines = t.split("\n")
    longest_line = max((len(line) for line in lines), default=len(t))
    # Раньше любой '\n' включал ветку w=max_w (~800px) — окно «раздувалось». Компактно, если блок короткий.
    compact_multiline = (
        has_nl and longest_line < 58 and len(t) < 300 and len(lines) <= 8
    )
    if (not has_nl) and (len(t) < 50):
        one_line = float(len(t)) * cpx + 8.0
        w = min(max_w, max(96.0, one_line + pad * 2))
        cpl = max(1, int((w - pad * 2) // cpx))
        nlines = max(1, (len(t) + cpl - 1) // cpl)
    elif compact_multiline:
        one_line = float(longest_line) * cpx + 8.0
        w = min(max_w, max(96.0, one_line + pad * 2))
        cpl = max(1, int((w - pad * 2) // cpx))
        nlines = 0
        for line in lines:
            seg = line if line.strip() else " "
            nlines += max(1, (len(seg) + cpl - 1) // cpl)
        nlines = max(nlines, len(lines))
    else:
        w = max_w
        cpl = max(1, int((w - pad * 2) // cpx))
        nlines = max(1, (len(t) + cpl - 1) // cpl)
    nlines = max(nlines, t.count("\n") + 1)
    h = 16.0 + nlines * line_height + 12.0
    h = max(52.0, min(680.0, h))
    wrap_w = max(60.0, w - pad * 2)
    return w, h, wrap_w, nlines


def show(text: str) -> None:
    global _panel, _label
    t = (text or "").strip() or "Пока нет ответа — нажмите Enter или ="

    if _panel is None or _label is None:
        try:
            _panel, _label = _build_panel()
        except Exception as e:
            warnings.warn(f"macos_nonactivating_peek: {e}", stacklevel=2)
            return
    if _label is None or _panel is None:
        return

    from AppKit import NSMakeRect, NSScreen  # type: ignore[import-not-found]

    try:
        if hasattr(_label, "setStringValue_"):
            _label.setStringValue_(t)  # type: ignore[call-arg]
    except (TypeError, ValueError, AttributeError) as e:
        warnings.warn(f"macos_nonactivating_peek setString: {e}", stacklevel=2)
        return

    screen = NSScreen.mainScreen()
    vf = screen.visibleFrame() if screen is not None else NSMakeRect(0, 0, 1200, 800)
    max_w = min(800.0, max(200.0, vf.size.width - 24.0))
    w, h, wrap_w, _ = _content_size_cocoa(t, max_w)
    h = min(vf.size.height * 0.72, h)
    # Снизу по центру, отступ от нижнего края
    x = vf.origin.x + (vf.size.width - w) * 0.5
    bottom_margin = 18.0
    y = vf.origin.y + bottom_margin

    try:
        from AppKit import NSMakeRect as MR

        _panel.setFrame_display_(MR(x, y, w, h), True)  # type: ignore[call-arg]
    except (TypeError, ValueError, AttributeError) as e:
        warnings.warn(f"macos_nonactivating_peek setFrame: {e}", stacklevel=2)
    inner_w = w - 32.0
    inner_h = h - 32.0
    if inner_h < 10:
        inner_h = 20.0
    if hasattr(_label, "setFrame_"):
        _label.setFrame_(((16, 16), (max(4.0, inner_w), max(4.0, inner_h))))  # type: ignore[call-arg]
    if hasattr(_label, "setPreferredMaxLayoutWidth_"):
        try:
            _label.setPreferredMaxLayoutWidth_(wrap_w)
        except (TypeError, ValueError, AttributeError):
            pass

    try:
        _panel.setAlphaValue_(0.64)
    except (TypeError, ValueError, AttributeError):
        pass
    try:
        _panel.orderFrontRegardless()  # type: ignore[call-arg]
    except Exception as e1:
        try:
            if hasattr(_panel, "orderFront_"):
                _panel.orderFront_(None)  # type: ignore[call-arg]
        except Exception as e2:
            warnings.warn(f"macos_nonactivating_peek order: {e1!r} {e2!r}", stacklevel=2)


def hide() -> None:
    global _panel
    if _panel is None:
        return
    try:
        if hasattr(_panel, "orderOut_"):
            _panel.orderOut_(None)  # type: ignore[call-arg]
    except (TypeError, ValueError, AttributeError):
        pass
