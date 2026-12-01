"""
Device batteries in the bar: a button, shown while any peripheral (controller,
mouse, keyboard, headset) reports a battery, with the lowest one's level, and
a dropdown listing them all. The PC's own battery stays in BatteryIndicator.
"""

from fabric.widgets.box import Box
from fabric.widgets.button import Button
from fabric.widgets.image import Image
from fabric.widgets.label import Label
from gi.repository import Gtk

import fabric_config.config as config
from fabric_config.services.batteries import DeviceBattery
from fabric_config.widgets.popup_window_v2 import PopupWindow

LOW = 20
CRITICAL = 10


def _level_class(device: DeviceBattery) -> str:
    if device.charging:
        return "charging"
    if device.percent <= CRITICAL:
        return "critical"
    if device.percent <= LOW:
        return "low"
    return "normal"


def _percent_text(device: DeviceBattery) -> str:
    return f"~{device.percent}%" if device.approximate else f"{device.percent}%"


def _detail(device: DeviceBattery) -> str:
    parts = ["Bluetooth" if device.source == "bluetooth" else "Wired / receiver"]
    if device.charging is True:
        parts.append("Full" if device.percent >= 100 else "Charging")
    if device.approximate:
        parts.append("Approximate")
    return " · ".join(parts)


class DeviceBatteryRow(Box):
    def __init__(self, device: DeviceBattery, **kwargs):
        super().__init__(
            name="device-battery",
            style_classes=[_level_class(device)],
            spacing=10,
            **kwargs,
        )
        level = Gtk.LevelBar(min_value=0, max_value=100, value=device.percent)
        level.set_hexpand(True)
        level.set_valign(Gtk.Align.CENTER)
        # no GTK low/high offsets: the row's class picks the colour
        for offset in ("low", "high", "full"):
            level.remove_offset_value(offset)
        self.children = [
            Image(icon_name=device.icon, icon_size=22, v_align="center"),
            Box(
                orientation="v",
                spacing=4,
                h_expand=True,
                children=[
                    Box(
                        spacing=8,
                        children=[
                            Label(
                                device.name,
                                name="device-battery-name",
                                h_align="start",
                                h_expand=True,
                                ellipsization="end",
                            ),
                            Label(
                                _percent_text(device),
                                name="device-battery-percent",
                                style_classes=["tnum"],
                                h_align="end",
                            ),
                        ],
                    ),
                    level,
                    Label(
                        _detail(device),
                        name="device-battery-detail",
                        h_align="start",
                    ),
                ],
            ),
        ]


class DeviceBatteriesPanel(Box):
    def __init__(self, **kwargs):
        super().__init__(
            name="device-batteries-panel", orientation="v", spacing=10, **kwargs
        )
        self.summary = Label("", name="device-batteries-summary", h_align="start")
        self.rows = Box(orientation="v", spacing=8)
        self.children = [
            Box(
                orientation="v",
                children=[
                    Label("Devices", name="device-batteries-title", h_align="start"),
                    self.summary,
                ],
            ),
            self.rows,
        ]
        config.batteries.connect("changed", lambda *_: self.update())
        self.update()

    def update(self):
        for child in self.rows.get_children():
            child.destroy()
        devices = config.batteries.devices
        count = len(devices)
        low = sum(1 for d in devices if d.percent <= LOW and not d.charging)
        summary = f"{count} device{'s' if count != 1 else ''}"
        if low:
            summary += f", {low} low"
        self.summary.set_label(summary if count else "No devices with a battery")
        for device in devices:
            self.rows.add(DeviceBatteryRow(device))
        self.rows.show_all()


DeviceBatteriesPopup = PopupWindow(
    transition_duration=350,
    anchor="top-right",
    transition_type="slide-down",
    child=DeviceBatteriesPanel(),
    enable_inhibitor=True,
)


class DeviceBatteriesButton(Button):
    """Shown only while a device reports a battery."""

    def __init__(self, **kwargs):
        super().__init__(
            name="device-batteries-button",
            style_classes=["button-basic", "button-basic-props", "button-border"],
            on_clicked=lambda *_: self._toggle_popup(),
            **kwargs,
        )
        self.icon = Image(icon_name="battery-symbolic", icon_size=18)
        self.percent = Label("", style_classes=["tnum"])
        self.count = Label("", name="device-batteries-count")
        content = Box(spacing=4, children=[self.icon, self.percent, self.count])
        content.show_all()
        self.add(content)
        self.set_no_show_all(True)
        config.batteries.connect("changed", lambda *_: self.update())
        self.update()

    def update(self):
        devices = config.batteries.devices
        self.set_visible(bool(devices))
        if not devices:
            if DeviceBatteriesPopup.popup_visible:
                DeviceBatteriesPopup.toggle_popup()
            return
        # the lowest one is the one to watch (devices are sorted lowest first)
        lowest = devices[0]
        self.icon.set_from_icon_name(lowest.icon, 18)
        self.percent.set_label(_percent_text(lowest))
        self.count.set_label(f"+{len(devices) - 1}" if len(devices) > 1 else "")
        self.count.set_visible(len(devices) > 1)
        for cls in ("normal", "low", "critical", "charging"):
            self.get_style_context().remove_class(cls)
        self.get_style_context().add_class(_level_class(lowest))
        self.set_tooltip_text(
            "\n".join(f"{d.name}: {_percent_text(d)}" for d in devices)
        )

    def _toggle_popup(self):
        if not DeviceBatteriesPopup.popup_visible:
            config.batteries.refresh()
            DeviceBatteriesPopup.place_under(self)
        DeviceBatteriesPopup.toggle_popup()
