"""Invoke the installed transfer client's clipboard button through Windows UI Automation."""

import ctypes
from ctypes import wintypes
import subprocess
import sys
import time


CLIENT_EXE = 'FTC_Client_Main.exe'
WINDOW_TITLE_SUFFIX = '인터넷PC 자료전송'
BUTTON_NAME = '클립보드 보내기'
SW_SHOWNOACTIVATE = 4


def request_work_pc_link(clipboard_sequence: int) -> str:
    if sys.platform != 'win32' or not clipboard_sequence:
        return 'unavailable'
    try:
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', __file__, str(clipboard_sequence)],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=12,
        )
    except OSError:
        return 'unavailable'
    except subprocess.TimeoutExpired:
        return 'needs_attention'
    return {0: 'requested', 2: 'unavailable', 4: 'unavailable', 5: 'unavailable'}.get(
        result.returncode, 'needs_attention',
    )


def _client_window(ui, user):
    pids = {process.pid for process in ui.GetProcesses(detailedInfo=False)
            if process.exeName.casefold() == CLIENT_EXE.casefold()}
    if not pids:
        return None

    handles = []
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [enum_callback, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD

    @enum_callback
    def find_window(handle, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if pid.value in pids and ui.GetWindowText(handle).endswith(WINDOW_TITLE_SUFFIX):
            handles.append(handle)
        return True

    if user.EnumWindows(find_window, 0) and len(handles) == 1:
        return handles[0]
    return None


def _clipboard_button(ui, handle):
    window = ui.ControlFromHandle(handle)
    ribbon = window.PaneControl(AutomationId='ribbonControl', searchDepth=1)
    button = ribbon.ButtonControl(Name=BUTTON_NAME, searchDepth=4)
    if button.Exists(maxSearchSeconds=0) and button.IsEnabled and not button.IsOffscreen:
        return button, ribbon.NativeWindowHandle
    return None


def _show_client_window(ui, user, handle):
    if ui.IsWindowVisible(handle) and not ui.IsIconic(handle):
        return True

    # The ribbon exposes its buttons after the tray window is restored.
    user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindowAsync.restype = wintypes.BOOL
    if not user.ShowWindowAsync(handle, SW_SHOWNOACTIVATE):
        return False

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if ui.IsWindowVisible(handle) and not ui.IsIconic(handle):
            return True
        time.sleep(0.05)
    return False


def _button_point(user, button, ribbon_handle):
    # DevExpress draws the named button inside the ribbon's native window.
    bounds = button.BoundingRectangle
    if bounds.left < bounds.right and bounds.top < bounds.bottom:
        x, y = (bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2
        if ribbon_handle and user.WindowFromPoint(wintypes.POINT(x, y)) == ribbon_handle:
            return x, y
    return None


def _click_clipboard_button(ui, user, handle, button, ribbon_handle, clipboard_sequence):
    # The client's accessibility Invoke does not deliver clipboard data. Use
    # the same mouse input as the working ribbon interaction.
    flags = ui.SWP.SWP_NoMove | ui.SWP.SWP_NoSize | ui.SWP.SWP_NoActivate
    changed_topmost = False
    point = _button_point(user, button, ribbon_handle)
    try:
        if point is None:
            window = ui.ControlFromHandle(handle)
            was_topmost = window.IsTopmost()
            if not ui.SetWindowPos(handle, ui.SWP.HWND_Topmost, 0, 0, 0, 0, flags):
                return 2
            changed_topmost = not was_topmost
        deadline = time.monotonic() + 0.5
        while user.GetAsyncKeyState(1) & 0x8000:  # VK_LBUTTON
            if time.monotonic() >= deadline:
                return 5
            time.sleep(0.05)
        point = _button_point(user, button, ribbon_handle)
        if point is None:
            return 2

        original_cursor = ui.GetCursorPos()
        if user.GetClipboardSequenceNumber() != clipboard_sequence:
            return 4
        try:
            ui.Click(*point, waitTime=0.15)
        finally:
            if ui.GetCursorPos() == point:
                ui.SetCursorPos(*original_cursor)
        return 0
    finally:
        if changed_topmost:
            ui.SetWindowPos(handle, ui.SWP.HWND_NoTopmost, 0, 0, 0, 0, flags)


def _run(clipboard_sequence: int | None) -> int:
    import uiautomation as ui

    user = ctypes.WinDLL('user32')
    user.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    handle = _client_window(ui, user)
    if handle is None:
        return 2

    if clipboard_sequence is not None:
        if user.GetClipboardSequenceNumber() != clipboard_sequence:
            return 4
        if not _show_client_window(ui, user, handle):
            return 2
    target = _clipboard_button(ui, handle)
    if target is None:
        return 2
    if clipboard_sequence is None:  # Read-only probe for the installed client.
        return 0
    return _click_clipboard_button(ui, user, handle, *target, clipboard_sequence)


if __name__ == '__main__':
    argument, = sys.argv[1:]
    sys.exit(_run(None if argument == '--probe' else int(argument)))
