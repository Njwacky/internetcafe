"""Find USB flash drives and the printable files on them.

* Nothing on a USB drive is ever run or opened automatically. Staff/customers pick
  files from a filtered list (PDF, pictures, Office documents only), and the chosen
  file is copied into the Print Inbox so the USB can be pulled out straight away.
* Detection is a cheap poll (every couple of seconds) of removable drive letters on
  Windows, or the usual removable-media mount folders on Linux/macOS.
* Optional Microsoft Defender check of a copied file via ``MpCmdRun.exe``.
"""
from __future__ import annotations

import heapq
import os
import string
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import print_engine

MAX_SCAN_DEPTH = 4
MAX_SCAN_FILES = 400
MAX_SCAN_ENTRIES = 50_000        # hard stop for huge drives; the time limit usually comes first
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
    """Walk a drive for printable files. Returns (files newest-first, truncated?).

    When there are more than ``max_files`` printable files, the NEWEST ones are kept (a min-heap
    on modified time), not the first ones the walk happened to reach — the customer's file is
    almost always the one saved most recently.
    """
    root_path = Path(root)
    heap: list[tuple[float, int, FoundFile]] = []
    seen = 0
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
            seen += 1
            if seen > MAX_SCAN_ENTRIES:
                truncated = True
                stack.clear()
                break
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
                item = (st.st_mtime, seen, FoundFile(e.path, name, '' if rel == '.' else rel, st.st_size, st.st_mtime))
                if len(heap) < max_files:
                    heapq.heappush(heap, item)
                else:
                    truncated = True
                    heapq.heappushpop(heap, item)      # drops the oldest
            except OSError:
                continue
    found = [f for _, _, f in sorted(heap, key=lambda t: t[0], reverse=True)]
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


# --------------------------------------------------------------------------- previews

FILE_TYPES = {
    '.pdf': ('PDF', 'PDF document'),
    '.jpg': ('JPG', 'Photo / picture'), '.jpeg': ('JPG', 'Photo / picture'), '.png': ('PNG', 'Picture'),
    '.bmp': ('BMP', 'Picture'), '.gif': ('GIF', 'Picture'), '.tif': ('TIFF', 'Picture / scan'),
    '.tiff': ('TIFF', 'Picture / scan'), '.webp': ('WEBP', 'Picture'),
    '.doc': ('DOC', 'Word document'), '.docx': ('DOCX', 'Word document'), '.odt': ('ODT', 'Text document'),
    '.rtf': ('RTF', 'Text document'),
    '.xls': ('XLS', 'Excel spreadsheet'), '.xlsx': ('XLSX', 'Excel spreadsheet'), '.ods': ('ODS', 'Spreadsheet'),
    '.ppt': ('PPT', 'PowerPoint slides'), '.pptx': ('PPTX', 'PowerPoint slides'), '.odp': ('ODP', 'Slides'),
}
TYPE_COLOURS = {'pdf': '#E5534B', 'image': '#3FA7D6', 'word': '#4C7DFF', 'excel': '#2FA36B',
                'slides': '#E8833A', 'other': '#7D8BA6'}
MAX_DOCX_XML_BYTES = 5 * 1024 * 1024


def file_type(name: str) -> tuple[str, str, str]:
    """(short tag, description, colour group) from the file name, e.g. ('PDF', 'PDF document', 'pdf')."""
    ext = Path(name).suffix.lower()
    tag, desc = FILE_TYPES.get(ext, (ext.lstrip('.').upper() or 'FILE', 'File'))
    if ext == '.pdf':
        group = 'pdf'
    elif ext in print_engine.IMAGE_EXTS:
        group = 'image'
    elif ext in ('.doc', '.docx', '.odt', '.rtf'):
        group = 'word'
    elif ext in ('.xls', '.xlsx', '.ods'):
        group = 'excel'
    elif ext in ('.ppt', '.pptx', '.odp'):
        group = 'slides'
    else:
        group = 'other'
    return tag, desc, group


def docx_text_snippet(path, limit=400) -> str:
    """First words of a .docx, read safely (no macros, size-capped XML)."""
    try:
        with zipfile.ZipFile(path) as zf:
            info = zf.getinfo('word/document.xml')
            if info.file_size > MAX_DOCX_XML_BYTES:
                return ''
            xml = zf.read(info).decode('utf-8', 'ignore')
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        return ''
    import re
    import html as _html
    xml = re.sub(r'</w:p>', '\n', xml)
    text = _html.unescape(re.sub(r'<[^>]+>', '', xml))
    text = re.sub(r'[ \t]+', ' ', text)
    text = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
    return text[:limit] + ('…' if len(text) > limit else '')


@dataclass
class FileInfo:
    path: str
    name: str
    tag: str
    description: str
    group: str
    size: int
    modified: float
    kind: str | None = None          # pdf | image | office | None (not printable)
    pages: int | None = None
    page_index: int = 0
    thumbnail: object = None         # PIL image or None
    snippet: str = ''
    problems: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def inspect_file(path, page_index=0, max_size=(280, 380), max_print_bytes=None) -> FileInfo:
    """Everything the USB preview shows: real file type, pages, a page thumbnail and warnings.

    Reads the file in place without changing it. Never runs or shell-opens anything.
    """
    p = Path(path)
    tag, desc, group = file_type(p.name)
    try:
        st = p.stat()
    except OSError:
        info = FileInfo(str(p), p.name, tag, desc, group, 0, 0.0)
        info.problems.append('The file cannot be read. Was the USB drive removed?')
        return info
    info = FileInfo(str(p), p.name, tag, desc, group, st.st_size, st.st_mtime)
    if max_print_bytes is None:
        import print_inbox
        max_print_bytes = print_inbox.MAX_FILE_BYTES
    try:
        with open(p, 'rb') as fh:
            head = fh.read(2048)
    except OSError:
        info.problems.append('The file cannot be read. Was the USB drive removed?')
        return info
    info.kind = print_engine.sniff_kind(head, p.name)
    if info.kind is None:
        if print_engine.is_heic(head):
            info.problems.append('This is an iPhone HEIC photo saved with the wrong name. It cannot be printed.')
        else:
            info.problems.append(f'This file is not really a {tag} file. It may be damaged or disguised, '
                                 'so it will not be printed.')
        return info
    if st.st_size > max_print_bytes:
        info.problems.append(f'Too large to print here (limit {max_print_bytes // (1024 * 1024)} MB).')
    if info.kind == 'office':
        if p.suffix.lower() == '.docx':
            info.snippet = docx_text_snippet(p)
        if print_engine.find_libreoffice():
            info.notes.append('It is converted to PDF when added, then the pages and price are shown.')
        else:
            info.problems.append('Install LibreOffice (free) on this computer to print Word, Excel and '
                                 'PowerPoint files.')
        return info
    try:
        info.pages = print_engine.count_pages(p, info.kind)
    except ValueError as exc:
        msg = str(exc)
        info.problems.append('Password-protected PDF — it cannot be printed until the password is removed.'
                             if 'password' in msg.lower() else msg)
        return info
    if info.pages:
        info.page_index = max(0, min(int(page_index), info.pages - 1))
        try:
            info.thumbnail = print_engine.preview_image(p, info.kind, info.page_index, max_size=max_size, dpi=50)
        except Exception:
            info.notes.append('No preview available for this page.')
    return info
