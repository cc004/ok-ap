"""Optional local-time cutoff shared by the desktop and headless launchers."""

from datetime import datetime
from pathlib import Path

import psutil
import win32process
from ok import ConfigOption
from ok.util.logger import get_std_logger

logger = get_std_logger(__name__)

ENABLED = "启用每日退出"
HOUR = "小时"
MINUTE = "分钟"

daily_exit_options = ConfigOption(
    "定时退出",
    {ENABLED: False, HOUR: 3, MINUTE: 55},
    description="按系统时间停止所有任务并退出 ok-ap。直接关闭当前游戏进程或专用云游戏窗口，暂停时也生效。",
    config_type={
        ENABLED: {"sub_configs": {True: [HOUR, MINUTE]}},
        HOUR: {"min": 0, "max": 23},
        MINUTE: {"min": 0, "max": 59},
    },
)


def wait_for_daily_exit(settings, exit_event) -> bool:
    """Observe minute boundaries independently of task pauses. Never replay a missed cutoff."""
    previous = datetime.now()
    while not exit_event.wait(60 - previous.second):
        now = datetime.now()
        if (
            previous < now.replace(second=0, microsecond=0)
            and settings.get(ENABLED) is True
            and (now.hour, now.minute) == (settings.get(HOUR), settings.get(MINUTE))
        ):
            return True
        previous = now
    return False


def terminate_local_game(window, game_exes):
    """Target only the tracked HWND owner, even when multiple clients share an executable."""
    if not window or not window.hwnd or not window.exe_full_path:
        return
    hwnd = window.hwnd
    path = Path(window.exe_full_path)
    if path.name.casefold() not in {name.casefold() for name in game_exes}:
        return
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    game = psutil.Process(pid)
    if Path(game.exe()) != path or window.hwnd != hwnd or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        logger.warning("Skipping scheduled game close because the selected window changed")
        return
    game.terminate()
