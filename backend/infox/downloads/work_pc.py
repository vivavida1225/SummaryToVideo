"""Invoke the installed Windows Explorer command for one three-file selection."""

import asyncio
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
from pathlib import Path
import os
import subprocess
import sys
import uuid


MENU_LABEL = '업무PC로 자료보내기'
FIRST_COMMAND = 1
LAST_COMMAND = 0x7FFF
MF_BYPOSITION = 0x400
MF_DISABLED_OR_GRAYED = 0x3
CMIC_MASK_NOASYNC = 0x100


class InvokeCommandInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('fMask', wintypes.DWORD), ('hwnd', wintypes.HWND),
        ('lpVerb', ctypes.c_void_p), ('lpParameters', ctypes.c_char_p), ('lpDirectory', ctypes.c_char_p),
        ('nShow', ctypes.c_int), ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE),
    ]


def _method(interface, slot, result, *arguments):
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(vtable[slot])


def _check(result):
    if result < 0:
        raise OSError(f'Windows Shell HRESULT 0x{result & 0xFFFFFFFF:08X}')


def _command_id(user, menu):
    matches = []
    label = ctypes.create_unicode_buffer(512)
    for position in range(user.GetMenuItemCount(menu)):
        length = user.GetMenuStringW(menu, position, label, len(label), MF_BYPOSITION)
        if not length or label.value.replace('&', '').strip() != MENU_LABEL:
            continue
        command_id = user.GetMenuItemID(menu, position)
        state = user.GetMenuState(menu, position, MF_BYPOSITION)
        if FIRST_COMMAND <= command_id <= LAST_COMMAND and not state & MF_DISABLED_OR_GRAYED:
            matches.append(command_id)
    return matches[0] if len(matches) == 1 else None


def _shell_menu(paths: list[str], *, invoke: bool) -> bool:
    files = [Path(path) for path in paths]
    if (sorted(file.suffix.lower() for file in files) != ['.txt', '.txt', '.zip']
            or len(set(files)) != 3 or not all(file.is_absolute() and file.is_file() for file in files)):
        return False

    shell = ctypes.WinDLL('shell32')
    ole = ctypes.WinDLL('ole32')
    user = ctypes.WinDLL('user32', use_last_error=True)
    pointer = ctypes.c_void_p
    pointer_out = ctypes.POINTER(pointer)
    shell.SHParseDisplayName.argtypes = [wintypes.LPCWSTR, pointer, pointer_out, wintypes.DWORD, pointer]
    shell.SHCreateShellItemArrayFromIDLists.argtypes = [wintypes.UINT, pointer_out, pointer_out]
    ole.OleInitialize.argtypes = [pointer]
    ole.OleUninitialize.restype = None
    ole.CoTaskMemFree.argtypes = [pointer]
    ole.CoTaskMemFree.restype = None
    user.CreatePopupMenu.restype = wintypes.HMENU
    user.DestroyMenu.argtypes = [wintypes.HMENU]
    user.GetMenuItemCount.argtypes = [wintypes.HMENU]
    user.GetMenuStringW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int, wintypes.UINT]
    user.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
    user.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]

    with ExitStack() as cleanup:
        _check(ole.OleInitialize(None))
        cleanup.callback(ole.OleUninitialize)
        pidls = []
        for file in files:
            pidl = pointer()
            _check(shell.SHParseDisplayName(str(file), None, ctypes.byref(pidl), 0, None))
            cleanup.callback(ole.CoTaskMemFree, pidl)
            pidls.append(pidl)

        selection = pointer()
        _check(shell.SHCreateShellItemArrayFromIDLists(len(pidls), (pointer * len(pidls))(*pidls), ctypes.byref(selection)))
        cleanup.callback(_method(selection, 2, wintypes.ULONG), selection)  # IUnknown::Release
        # IShellItemArray::BindToHandler(BHID_SFUIObject, IID_IContextMenu)
        handler = uuid.UUID('3981e225-f559-11d3-8e3a-00c04f6837d5').bytes_le
        interface_id = uuid.UUID('000214e4-0000-0000-c000-000000000046').bytes_le
        context = pointer()
        bind = _method(selection, 3, ctypes.c_long, pointer, ctypes.c_char_p, ctypes.c_char_p, pointer_out)
        _check(bind(selection, None, handler, interface_id, ctypes.byref(context)))
        cleanup.callback(_method(context, 2, wintypes.ULONG), context)

        menu = user.CreatePopupMenu()
        if not menu:
            raise ctypes.WinError(ctypes.get_last_error())
        cleanup.callback(user.DestroyMenu, menu)
        # IContextMenu::QueryContextMenu with CMF_NORMAL
        query = _method(context, 3, ctypes.c_long, wintypes.HMENU, wintypes.UINT, wintypes.UINT,
                        wintypes.UINT, wintypes.UINT)
        _check(query(context, menu, 0, FIRST_COMMAND, LAST_COMMAND, 0))
        command_id = _command_id(user, menu)
        if command_id is None:
            return False
        if invoke:
            info = InvokeCommandInfo(cbSize=ctypes.sizeof(InvokeCommandInfo), fMask=CMIC_MASK_NOASYNC,
                                     lpVerb=command_id - FIRST_COMMAND, nShow=1)
            invoke_command = _method(context, 4, ctypes.c_long, ctypes.POINTER(InvokeCommandInfo))
            _check(invoke_command(context, ctypes.byref(info)))
        return True


async def request_work_pc(paths: tuple[str, str, str]) -> str:
    if os.name != 'nt':
        return 'unavailable'

    # The Explorer extension runs in an isolated STA process. Its UI can stay
    # open independently of the local server while the user responds.
    try:
        process = subprocess.Popen(
            [sys.executable, '-X', 'utf8', __file__, *paths],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return 'unavailable'
    while (result := process.poll()) is None:
        await asyncio.sleep(.25)
    return {0: 'requested', 2: 'unavailable'}.get(result, 'needs_attention')


if __name__ == '__main__':
    arguments = sys.argv[1:]
    probe = arguments[:1] == ['--probe']
    try:
        found = _shell_menu(arguments[1:] if probe else arguments, invoke=not probe)
    except OSError as error:
        if probe:
            print(error, file=sys.stderr)
        sys.exit(3)
    if probe and found:
        print(MENU_LABEL)
    sys.exit(0 if found else 2)
