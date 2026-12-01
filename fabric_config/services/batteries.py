"""
Batteries: the PC's own (a laptop's) kept apart from devices' (controllers,
mice, keyboards, headsets).

Read from sysfs (`/sys/class/power_supply`), where the kernel marks a
peripheral's battery `scope=Device`; anything else of type Battery is the
PC's. psutil can't tell them apart, so a desktop with a wireless controller
plugged in looked like a laptop. Bluetooth devices' batteries come from
BlueZ's Battery1 (most never show up in sysfs); a Bluetooth HID battery that
does is listed once, from BlueZ.

sysfs is read on a thread: reading a HID battery's capacity can ask the
device over USB.
"""

import os
import re
import threading
from dataclasses import dataclass

from fabric.core.service import Service, Signal
from gi.repository import Gio, GLib
from loguru import logger

POWER_SUPPLY = "/sys/class/power_supply"
POLL_MS = 10_000

BLUEZ = "org.bluez"
BLUEZ_DEVICE = "org.bluez.Device1"
BLUEZ_BATTERY = "org.bluez.Battery1"

# devices that only report a level, not a percentage
CAPACITY_LEVELS = {"Full": 100, "High": 80, "Normal": 55, "Low": 20, "Critical": 5}

# BlueZ's Device1.Icon (freedesktop names) to symbolic icons
BLUEZ_ICONS = {
    "input-gaming": "input-gaming-symbolic",
    "input-mouse": "input-mouse-symbolic",
    "input-keyboard": "input-keyboard-symbolic",
    "input-tablet": "input-tablet-symbolic",
    "audio-headset": "audio-headset-symbolic",
    "audio-headphones": "audio-headphones-symbolic",
    "audio-card": "audio-speakers-symbolic",
    "phone": "phone-symbolic",
    "computer": "computer-symbolic",
}
# a guess from the name, for sysfs batteries (they don't say what they are)
NAME_ICONS = (
    (
        r"controller|gamepad|joy|xbox|dualsense|dualshock|gamesir|8bitdo",
        "input-gaming-symbolic",
    ),
    (r"mouse|mx master|trackball", "input-mouse-symbolic"),
    (r"trackpad|touchpad", "input-touchpad-symbolic"),
    (r"keyboard|keeb", "input-keyboard-symbolic"),
    (r"pen|stylus|tablet|wacom", "input-tablet-symbolic"),
    (r"headset|headphone|buds|airpods|earbud", "audio-headphones-symbolic"),
)
DEFAULT_ICON = "battery-symbolic"
MAC = re.compile(r"([0-9a-f]{2}(?::[0-9a-f]{2}){5})", re.IGNORECASE)


@dataclass(frozen=True)
class DeviceBattery:
    id: str
    name: str
    icon: str
    percent: int
    # None when the device doesn't say (BlueZ never does)
    charging: bool | None
    # only a level (Low, Normal, ...) was reported
    approximate: bool
    source: str  # "bluetooth" or "wired"


@dataclass(frozen=True)
class SystemBattery:
    percent: int
    # on AC: charging, full or held at a charge limit
    plugged: bool
    charging: bool
    # to empty while discharging, to full while charging; None if unknown
    seconds_left: int | None


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path: str) -> int | None:
    value = _read(path)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _icon_for_name(name: str) -> str:
    for pattern, icon in NAME_ICONS:
        if re.search(pattern, name, re.IGNORECASE):
            return icon
    return DEFAULT_ICON


def _scan_sysfs() -> tuple[list[dict], list[DeviceBattery]]:
    """System battery readings and device batteries found in sysfs."""
    system: list[dict] = []
    devices: list[DeviceBattery] = []
    try:
        names = sorted(os.listdir(POWER_SUPPLY))
    except OSError:
        return system, devices
    for name in names:
        base = os.path.join(POWER_SUPPLY, name)
        if _read(f"{base}/type") != "Battery":
            continue
        if _read(f"{base}/present") == "0":
            continue
        status = _read(f"{base}/status") or "Unknown"
        capacity = _read_int(f"{base}/capacity")
        approximate = False
        if capacity is None:
            level = _read(f"{base}/capacity_level")
            if level not in CAPACITY_LEVELS:
                continue
            capacity = CAPACITY_LEVELS[level]
            approximate = True
        capacity = max(0, min(100, capacity))

        if _read(f"{base}/scope") == "Device":
            model = _read(f"{base}/model_name") or ""
            maker = _read(f"{base}/manufacturer") or ""
            label = model or maker or name
            if maker and model and not model.lower().startswith(maker.lower()):
                label = f"{maker} {model}"
            charging = {"Charging": True, "Full": True, "Discharging": False}.get(
                status
            )
            devices.append(
                DeviceBattery(
                    id=name,
                    name=label,
                    icon=_icon_for_name(label),
                    percent=capacity,
                    charging=charging,
                    approximate=approximate,
                    source="wired",
                )
            )
            continue

        # energy_* (µWh, power in µW) or charge_* (µAh, current in µA)
        now = _read_int(f"{base}/energy_now")
        full = _read_int(f"{base}/energy_full")
        rate = _read_int(f"{base}/power_now")
        if now is None or full is None:
            now = _read_int(f"{base}/charge_now")
            full = _read_int(f"{base}/charge_full")
            rate = _read_int(f"{base}/current_now")
        system.append(
            {
                "capacity": capacity,
                "status": status,
                "now": now,
                "full": full,
                "rate": abs(rate) if rate else None,
            }
        )
    return system, devices


def _combine_system(readings: list[dict]) -> SystemBattery | None:
    """One battery from one or more (some laptops have two)."""
    if not readings:
        return None
    statuses = {r["status"] for r in readings}
    charging = "Charging" in statuses
    discharging = "Discharging" in statuses
    plugged = not discharging

    if all(r["now"] is not None and r["full"] for r in readings):
        now = sum(r["now"] for r in readings)
        full = sum(r["full"] for r in readings)
        percent = round(100 * now / full)
    else:
        now = full = None
        percent = round(sum(r["capacity"] for r in readings) / len(readings))

    seconds_left = None
    rates = [r["rate"] for r in readings if r["rate"]]
    if now is not None and full is not None and rates:
        rate = sum(rates)
        if discharging:
            seconds_left = int(3600 * now / rate)
        elif charging:
            seconds_left = int(3600 * max(full - now, 0) / rate)
    return SystemBattery(
        percent=max(0, min(100, percent)),
        plugged=plugged,
        charging=charging,
        seconds_left=seconds_left,
    )


class Batteries(Service):
    @Signal
    def changed(self) -> None: ...

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._system: SystemBattery | None = None
        self._sysfs_devices: list[DeviceBattery] = []
        self._bluez_devices: dict[str, DeviceBattery] = {}
        self._devices: list[DeviceBattery] = []
        self._scanning = False
        self._bus: Gio.DBusConnection | None = None

        # the first scan is synchronous so the bar starts with the right state
        self._apply_scan(*_scan_sysfs())
        GLib.timeout_add(POLL_MS, self._poll)
        Gio.bus_get(Gio.BusType.SYSTEM, None, self._on_bus)

    @property
    def system(self) -> SystemBattery | None:
        """The PC's own battery, or None on a desktop."""
        return self._system

    @property
    def devices(self) -> list[DeviceBattery]:
        """Peripherals' batteries, lowest first."""
        return self._devices

    def refresh(self):
        if self._scanning:
            return
        self._scanning = True

        def work():
            try:
                result = _scan_sysfs()
            except Exception:
                logger.exception("[Batteries] sysfs scan failed")
                result = None
            GLib.idle_add(self._on_scanned, result)

        threading.Thread(target=work, name="battery-scan", daemon=True).start()

    def _poll(self) -> bool:
        self.refresh()
        return True

    def _on_scanned(self, result) -> bool:
        self._scanning = False
        if result is not None:
            self._apply_scan(*result)
        return False

    def _apply_scan(self, system_readings: list[dict], devices: list[DeviceBattery]):
        system = _combine_system(system_readings)
        changed = system != self._system or devices != self._sysfs_devices
        self._system = system
        self._sysfs_devices = devices
        if changed:
            self._publish()

    def _publish(self):
        # a Bluetooth HID battery shows up in both: keep BlueZ's entry
        bluez_macs = {
            path.rsplit("/dev_", 1)[-1].replace("_", ":").lower()
            for path in self._bluez_devices
        }
        merged = [
            d
            for d in self._sysfs_devices
            if not (m := MAC.search(d.id)) or m.group(1).lower() not in bluez_macs
        ]
        merged += self._bluez_devices.values()
        merged.sort(key=lambda d: (d.percent, d.name.lower()))
        self._devices = merged
        self.changed()

    # BlueZ

    def _on_bus(self, _source, result: Gio.AsyncResult):
        try:
            self._bus = Gio.bus_get_finish(result)
        except GLib.Error as e:
            logger.info(f"[Batteries] no system bus: {e.message}")
            return
        bus = self._bus
        bus.signal_subscribe(
            BLUEZ,
            "org.freedesktop.DBus.ObjectManager",
            None,
            "/",
            None,
            Gio.DBusSignalFlags.NONE,
            lambda *_: self._load_bluez(),
        )
        bus.signal_subscribe(
            BLUEZ,
            "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            None,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_properties_changed,
        )
        self._load_bluez()

    def _on_properties_changed(self, _bus, _sender, path, _iface, _signal, params):
        interface = params.unpack()[0]
        if interface == BLUEZ_BATTERY or (
            interface == BLUEZ_DEVICE and path in self._bluez_devices
        ):
            self._load_bluez()

    def _load_bluez(self):
        if self._bus is None:
            return
        self._bus.call(
            BLUEZ,
            "/",
            "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects",
            None,
            GLib.VariantType("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_bluez_objects,
        )

    def _on_bluez_objects(self, bus: Gio.DBusConnection, result: Gio.AsyncResult):
        try:
            (objects,) = bus.call_finish(result).unpack()
        except GLib.Error as e:
            # no bluetoothd: no Bluetooth batteries
            if self._bluez_devices:
                self._bluez_devices = {}
                self._publish()
            logger.debug(f"[Batteries] BlueZ unavailable: {e.message}")
            return
        found: dict[str, DeviceBattery] = {}
        for path, interfaces in objects.items():
            battery = interfaces.get(BLUEZ_BATTERY)
            device = interfaces.get(BLUEZ_DEVICE)
            if battery is None or device is None or "Percentage" not in battery:
                continue
            if not device.get("Connected", False):
                continue
            name = device.get("Alias") or device.get("Name") or "Bluetooth device"
            icon = BLUEZ_ICONS.get(device.get("Icon", ""), "") or _icon_for_name(name)
            found[path] = DeviceBattery(
                id=path,
                name=name,
                icon=icon if icon != DEFAULT_ICON else "bluetooth-active-symbolic",
                percent=max(0, min(100, int(battery["Percentage"]))),
                charging=None,
                approximate=False,
                source="bluetooth",
            )
        if found != self._bluez_devices:
            self._bluez_devices = found
            self._publish()
