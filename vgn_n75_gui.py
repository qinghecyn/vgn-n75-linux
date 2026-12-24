#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-MITNC-1.0
"""VGN N75 RGB 键盘灯效 —— GTK4 / libadwaita 图形界面。

设备读写与协议实现全部复用同目录的 vgn_n75.py，本文件只负责界面。
运行: python3 vgn_n75_gui.py
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
import traceback
from contextlib import redirect_stdout
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import vgn_n75 as vgn  # noqa: E402

APP_ID = "io.github.qinghe.vgn75"
APP_NAME = "VGN N75 灯效"

MODE_LABELS = {
    "off": "关闭",
    "static": "常亮",
    "ridges": "波纹",
    "cloud": "云朵",
    "serpentine": "蛇形",
    "spectrum": "光谱",
    "breath": "呼吸",
    "reactive": "按键随动",
    "ripples": "涟漪",
    "traverse": "穿行",
    "stars": "星空",
    "bloom": "绽放",
    "roll": "滚动",
    "wave": "波浪",
    "cartoon": "卡通",
    "rain": "细雨",
    "scan": "扫描",
    "surmount": "登峰",
    "custom": "自定义",
}

# (CSS 名, 中文名, 颜色)
PALETTE = [
    ("red", "红", "#ff0000"),
    ("orange", "橙", "#ff8000"),
    ("yellow", "黄", "#ffff00"),
    ("green", "绿", "#00ff00"),
    ("cyan", "青", "#00ffff"),
    ("blue", "蓝", "#0000ff"),
    ("purple", "紫", "#a000ff"),
    ("pink", "粉", "#ff50a0"),
    ("white", "白", "#ffffff"),
]


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _rgba(rgb: tuple[int, int, int]) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.red = rgb[0] / 255.0
    rgba.green = rgb[1] / 255.0
    rgba.blue = rgb[2] / 255.0
    rgba.alpha = 1.0
    return rgba


def _mode_tooltip(mode: str) -> str:
    _, kreo, studio, has_color, has_random = vgn.MODES[mode]
    name = f"{kreo} / {studio}" if kreo != studio else kreo
    bits = [mode, name]
    if has_color:
        bits.append("支持自定义颜色")
    if has_random:
        bits.append("支持彩虹/随机色")
    if mode == "custom":
        bits.append("每键颜色需先在官方驱动里设好")
    return " · ".join(bits)


def _summary(status: dict) -> str:
    mode = status.get("mode", "?")
    label = MODE_LABELS.get(mode, mode)
    bits = [f"{label}（{mode}）"]
    if mode != "off":
        bits.append(str(status.get("color", "—")))
        if status.get("rainbow"):
            bits.append("彩虹")
        bits.append(f"亮度 {status.get('brightness', 0)}/4")
        bits.append(f"速度 {status.get('speed', 0)}/5")
        if mode not in ("static", "custom"):
            bits.append("左→右" if status.get("direction") == "ltr" else "右→左")
    bits.append(f"配置 {int(status.get('profile', 0)) + 1}")
    return " · ".join(bits)


def _is_permission_error(exc: BaseException) -> bool:
    text = str(exc)
    return any(
        key in text
        for key in ("无写权限", "不可访问", "Permission denied", "权限不够", "Operation not permitted")
    )


def _with_keyboard(op):
    """打开当前键盘的 vendor hidraw 接口，执行 op(kb)，然后关闭。"""
    devices = vgn.find_devices()
    path = vgn.pick_vendor_device(devices)
    transport = vgn.Transport(path)
    try:
        keyboard = vgn.N75Keyboard(transport)
        return op(keyboard)
    finally:
        transport.close()


def _probe_device(read: bool = True) -> dict:
    info = {"devices": [], "path": None, "status": None, "error": None}
    try:
        devices = vgn.find_devices()
    except OSError as exc:
        info["error"] = exc
        return info
    info["devices"] = devices
    if not devices:
        return info
    candidates = [d for d in devices if d.get("is_vendor_iface")]
    info["path"] = candidates[0]["path"] if candidates else None
    if not read:
        return info
    try:
        path = vgn.pick_vendor_device(devices)
        info["path"] = path
        transport = vgn.Transport(path)
        try:
            info["status"] = vgn.N75Keyboard(transport).read_status()
        finally:
            transport.close()
    except (OSError, TimeoutError, ValueError) as exc:
        info["error"] = exc
    return info


def _normalize_restore_state(state: object) -> dict:
    if not isinstance(state, dict):
        raise ValueError("不是 JSON 对象")
    mode = state.get("mode")
    if mode not in vgn.MODES:
        raise ValueError(f"灯效未知：{mode!r}")
    color = vgn.parse_color(str(state.get("color", "#ff0000")))
    try:
        brightness = int(state["brightness"])
        speed = int(state["speed"])
        rainbow = bool(state["rainbow"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"亮度/速度/彩虹字段无效：{exc}") from exc
    if brightness not in range(0, 5):
        raise ValueError(f"亮度超出范围：{brightness}")
    if speed not in range(1, 6):
        raise ValueError(f"速度超出范围：{speed}")
    direction = state.get("direction")
    if direction not in ("ltr", "rtl"):
        raise ValueError(f"方向无效：{direction!r}")
    profile = state.get("profile")
    if profile is not None:
        try:
            profile = int(profile)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置编号无效：{profile!r}") from exc
        if profile not in range(0, 3):
            raise ValueError(f"配置编号超出范围：{profile}")
    return {
        "mode": mode,
        "color": color,
        "brightness": brightness,
        "speed": speed,
        "direction": direction,
        "rainbow": rainbow,
        "profile": profile,
    }


def _build_css() -> str:
    chunks = [
        "button.color-chip { min-width: 22px; min-height: 22px; padding: 0;"
        " border-radius: 999px; background-image: none; }",
        "button.mode-button:checked { background-color: @accent_bg_color;"
        " color: @accent_fg_color; }",
    ]
    for css_name, _label, hexvalue in PALETTE:
        cls = f"button.color-chip.chip-{css_name}"
        chunks.append(
            f"{cls}, {cls}:hover, {cls}:active, {cls}:checked"
            f" {{ background-color: {hexvalue}; background-image: none; }}"
        )
    chunks.append("textview.log-view { font-family: monospace; font-size: 0.9em; }")
    return "\n".join(chunks)


class N75Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1100, 820)

        self._busy = False
        self._syncing = False
        self._selected_mode = "static"
        self._color = (255, 48, 127)
        self._last_brightness = 4
        self._pending_backup = None
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}
        self._chips: list[Gtk.Button] = []
        self._status_labels: dict[str, Gtk.Label] = {}

        self._build_ui()
        self._add_actions()
        self._set_mode("static")
        self._update_sensitivity()
        self._log("就绪，正在检测设备…")
        self.refresh()

    # ---------- 界面 ----------

    def _build_ui(self) -> None:
        header = Adw.HeaderBar()
        title = Adw.WindowTitle(title=APP_NAME, subtitle="键盘 RGB 控制")
        header.set_title_widget(title)

        self._refresh_btn = Gtk.Button()
        self._refresh_btn.set_icon_name("view-refresh-symbolic")
        self._refresh_btn.set_tooltip_text("重新检测设备并读取当前灯效 (F5)")
        self._refresh_btn.connect("clicked", lambda *_: self.activate_action("refresh", None))
        header.pack_start(self._refresh_btn)

        menu = Gio.Menu()
        menu.append("备份当前设置…", "win.backup")
        menu.append("从备份恢复…", "win.restore")
        menu.append("离线协议自测", "win.self-test")
        menu.append(f"关于 {APP_NAME}", "win.about")
        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_menu_model(menu)
        menu_btn.set_tooltip_text("菜单")
        menu_btn.set_primary(True)
        header.pack_end(menu_btn)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)

        self._banner = Adw.Banner()
        self._banner.set_button_label("重新检测")
        self._banner.set_revealed(False)
        self._banner.connect("button-clicked", lambda *_: self.activate_action("refresh", None))
        toolbar.add_top_bar(self._banner)

        paned = Gtk.Paned()
        paned.set_orientation(Gtk.Orientation.HORIZONTAL)
        paned.set_start_child(self._build_left())
        paned.set_end_child(self._build_right())
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_position(600)
        paned.set_wide_handle(False)
        toolbar.set_content(paned)

        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(toolbar)
        self.set_content(self._toast_overlay)

    def _build_left(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.append(self._build_mode_group())
        box.append(self._build_params_group())

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_child(box)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.set_homogeneous(True)
        footer.set_margin_top(8)
        footer.set_margin_bottom(16)
        footer.set_margin_start(20)
        footer.set_margin_end(20)

        self._apply_btn = Gtk.Button(label="应用灯效")
        self._apply_btn.add_css_class("suggested-action")
        self._apply_btn.add_css_class("pill")
        self._apply_btn.set_tooltip_text("把当前参数写入键盘并切换到这个板载配置")
        self._apply_btn.connect("clicked", lambda *_: self.apply_settings())
        footer.append(self._apply_btn)

        self._off_btn = Gtk.Button(label="关灯")
        self._off_btn.add_css_class("pill")
        self._off_btn.set_tooltip_text("把当前板载配置设为关闭")
        self._off_btn.connect("clicked", lambda *_: self.turn_off())
        footer.append(self._off_btn)

        pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pane.append(scrolled)
        pane.append(footer)
        return pane

    def _build_right(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.append(self._build_status_group())
        box.append(self._build_tips_group())
        box.append(self._build_log_group())

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(box)
        return scrolled

    def _group(self, title: str, description: str | None = None) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        group.set_title(title)
        if description:
            group.set_description(description)
        return group

    def _build_mode_group(self) -> Gtk.Widget:
        group = self._group("灯效模式", "选一种灯效；调好参数后点左下角“应用灯效”。")
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("card")
        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(6)
        grid.set_column_homogeneous(True)
        grid.set_row_homogeneous(True)
        grid.set_margin_top(10)
        grid.set_margin_bottom(10)
        grid.set_margin_start(10)
        grid.set_margin_end(10)
        for index, mode in enumerate(vgn.MODES):
            button = Gtk.ToggleButton()
            button.set_label(MODE_LABELS.get(mode, mode))
            button.set_tooltip_text(_mode_tooltip(mode))
            button.set_hexpand(True)
            button.add_css_class("mode-button")
            button.connect("toggled", self._on_mode_toggled, mode)
            grid.attach(button, index % 5, index // 5, 1, 1)
            self._mode_buttons[mode] = button
        card.append(grid)
        group.add(card)
        return group

    def _build_params_group(self) -> Gtk.Widget:
        group = self._group("参数")

        self.color_row = Adw.ActionRow()
        self.color_row.set_title("颜色")
        self.color_row.set_activatable(False)
        self.color_entry = Gtk.Entry()
        self.color_entry.set_max_length(7)
        self.color_entry.set_width_chars(8)
        self.color_entry.set_placeholder_text("#rrggbb")
        self.color_entry.set_valign(Gtk.Align.CENTER)
        self.color_entry.set_tooltip_text("输入 #RRGGBB 后回车确认")
        self.color_entry.connect("activate", self._on_color_entry_activate)
        focus_ctl = Gtk.EventControllerFocus()
        focus_ctl.connect("leave", self._on_color_entry_leave)
        self.color_entry.add_controller(focus_ctl)

        self.color_dialog = Gtk.ColorDialog()
        self.color_dialog.set_title("选择灯效颜色")
        self.color_dialog.set_with_alpha(False)
        self.color_btn = Gtk.ColorDialogButton.new(self.color_dialog)
        self.color_btn.set_valign(Gtk.Align.CENTER)
        self.color_btn.set_tooltip_text("打开颜色选择器")
        self.color_btn.set_rgba(_rgba(self._color))
        self.color_btn.connect("notify::rgba", self._on_color_button_changed)

        chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        chips.set_spacing(5)
        chips.set_valign(Gtk.Align.CENTER)
        for css_name, label, hexvalue in PALETTE:
            chip = Gtk.Button()
            chip.add_css_class("color-chip")
            chip.add_css_class(f"chip-{css_name}")
            chip.set_valign(Gtk.Align.CENTER)
            chip.set_tooltip_text(f"{label} {hexvalue}")
            chip.connect("clicked", self._on_chip_clicked, vgn.parse_color(hexvalue))
            chips.append(chip)
            self._chips.append(chip)

        suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        suffix.set_valign(Gtk.Align.CENTER)
        suffix.append(chips)
        suffix.append(self.color_entry)
        suffix.append(self.color_btn)
        self.color_row.add_suffix(suffix)
        group.add(self.color_row)

        brightness_adj = Gtk.Adjustment(
            value=4, lower=0, upper=4, step_increment=1, page_increment=1, page_size=0
        )
        self.brightness_row = Adw.SpinRow.new(brightness_adj, 1, 0)
        self.brightness_row.set_title("亮度")
        self.brightness_row.set_subtitle("0 最暗 · 4 最亮")
        self.brightness_row.connect("notify::value", self._on_brightness_changed)
        group.add(self.brightness_row)

        speed_adj = Gtk.Adjustment(
            value=3, lower=1, upper=5, step_increment=1, page_increment=1, page_size=0
        )
        self.speed_row = Adw.SpinRow.new(speed_adj, 1, 0)
        self.speed_row.set_title("速度")
        self.speed_row.set_subtitle("1 最慢 · 5 最快")
        group.add(self.speed_row)

        self.rainbow_row = Adw.SwitchRow()
        self.rainbow_row.set_title("彩虹 / 随机色循环")
        self.rainbow_row.set_subtitle("部分灯效支持在颜色间随机变化")
        group.add(self.rainbow_row)

        self.direction_row = Adw.ComboRow()
        self.direction_row.set_title("方向")
        self.direction_row.set_model(Gtk.StringList.new(["左 → 右", "右 → 左"]))
        self.direction_row.set_selected(0)
        group.add(self.direction_row)

        self.profile_row = Adw.ComboRow()
        self.profile_row.set_title("板载配置")
        self.profile_row.set_subtitle("应用时会切换到该配置，并写入键盘")
        self.profile_row.set_model(Gtk.StringList.new(["配置 1", "配置 2", "配置 3"]))
        self.profile_row.set_selected(0)
        group.add(self.profile_row)

        return group

    def _build_status_group(self) -> Gtk.Widget:
        group = self._group("键盘状态", "从键盘读回的状态")

        self.device_row = Adw.ActionRow()
        self.device_row.set_title("VGN N75 RGB")
        self.device_row.set_subtitle("正在检测…")
        self.device_row.set_subtitle_selectable(True)
        self.device_row.set_activatable(False)
        self.device_row.add_prefix(Gtk.Image.new_from_icon_name("input-keyboard-symbolic"))
        group.add(self.device_row)

        def add_row(key: str, title: str) -> None:
            row = Adw.ActionRow()
            row.set_title(title)
            row.set_activatable(False)
            value = Gtk.Label(label="—")
            value.set_xalign(1.0)
            value.set_valign(Gtk.Align.CENTER)
            value.add_css_class("dim-label")
            row.add_suffix(value)
            self._status_labels[key] = value
            group.add(row)

        add_row("mode", "模式")
        add_row("color", "颜色")
        add_row("power", "亮度 / 速度")
        add_row("motion", "方向 / 彩虹")
        add_row("profile", "配置")
        return group

    def _build_tips_group(self) -> Gtk.Widget:
        group = self._group("提示")
        tip_box = Gtk.Box()
        tip_box.add_css_class("card")
        label = Gtk.Label()
        label.set_wrap(True)
        label.set_xalign(0.0)
        label.set_justify(Gtk.Justification.LEFT)
        label.set_margin_top(12)
        label.set_margin_bottom(12)
        label.set_margin_start(12)
        label.set_margin_end(12)
        label.set_text(
            "• 灯效写入键盘的板载配置，拔掉重连也会保留。\n"
            "• 蓝牙模式下一般无法控制灯效，请用 USB 有线连接。\n"
            "• “关灯”会把当前配置设成关闭。\n"
            "• 提示无权限时：重新插拔键盘，或安装项目里的 99-vgn-n75.rules。"
        )
        tip_box.append(label)
        group.add(tip_box)
        return group

    def _build_log_group(self) -> Gtk.Widget:
        group = self._group("日志")
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.add_css_class("log-view")
        self.log_view.set_top_margin(8)
        self.log_view.set_bottom_margin(8)
        self.log_view.set_left_margin(10)
        self.log_view.set_right_margin(10)
        self._log_buffer = self.log_view.get_buffer()
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(160)
        scrolled.set_child(self.log_view)
        scrolled.add_css_class("card")
        scrolled.set_overflow(Gtk.Overflow.HIDDEN)
        group.add(scrolled)
        return group

    # ---------- 动作 / 菜单 ----------

    def _add_actions(self) -> None:
        handlers = {
            "refresh": self._on_refresh_action,
            "backup": self._on_backup_action,
            "restore": self._on_restore_action,
            "self-test": self._on_self_test_action,
            "about": self._on_about_action,
        }
        for name, callback in handlers.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

    def _on_refresh_action(self, *_):
        self.refresh()

    # ---------- 后台任务 ----------

    def _run_bg(self, label: str, fn, on_ok) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_controls_busy(True)

        def worker():
            result = None
            error = None
            error_trace = None
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                error = exc
                error_trace = traceback.format_exc()
            GLib.idle_add(self._finish_bg, label, on_ok, result, error, error_trace)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_bg(self, label, on_ok, result, error, error_trace=None):
        self._busy = False
        self._set_controls_busy(False)
        if error is not None:
            self._report_error(label, error, error_trace)
        else:
            try:
                on_ok(result)
            except Exception as exc:  # noqa: BLE001
                self._report_error(label, exc, traceback.format_exc())
        return False

    def _set_controls_busy(self, busy: bool) -> None:
        self._apply_btn.set_sensitive(not busy)
        self._off_btn.set_sensitive(not busy)
        self._refresh_btn.set_sensitive(not busy)

    def _report_error(self, label: str, exc: BaseException, error_trace: str | None = None) -> None:
        if isinstance(exc, (OSError, TimeoutError, ValueError)):
            message = str(exc)
        else:
            message = f"{type(exc).__name__}: {exc}"
            if error_trace:
                self._log(error_trace.rstrip())
        self._log(f"{label}失败：{message}")
        self._toast(f"{label}失败")
        if _is_permission_error(exc):
            self._set_banner("没有 hidraw 控制权限 —— 请重新插拔键盘，或安装 99-vgn-n75.rules")
        elif isinstance(exc, TimeoutError) or "超时" in message:
            self._set_banner("键盘没有应答 —— 请重新插拔键盘后再试")
        elif "未找到" in message or "未检测到" in message:
            self._set_banner("未检测到 VGN N75 RGB —— 请确认键盘以 USB 有线连接")

    def _set_banner(self, text: str | None) -> None:
        if text:
            self._banner.set_title(text)
            self._banner.set_revealed(True)
        else:
            self._banner.set_revealed(False)

    def _toast(self, text: str) -> None:
        toast = Adw.Toast.new(text)
        toast.set_timeout(2)
        self._toast_overlay.add_toast(toast)

    def _log(self, message: str) -> None:
        if not hasattr(self, "_log_buffer"):
            return
        stamp = time.strftime("%H:%M:%S")
        buf = self._log_buffer
        if buf.get_line_count() > 200:
            buf.delete(buf.get_start_iter(), buf.get_iter_at_line(100))
        buf.insert(buf.get_end_iter(), f"[{stamp}] {message}\n")
        GLib.idle_add(self._scroll_log_to_end)

    def _scroll_log_to_end(self):
        adjustment = self.log_view.get_vadjustment()
        if adjustment is not None:
            bottom = adjustment.get_upper() - adjustment.get_page_size()
            adjustment.set_value(max(adjustment.get_lower(), bottom))
        return False

    # ---------- 检测与读取 ----------

    def refresh(self) -> None:
        if self._busy:
            return
        self._log("正在检测设备并读取灯效…")
        self._run_bg("读取", lambda: _probe_device(True), self._on_probed)

    def _on_probed(self, info: dict) -> None:
        devices = info["devices"]
        path = info["path"]
        error = info["error"]
        status = info["status"]
        if not devices:
            self.device_row.set_subtitle("未检测到 320f:5055 —— 请用 USB 有线模式连接键盘")
            self._set_banner("未检测到 VGN N75 RGB —— 请确认键盘以 USB 有线连接")
            self._log("未检测到 VGN N75 RGB（320f:5055）")
            return
        if error is not None:
            first = str(error).splitlines()[0] if str(error) else type(error).__name__
            self.device_row.set_subtitle(f"{path or '设备'} · 无法控制：{first}")
            if _is_permission_error(error):
                self._set_banner("没有 hidraw 控制权限 —— 请重新插拔键盘，或安装 99-vgn-n75.rules")
            elif isinstance(error, TimeoutError) or "超时" in str(error):
                self._set_banner("键盘没有应答 —— 请重新插拔键盘后再试")
            elif "未找到" in str(error) or "未检测到" in str(error):
                self._set_banner("未找到灯效控制接口（Usage Page 0xFF1C / Report ID 0x04）—— 请确认键盘以 USB 有线连接")
            else:
                self._set_banner(f"读取失败：{first}")
            self._log(f"设备检测/读取失败：{error}")
            return
        self.device_row.set_subtitle(f"{path}  ·  可读写")
        self._set_banner(None)
        if status is not None:
            self._load_status(status)
            self._log(f"已读取：{_summary(status)}")

    # ---------- 表单 ----------

    def _set_mode(self, mode: str) -> None:
        if mode not in self._mode_buttons:
            return
        self._selected_mode = mode
        self._syncing = True
        try:
            for name, button in self._mode_buttons.items():
                button.set_active(name == mode)
        finally:
            self._syncing = False
        self._update_sensitivity()

    def _on_mode_toggled(self, button: Gtk.ToggleButton, mode: str) -> None:
        if self._syncing:
            return
        if button.get_active():
            self._selected_mode = mode
            self._syncing = True
            try:
                for name, other in self._mode_buttons.items():
                    if name != mode:
                        other.set_active(False)
                if mode != "off" and int(round(self.brightness_row.get_value())) == 0:
                    self.brightness_row.set_value(self._last_brightness)
            finally:
                self._syncing = False
            self._update_sensitivity()
        elif self._selected_mode == mode:
            # 保持始终选中一个模式
            self._syncing = True
            try:
                button.set_active(True)
            finally:
                self._syncing = False

    def _update_sensitivity(self) -> None:
        mode = self._selected_mode
        if mode not in vgn.MODES:
            return
        _, _, _, has_color, has_random = vgn.MODES[mode]
        is_off = mode == "off"
        has_motion = mode not in ("off", "static", "custom")
        color_ok = has_color and not is_off
        self.color_row.set_sensitive(color_ok)
        self.color_entry.set_sensitive(color_ok)
        self.color_btn.set_sensitive(color_ok)
        for chip in self._chips:
            chip.set_sensitive(color_ok)
        self.brightness_row.set_sensitive(not is_off)
        self.speed_row.set_sensitive(has_motion)
        self.direction_row.set_sensitive(has_motion)
        self.rainbow_row.set_sensitive(has_random and not is_off)

    def _load_status(self, status: dict) -> None:
        mode = status.get("mode", "static")
        self._syncing = True
        try:
            if int(status.get("brightness", 0)) > 0:
                self._last_brightness = int(status["brightness"])
            try:
                rgb = vgn.parse_color(str(status.get("color", "#ff0000")))
            except ValueError:
                rgb = self._color
            self._color = rgb
            hexcolor = _hex(rgb)
            self.color_btn.set_rgba(_rgba(rgb))
            self.color_entry.set_text(hexcolor)
            self.brightness_row.set_value(int(status.get("brightness", 0)))
            self.speed_row.set_value(int(status.get("speed", 3)))
            self.direction_row.set_selected(1 if status.get("direction") == "rtl" else 0)
            self.rainbow_row.set_active(bool(status.get("rainbow", False)))
            profile = int(status.get("profile", 0))
            self.profile_row.set_selected(profile if 0 <= profile <= 2 else 0)
        finally:
            self._syncing = False
        if mode in self._mode_buttons:
            self._set_mode(mode)
        else:
            self._update_sensitivity()
        self._update_status_view(status)

    def _update_status_view(self, status: dict) -> None:
        mode = str(status.get("mode", "?"))
        label = MODE_LABELS.get(mode, mode)
        mode_text = f"{label}（{mode}）" if mode in MODE_LABELS else f"未知（{mode}）"
        self._status_labels["mode"].set_text(mode_text)
        hexcolor = str(status.get("color", "—"))
        try:
            rgb = vgn.parse_color(hexcolor)
            hexcolor = _hex(rgb)
            self._status_labels["color"].set_markup(
                f'<span foreground="{hexcolor}">●</span>  {hexcolor}'
            )
        except ValueError:
            self._status_labels["color"].set_text(hexcolor)
        self._status_labels["power"].set_text(
            f"亮度 {status.get('brightness', 0)}/4 · 速度 {status.get('speed', 0)}/5"
        )
        direction = "左 → 右" if status.get("direction") == "ltr" else "右 → 左"
        self._status_labels["motion"].set_text(
            f"{direction} · 彩虹{'开' if status.get('rainbow') else '关'}"
        )
        self._status_labels["profile"].set_text(f"配置 {int(status.get('profile', 0)) + 1}")

    # ---------- 颜色 ----------

    def _set_color(self, rgb, update_entry: bool = True) -> None:
        rgb = tuple(int(max(0, min(255, c))) for c in rgb)
        self._color = rgb
        self._syncing = True
        try:
            self.color_btn.set_rgba(_rgba(rgb))
        finally:
            self._syncing = False
        hexcolor = _hex(rgb)
        if update_entry:
            self.color_entry.set_text(hexcolor)

    def _on_color_button_changed(self, button: Gtk.ColorDialogButton, *_pspec) -> None:
        if self._syncing:
            return
        rgba = button.get_rgba()
        self._set_color((round(rgba.red * 255), round(rgba.green * 255), round(rgba.blue * 255)))

    def _on_chip_clicked(self, _button: Gtk.Button, rgb) -> None:
        self._set_color(rgb)

    def _on_color_entry_activate(self, _entry: Gtk.Entry) -> None:
        self._commit_color_entry(show_error=True)

    def _on_color_entry_leave(self, _controller) -> None:
        if self.color_entry.get_text().strip() != _hex(self._color):
            self._commit_color_entry(show_error=False)

    def _commit_color_entry(self, show_error: bool = True) -> bool:
        text = self.color_entry.get_text().strip()
        if not text:
            self.color_entry.set_text(_hex(self._color))
            return True
        try:
            rgb = vgn.parse_color(text)
        except ValueError as exc:
            if show_error:
                self._log(str(exc))
                self._toast("颜色格式应为 #RRGGBB")
            self.color_entry.set_text(_hex(self._color))
            return False
        if tuple(rgb) != self._color:
            self._set_color(rgb)
        else:
            self.color_entry.set_text(_hex(tuple(rgb)))
        return True

    def _on_brightness_changed(self, row: Adw.SpinRow, *_pspec) -> None:
        if self._syncing:
            return
        value = int(round(row.get_value()))
        if value > 0:
            self._last_brightness = value

    # ---------- 应用 / 关灯 ----------

    def apply_settings(self) -> None:
        if self._busy:
            return
        if self._selected_mode not in vgn.MODES:
            self._toast("请先选择灯效模式")
            return
        if not self._commit_color_entry():
            return
        mode = self._selected_mode
        color = self._color
        brightness = int(round(self.brightness_row.get_value()))
        speed = int(round(self.speed_row.get_value()))
        direction = "rtl" if self.direction_row.get_selected() == 1 else "ltr"
        rainbow = bool(self.rainbow_row.get_active())
        profile = int(self.profile_row.get_selected())

        def task():
            def op(kb):
                kb.apply_lighting(
                    mode=mode,
                    color=color,
                    brightness=brightness,
                    speed=speed,
                    direction=direction,
                    rainbow=rainbow,
                    profile=profile,
                )
                return kb.read_status()

            return _with_keyboard(op)

        self._log(f"正在应用：{MODE_LABELS.get(mode, mode)} …")
        self._run_bg("应用灯效", task, self._on_applied)

    def _on_applied(self, status: dict) -> None:
        self._load_status(status)
        self._log(f"已应用：{_summary(status)}")
        self._toast("已应用灯效")

    def turn_off(self) -> None:
        if self._busy:
            return
        profile = int(self.profile_row.get_selected())

        def task():
            def op(kb):
                kb.apply_lighting(
                    mode="off",
                    color=(0, 0, 0),
                    brightness=0,
                    speed=3,
                    direction="ltr",
                    rainbow=False,
                    profile=profile,
                )
                return kb.read_status()

            return _with_keyboard(op)

        self._log("正在关灯…")
        self._run_bg("关灯", task, self._on_turned_off)

    def _on_turned_off(self, status: dict) -> None:
        self._load_status(status)
        self._log("已关灯")
        self._toast("已关灯")

    # ---------- 备份 / 恢复 / 自测 / 关于 ----------

    def _attach_json_filter(self, dialog: Gtk.FileDialog) -> None:
        json_filter = Gtk.FileFilter()
        json_filter.set_name("JSON 文件 (*.json)")
        json_filter.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(json_filter)

    def _on_backup_action(self, *_):
        if self._busy:
            return

        def task():
            return _with_keyboard(lambda kb: kb.read_status())

        self._run_bg("读取当前设置", task, self._open_backup_dialog)

    def _open_backup_dialog(self, status: dict) -> None:
        self._pending_backup = status
        dialog = Gtk.FileDialog()
        dialog.set_title("保存灯效设置")
        dialog.set_modal(True)
        dialog.set_initial_name(time.strftime("vgn-n75-灯效-%Y%m%d-%H%M%S.json"))
        self._attach_json_filter(dialog)
        dialog.save(self, None, self._on_backup_chosen)

    def _on_backup_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            self._pending_backup = None
            return
        status = self._pending_backup
        self._pending_backup = None
        if gfile is None or status is None:
            return
        try:
            payload = json.dumps(status, ensure_ascii=False, indent=2).encode("utf-8")
            gfile.replace_contents(payload, None, False, Gio.FileCreateFlags.NONE, None)
        except GLib.Error as exc:
            self._log(f"备份失败：{exc.message}")
            self._toast("备份失败")
            return
        self._log(f"已备份当前灯效到 {gfile.get_path() or gfile.get_uri()}")
        self._toast("已备份")

    def _on_restore_action(self, *_):
        if self._busy:
            return
        dialog = Gtk.FileDialog()
        dialog.set_title("选择灯效备份文件")
        dialog.set_modal(True)
        self._attach_json_filter(dialog)
        dialog.open(self, None, self._on_restore_chosen)

    def _on_restore_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        if gfile is None:
            return
        source = gfile.get_path() or gfile.get_uri()
        try:
            _ok, contents, _etag = gfile.load_contents(None)
            params = _normalize_restore_state(json.loads(contents.decode("utf-8")))
        except (GLib.Error, OSError, UnicodeDecodeError, ValueError) as exc:
            self._log(f"备份文件无法使用（{source}）：{exc}")
            self._toast("备份文件无效")
            return

        def task():
            def op(kb):
                kb.apply_lighting(**params)
                return kb.read_status()

            return _with_keyboard(op)

        self._log(f"正在从 {source} 恢复…")
        self._run_bg("恢复设置", task, self._on_restored)

    def _on_restored(self, status: dict) -> None:
        self._load_status(status)
        self._log(f"已恢复：{_summary(status)}")
        self._toast("已恢复设置")

    def _on_self_test_action(self, *_):
        if self._busy:
            return

        def task():
            out = io.StringIO()
            with redirect_stdout(out):
                vgn.self_test()
            return out.getvalue().strip()

        self._run_bg("离线自测", task, self._on_self_tested)

    def _on_self_tested(self, output: str) -> None:
        if output:
            self._log(output)
        self._toast("协议自测通过")

    def _on_about_action(self, *_):
        about = Adw.AboutDialog()
        about.set_application_name(APP_NAME)
        about.set_application_icon("vgn-n75")
        about.set_version("1.0")
        about.set_comments("VGN N75 RGB (320f:5055) 键盘灯效的 Linux 图形控制界面。")
        about.set_developers(["鲸鲸"])
        about.set_copyright("© 2026 青禾")
        about.present(self)


class N75App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.set_accels_for_action("win.refresh", ["F5", "<Control>r"])
        Gtk.Window.set_default_icon_name("vgn-n75")
        display = Gdk.Display.get_default()
        if display is not None:
            provider = Gtk.CssProvider()
            provider.load_from_data(_build_css().encode("utf-8"))
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self):
        window = self.get_active_window()
        if window is None:
            window = N75Window(self)
        window.present()


def main() -> int:
    return N75App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
