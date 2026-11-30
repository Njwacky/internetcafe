"""Find USB flash drives and the printable files on them.

* Nothing on a USB drive is ever run or opened automatically. Staff/customers pick
  files from a filtered list (PDF, pictures, Office documents only), and the chosen
  file is copied into the Print Inbox so the USB can be pulled out straight away.
* Detection is a cheap poll (every couple of seconds) of removable drive letters on
  Windows, or the usual removable-media mount folders on Linux/macOS.
* Optional Microsoft Defender check of a copied file via ``MpCmdRun.exe``.
"""
from __future__ import annotations

import os
import string
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import print_engine

MAX_SCAN_DEPTH = 4
MAX_SCAN_FILES = 400
MAX_SCAN_SECONDS = 6.0
SKIP_DIRS = {'$recycle.bin', 'system volume information', 'recycler', '.trashes', '.spotlight-v100',
             '.fseventsd', 'windows', 'program files', 'program files (x86)', 'node_modules', '.git'}


@dataclass(frozen=True)
class Drive:
    root: str
    label: str

    @property
    def title(self) -> str:
        return f'{self.label} ({self.root})' if self.label else self.root


@dataclass(frozen=True)
class FoundFile:
    path: str
    name: str
    folder: str
    size: int
    modified: float


def _windows_drives() -> list[Drive]:
    import ctypes
    kernel32 = ctypes.windll.kernel32
    DRIVE_REMOVABLE = 2
    # Avoid "There is no disk in the drive" pop-ups for empty card readers.
    old_mode = kernel32.SetErrorMode(0x0001 | 0x8000)
    try:
        mask = kernel32.GetLogicalDrives()
        drives = []
        for i, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << i) or letter in 'AB':
                continue
            root = f'{letter}:\\'
            if kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) != DRIVE_REMOVABLE:
                continue
            name_buf = ctypes.create_unicode_buffer(261)
            ok = kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), name_buf, 261, None, None, None, None, 0)
            if not ok:
                continue          # empty card reader slot
            drives.append(Drive(root, name_buf.value.strip()))
        return drives
    finally:
        kernel32.SetErrorMode(old_mode)


def _posix_drives() -> list[Drive]:
    user = os.environ.get('USER') or os.environ.get('LOGNAME') or ''
    bases = [Path('/media') / user, Path('/run/media') / user, Path('/media')] if user else [Path('/media')]
    if sys.platform == 'darwin':
        bases = [Path('/Volumes')]
    seen, drives = set(), []
    for base in bases:
        try:
            children = sorted(base.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir() or child.is_symlink() or str(child) in seen:
                    continue
                if sys.platform == 'darwin' and child.name in ('Macintosh HD', 'Recovery', 'Preboot'):
                    continue
                if base == Path('/media') and user and child.name == user:
                    continue
                if os.path.ismount(child):
                    seen.add(str(child))
                    drives.append(Drive(str(child), child.name))
            except OSError:
                continue
    return drives


def list_removable_drives() -> list[Drive]:
    try:
        return _windows_drives() if sys.platform == 'win32' else _posix_drives()
    except Exception:
        return []


def scan_printable(root, max_depth=MAX_SCAN_DEPTH, max_files=MAX_SCAN_FILES,
                   time_limit=MAX_SCAN_SECONDS) -> tuple[list[FoundFile], bool]:
    """Walk a drive for printable files. Returns (files newest-first, truncated?)."""
    root_path = Path(root)
    found: list[FoundFile] = []
    truncated = False
    deadline = time.monotonic() + time_limit
    stack = [(root_path, 0)]
    while stack:
        folder, depth = stack.pop()
        if time.monotonic() > deadline:
            truncated = True
            break
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            name = e.name
            if name.startswith('.') or name.startswith('~$'):
                continue
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth + 1 <= max_depth and name.casefold() not in SKIP_DIRS:
                        stack.append((Path(e.path), depth + 1))
                    continue
                if Path(name).suffix.lower() not in print_engine.PRINTABLE_EXTS:
                    continue
                st = e.stat(follow_symlinks=False)
                if st.st_size <= 0:
                    continue
                if sys.platform == 'win32' and getattr(st, 'st_file_attributes', 0) & 0x6:   # hidden | system
                    continue
                rel = os.path.relpath(os.path.dirname(e.path), root_path)
                found.append(FoundFile(e.path, name, '' if rel == '.' else rel, st.st_size, st.st_mtime))
                if len(found) >= max_files:
                    truncated = True
                    stack.clear()
                    break
            except OSError:
                continue
    found.sort(key=lambda f: f.modified, reverse=True)
    return found, truncated


def human_size(n: int) -> str:
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024
    return f'{n} B'


def find_defender() -> str | None:
    if sys.platform != 'win32':
        return None
    candidates = []
    pd = os.environ.get('ProgramData')
    if pd:
        platform_dir = Path(pd) / 'Microsoft' / 'Windows Defender' / 'Platform'
        try:
            versions = sorted((p for p in platform_dir.iterdir() if p.is_dir()), reverse=True)
            candidates += [v / 'MpCmdRun.exe' for v in versions]
        except OSError:
            pass
    pf = os.environ.get('ProgramFiles')
    if pf:
        candidates.append(Path(pf) / 'Windows Defender' / 'MpCmdRun.exe')
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def defender_scan(path, timeout=120) -> str:
    """'clean', 'threat' or 'unavailable'. Never modifies or quarantines the file."""
    exe = find_defender()
    if not exe:
        return 'unavailable'
    try:
        proc = subprocess.run([exe, '-Scan', '-ScanType', '3', '-File', str(path), '-DisableRemediation'],
                              capture_output=True, timeout=timeout,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return 'unavailable'
    if proc.returncode == 0:
        return 'clean'
    out = (proc.stdout or b'').decode('utf-8', 'ignore').lower()
    if proc.returncode == 2 and ('threat' in out or 'found' in out):
        return 'threat'
    return 'unavailable'
