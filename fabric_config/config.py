from fabric.audio.service import Audio
from fabric.bluetooth.service import BluetoothClient
import gi

from fabric_config.services.audio_devices import AudioDevices
from fabric_config.services.batteries import Batteries
from fabric_config.services.brightness import Brightness
from fabric_config.services.caffeine import Caffeine
from fabric_config.services.cava import Cava
from fabric_config.services.displays import Displays
from fabric_config.services.clipboard_history import ClipboardHistory
from fabric_config.services.hyprsunset import Hyprsunset
from fabric_config.services.keyboard import Keyboard
from fabric_config.services.low_power import LowPower
from fabric_config.services.mpris_v2 import MprisPlayerManager
from fabric_config.services.notifications import NotificationCenter
from fabric_config.services.power_profiles import PowerProfiles
from fabric_config.services.privacy import Privacy
from fabric_config.services.screen_record import ScreenRecorder
from fabric_config.services.system_health import SystemHealth
from fabric_config.services.system_stats import SystemStats
from fabric_config.services.theme import ThemeService
from fabric_config.services.wallpaper_accent import WallpaperAccent
from fabric_config.services.wallpaper_slideshow import WallpaperSlideshow
from fabric_config.services.window_previews import WindowPreviews
from fabric_config.utils.process import run_command_async

gi.require_version("AstalNetwork", "0.1")
from gi.repository import AstalNetwork as Network  # noqa: E402
from gi.repository import GLib  # noqa: E402

# Services
clipboard_history = ClipboardHistory()
mprisplayer = MprisPlayerManager()
bluetooth_client = BluetoothClient()
audio = Audio()
# outputs/inputs to switch between (speakers, headphones, HDMI, ...)
audio_devices = AudioDevices()
sc = ScreenRecorder()
brightness = Brightness()
network = Network.get_default()
theme = ThemeService()
# night light (hyprsunset)
hyprsunset = Hyprsunset()
cava = Cava()  # audio levels, shared by whoever draws them
wallpaper_accent = WallpaperAccent()
# the notification server and its history (the notification center)
notifications = NotificationCenter()
# live window previews for the dock and overview; capture starts on first use
window_previews = WindowPreviews()
# keeps the screen awake (a logind idle lock)
caffeine = Caffeine()
# power-profiles-daemon; `available` is False without it
power_profiles = PowerProfiles()
# power-saver profile or on battery: background animation and polling ease off
low_power = LowPower(power_profiles)
# CPU/GPU/memory/network load and sensors, sampled each second
system_stats = SystemStats(low_power)
# failed units, stale pins, a full /nix/store, a pending reboot
system_health = SystemHealth()
# the PC's battery (if any) and peripherals' batteries, kept apart
batteries = Batteries()
# keyboard layout and Caps Lock
keyboard = Keyboard()
# outputs: mode, scale, VRR, mirroring (quick settings' display panel)
displays = Displays()
# apps using the microphone or camera, or sharing the screen (PipeWire)
privacy = Privacy()
# a new wallpaper every so often (off until switched on in the picker)
wallpaper_slideshow = WallpaperSlideshow()


# the whole theme's accent follows the wallpaper, tuned for light or dark
def _apply_theme_accent(*_):
    wallpaper_accent.apply_to_theme(theme.is_light)


wallpaper_accent.connect("changed", _apply_theme_accent)
theme.connect("notify::is-light", _apply_theme_accent)


# Cvc misses a default-device change that arrives before the device itself
# (typical when Bluetooth headphones connect): it can't resolve the name yet,
# records it as handled anyway and never retries, leaving `audio.speaker` on
# the old sink. Whenever devices come or go, ask the server and catch up.
_default_sync_source: int | None = None


def _sync_default_audio_streams():
    global _default_sync_source
    _default_sync_source = None
    for kind, cmd, streams in (
        ("speaker", "get-default-sink", lambda: audio.speakers),
        ("microphone", "get-default-source", lambda: audio.microphones),
    ):

        def on_done(ok: bool, stdout: str, _err: str, kind=kind, streams=streams):
            current = getattr(audio, kind)
            name = stdout.strip()
            if not ok or not name or (current and current.name == name):
                return
            for stream in streams():
                if stream.name == name:
                    audio.on_default_stream_changed(stream.id, kind)
                    return

        run_command_async(["pactl", cmd], on_done)
    return False


def _queue_default_audio_sync(*_):
    global _default_sync_source
    if _default_sync_source is None:
        _default_sync_source = GLib.timeout_add(300, _sync_default_audio_streams)


audio.connect("notify::speakers", _queue_default_audio_sync)
audio.connect("notify::microphones", _queue_default_audio_sync)

bluetooth_icons_names = {
    "bluetooth": "bluetooth-active-symbolic",
    "bluetooth-off": "bluetooth-disabled-symbolic",
}


audio_icons_names = {
    "mute": "audio-volume-muted-symbolic",
    "off": "audio-volume-muted-symbolic",
    "low": "audio-volume-low-symbolic",
    "medium": "audio-volume-medium-symbolic",
    "high": "audio-volume-high-symbolic",
}


def audio_icon_name(speaker) -> str:
    """Volume icon for a fabric audio stream (e.g. `audio.speaker`)."""
    if speaker is None:
        return audio_icons_names["off"]
    volume = round(speaker.volume)
    if speaker.muted or volume <= 0:
        return audio_icons_names["mute"]
    if volume >= 66:
        return audio_icons_names["high"]
    if volume >= 33:
        return audio_icons_names["medium"]
    return audio_icons_names["low"]
