"""Explicit shortcuts to Windows' own Bluetooth file transfer and settings."""
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _require_windows():
    if sys.platform != 'win32':
        raise ValueError(
            'This Bluetooth shortcut is available on Windows only. '
            'Use your operating system\u2019s Bluetooth sharing tools instead.'
        )


def _find_transfer_wizard():
    root = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
    candidates = []

    if root:
        root_path = Path(root)
        # A 32-bit process on 64-bit Windows must use Sysnative to reach the
        # native fsquirt.exe instead of being redirected to SysWOW64.
        if os.environ.get('PROCESSOR_ARCHITEW6432'):
            candidates.append(root_path / 'Sysnative' / 'fsquirt.exe')
        candidates.extend([
            root_path / 'System32' / 'fsquirt.exe',
            root_path / 'SysWOW64' / 'fsquirt.exe',
        ])

    discovered = shutil.which('fsquirt.exe')
    if discovered:
        candidates.append(Path(discovered))

    seen = set()
    for candidate in candidates:
        resolved = str(candidate)
        if resolved.casefold() not in seen:
            seen.add(resolved.casefold())
            if candidate.is_file():
                return candidate
    return None


def open_transfer():
    """Open the Windows wizard; the user still selects Receive files there."""
    _require_windows()
    exe = _find_transfer_wizard()
    if exe is None:
        raise ValueError(
            'Windows Bluetooth File Transfer was not found. '
            'Open it from Windows Bluetooth settings instead.'
        )
    try:
        subprocess.Popen([str(exe)], shell=False)
    except OSError as exc:
        raise ValueError(
            'Could not open Windows Bluetooth File Transfer. '
            'Check your Bluetooth adapter and Windows settings.'
        ) from exc


def open_settings():
    _require_windows()
    try:
        startfile = getattr(os, 'startfile')
        startfile('ms-settings:bluetooth')
    except (OSError, AttributeError) as exc:
        raise ValueError(
            'Could not open Windows Bluetooth settings. '
            'Open Settings and select Bluetooth & devices manually.'
        ) from exc
