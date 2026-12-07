from .win32_driver import (
    Win32Driver,
    WindowInfo,
    enable_dpi_awareness,
    get_permission_status,
    has_accessibility_permission,
    has_screen_capture_permission,
    is_admin,
    open_privacy_settings,
    request_accessibility_permission,
    request_screen_capture_permission,
)
from .calibration import CalibrationConfig, CalibrationWizard
from .vision import ScreenVision, FrameObservation, GamePhase
from .bot_controller import AuctionBotController, BotConfig, BotSnapshot, ROOM_DEFAULT_BID_CAPS

PlatformDriver = Win32Driver

__all__ = [
    "Win32Driver",
    "PlatformDriver",
    "WindowInfo",
    "enable_dpi_awareness",
    "is_admin",
    "has_accessibility_permission",
    "has_screen_capture_permission",
    "request_accessibility_permission",
    "request_screen_capture_permission",
    "open_privacy_settings",
    "get_permission_status",
    "CalibrationConfig",
    "CalibrationWizard",
    "ScreenVision",
    "FrameObservation",
    "GamePhase",
    "AuctionBotController",
    "BotConfig",
    "BotSnapshot",
    "ROOM_DEFAULT_BID_CAPS",
]
