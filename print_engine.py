"""Print engine for the Print station: detect, count, price and print customer files.

Design notes (see docs/print-from-phone-and-usb-plan.md):

* Files are never handed to ``ShellExecute(..., "print")``. That runs whatever program
  is registered for the file type, ignores our settings, and can launch unexpected
  software. Instead:
    - Windows: pages are rendered locally (pypdfium2 for PDF, Pillow for images) and
      drawn on a printer device context created with a per-job DEVMODE (copies are
      looped by us; colour, duplex and paper size are set on the DEVMODE). A bundled or
      installed SumatraPDF is preferred for PDFs when present, because it prints vector
      pages at full printer resolution.
    - macOS/Linux (development / non-Windows counters): CUPS ``lp``.
* Word/Excel/PowerPoint files are converted to PDF with LibreOffice when it is
  installed, so they can be counted and priced like any other PDF.
* Pricing is per printed page/side: pages selected x copies x the B&W or colour rate.
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image, ImageOps

MAX_COPIES = 99
MAX_PRINT_PAGES = 500          # pages x copies in one job; protects against typos like 1000 copies
RENDER_DPI_CAP = 300           # raster resolution cap for the GDI path (memory stays bounded)
OFFICE_CONVERT_TIMEOUT = 150
PDFIUM_LOCK = threading.RLock()

PDF_EXTS = {'.pdf'}
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tif', '.tiff', '.webp'}
OFFICE_EXTS = {'.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.odt', '.ods', '.odp', '.rtf'}
PRINTABLE_EXTS = PDF_EXTS | IMAGE_EXTS | OFFICE_EXTS

DUPLEX_CHOICES = ('One-sided', 'Two-sided (long edge)', 'Two-sided (short edge)')
PAPER_CHOICES = ('A4', 'Letter', 'A3', 'A5', 'Legal')
# Windows DMPAPER_* ids
_DMPAPER = {'Letter': 1, 'Legal': 5, 'A3': 8, 'A4': 9, 'A5': 11}
# Windows DEVMODE constants
_DM_ORIENTATION = 0x00000001
_DM_PAPERSIZE = 0x00000002
_DM_COPIES = 0x00000100
_DM_COLOR = 0x00000800
_DM_DUPLEX = 0x00001000
_DMCOLOR_MONOCHROME = 1
_DMCOLOR_COLOR = 2
_DMDUP_SIMPLEX = 1
_DMDUP_VERTICAL = 2      # long edge
_DMDUP_HORIZONTAL = 3    # short edge
_DM_IN_BUFFER = 8
_DM_OUT_BUFFER = 2

_SUMATRA_ERRORS = {
    2: 'The file could not be opened for printing (damaged or unsupported).',
    3: 'This document does not allow printing.',
    4: 'The selected printer was not found. Check that it is installed and switched on.',
    5: 'The printer driver failed. Check the printer, then try again.',
    6: 'Printing is disabled by a restriction policy on this computer.',
}


class PrintError(ValueError):
    """A printing problem that should be shown to staff in plain language."""


# --------------------------------------------------------------------------- detection

def sniff_kind(head: bytes, filename: str = '') -> str | None:
    """Classify a file from its first bytes: 'pdf', 'image', 'office' or None.

    The extension alone is never trusted: an ``invoice.pdf`` that is really an
    executable is rejected because its bytes do not look like a PDF.
    """
    ext = Path(filename).suffix.lower()
    if b'%PDF-' in head[:1024]:
        return 'pdf'
    if head.startswith(b'\xff\xd8\xff') or head.startswith(b'\x89PNG\r\n\x1a\n') \
            or head[:6] in (b'GIF87a', b'GIF89a') or head.startswith(b'BM') \
            or head[:4] in (b'II*\x00', b'MM\x00*') \
            or (head[:4] == b'RIFF' and head[8:12] == b'WEBP'):
        return 'image'
    if head.startswith(b'PK\x03\x04') and ext in {'.docx', '.xlsx', '.pptx', '.odt', '.ods', '.odp'}:
        return 'office'
    if head.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1') and ext in {'.doc', '.xls', '.ppt'}:
        return 'office'
    if head.startswith(b'{\\rtf') and ext == '.rtf':
        return 'office'
    return None


def is_heic(head: bytes) -> bool:
    return head[4:8] == b'ftyp' and head[8:12] in (b'heic', b'heix', b'heif', b'mif1', b'msf1', b'hevc')


def detect_file_kind(path) -> str | None:
    p = Path(path)
    with open(p, 'rb') as fh:
        head = fh.read(2048)
    return sniff_kind(head, p.name)


def count_pages(path, kind: str) -> int:
    """Number of printable pages (PDF pages or image frames)."""
    if kind == 'pdf':
        import services
        reader = services._reader(str(path))   # bounded: size, encryption, page count, page dims
        return len(reader.pages)
    if kind == 'image':
        import services
        with services.open_safe_image(str(path), allow_internal=True) as im:
            frames = getattr(im, 'n_frames', 1) or 1
            if frames > services.MAX_IMAGE_FRAMES:
                raise PrintError('This image has too many frames to print safely.')
            # Animated GIF/WebP print their first frame only.
            if (im.format or '').upper() in {'GIF', 'WEBP', 'PNG'}:
                return 1
            return int(frames)
    raise PrintError('Convert this file to PDF before printing.')


# --------------------------------------------------------------------------- options & pricing

def parse_page_ranges(spec: str, total: int) -> list[int]:
    """Turn '1-3, 5' into zero-based page indexes. Empty/'all' means every page."""
    if total < 1:
        raise PrintError('This file has no printable pages.')
    text = (spec or '').strip().lower().replace(' ', '')
    if text in ('', 'all', '*'):
        return list(range(total))
    pages: list[int] = []
    for part in text.split(','):
        if not part:
            continue
        try:
            if '-' in part:
                a, b = part.split('-', 1)
                start = int(a) if a else 1
                end = int(b) if b else total
                if start > end:
                    start, end = end, start
                rng = range(start, end + 1)
            else:
                rng = range(int(part), int(part) + 1)
        except ValueError as exc:
            raise PrintError(f'“{spec}” is not a valid page range. Use a format like 1-3, 5.') from exc
        for n in rng:
            if not 1 <= n <= total:
                raise PrintError(f'Page {n} does not exist. This file has {total} page(s).')
            if n - 1 not in pages:
                pages.append(n - 1)
        if len(pages) > MAX_PRINT_PAGES:
            break
    if not pages:
        raise PrintError('Choose at least one page to print.')
    return pages


@dataclass
class PrintOptions:
    printer: str = ''
    copies: int = 1
    color: bool = False
    duplex: str = DUPLEX_CHOICES[0]
    pages: str = ''
    paper: str = 'A4'
    fit: bool = True

    def validated(self) -> 'PrintOptions':
        try:
            copies = int(self.copies)
        except (TypeError, ValueError) as exc:
            raise PrintError('Copies must be a whole number.') from exc
        if not 1 <= copies <= MAX_COPIES:
            raise PrintError(f'Copies must be between 1 and {MAX_COPIES}.')
        duplex = self.duplex if self.duplex in DUPLEX_CHOICES else DUPLEX_CHOICES[0]
        paper = self.paper if self.paper in PAPER_CHOICES else 'A4'
        return PrintOptions(printer=str(self.printer or ''), copies=copies, color=bool(self.color),
                            duplex=duplex, pages=str(self.pages or '')[:120], paper=paper, fit=bool(self.fit))


@dataclass
class Quote:
    pages: int
    copies: int
    printed_pages: int
    rate_name: str | None
    unit_price: Decimal | None
    total: Decimal | None
    page_indexes: list[int] = field(default_factory=list)


def _money(value) -> Decimal | None:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return d if d.is_finite() and d >= 0 else None


def quote(options: PrintOptions, total_pages: int, rates: dict | None = None) -> Quote:
    """Price a job. ``rates`` = {'bw': (name, price), 'colour': (name, price)} (either optional)."""
    opts = options.validated()
    indexes = parse_page_ranges(opts.pages, total_pages)
    printed = len(indexes) * opts.copies
    if printed > MAX_PRINT_PAGES:
        raise PrintError(f'That is {printed} printed pages. Split jobs larger than {MAX_PRINT_PAGES} pages.')
    rate = (rates or {}).get('colour' if opts.color else 'bw')
    name = price = total = None
    if rate:
        name, raw = rate
        price = _money(raw)
        if price is not None:
            total = (price * printed).quantize(Decimal('0.01'))
    return Quote(len(indexes), opts.copies, printed, name, price, total, indexes)


def rates_from_settings(settings: dict) -> dict:
    """Resolve the staff-linked B&W / colour per-page rates from the saved price list."""
    links = settings.get('print_price_links') or {}
    prices = {row.get('name'): row.get('price') for row in settings.get('prices') or [] if isinstance(row, dict)}
    out = {}
    for key in ('bw', 'colour'):
        name = links.get(key) if isinstance(links, dict) else None
        if name and name in prices:
            out[key] = (name, prices[name])
    return out


# --------------------------------------------------------------------------- printers

def list_printers() -> list[str]:
    if sys.platform == 'win32':
        try:
            import win32print
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            names = [p[2] for p in win32print.EnumPrinters(flags)]
            return sorted(dict.fromkeys(n for n in names if n), key=str.casefold)
        except Exception:
            return []
    lpstat = shutil.which('lpstat')
    if not lpstat:
        return []
    try:
        out = subprocess.run([lpstat, '-e'], capture_output=True, text=True, timeout=8).stdout
        return [line.strip() for line in out.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def default_printer() -> str:
    if sys.platform == 'win32':
        try:
            import win32print
            return win32print.GetDefaultPrinter() or ''
        except Exception:
            return ''
    lpstat = shutil.which('lpstat')
    if not lpstat:
        return ''
    try:
        out = subprocess.run([lpstat, '-d'], capture_output=True, text=True, timeout=8).stdout
        return out.split(':', 1)[1].strip() if ':' in out else ''
    except (OSError, subprocess.SubprocessError):
        return ''


def is_virtual_printer(name: str) -> bool:
    low = (name or '').casefold()
    return any(t in low for t in ('pdf', 'xps', 'onenote', 'fax', 'send to'))


# --------------------------------------------------------------------------- helpers: external tools

def _candidate_dirs() -> list[Path]:
    dirs = []
    try:
        import settings_store
        dirs.append(settings_store.app_exe_dir())
    except Exception:
        pass
    dirs.append(Path(__file__).resolve().parent)
    return dirs


def find_sumatra() -> str | None:
    override = os.environ.get('CAFE_DESK_SUMATRA', '').strip()
    if override and Path(override).is_file():
        return override
    if sys.platform != 'win32':
        return None
    names = ('SumatraPDF.exe', 'SumatraPDF-portable.exe')
    for base in _candidate_dirs():
        for sub in ('', 'tools', 'SumatraPDF'):
            for n in names:
                p = base / sub / n if sub else base / n
                if p.is_file():
                    return str(p)
    for env in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        root = os.environ.get(env)
        if root:
            p = Path(root) / 'SumatraPDF' / 'SumatraPDF.exe'
            if p.is_file():
                return str(p)
    return None


def find_libreoffice() -> str | None:
    override = os.environ.get('CAFE_DESK_SOFFICE', '').strip()
    if override and Path(override).is_file():
        return override
    for name in ('soffice', 'libreoffice', 'soffice.exe'):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == 'win32':
        for env in ('ProgramFiles', 'ProgramFiles(x86)'):
            root = os.environ.get(env)
            if root:
                p = Path(root) / 'LibreOffice' / 'program' / 'soffice.exe'
                if p.is_file():
                    return str(p)
    elif sys.platform == 'darwin':
        p = Path('/Applications/LibreOffice.app/Contents/MacOS/soffice')
        if p.is_file():
            return str(p)
    return None


def _no_window_kwargs() -> dict:
    if sys.platform == 'win32':
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    return {}


def convert_office_to_pdf(source, out_dir) -> Path:
    """Convert a Word/Excel/PowerPoint file to PDF with LibreOffice (headless)."""
    soffice = find_libreoffice()
    if not soffice:
        raise PrintError('Word, Excel and PowerPoint files need LibreOffice (free) on this computer. '
                         'Install LibreOffice, or ask the customer to send a PDF.')
    src = Path(source)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix='cafedesk-lo-'))
    try:
        cmd = [soffice, f'-env:UserInstallation={profile.as_uri()}', '--headless', '--norestore',
               '--convert-to', 'pdf', '--outdir', str(out), str(src)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=OFFICE_CONVERT_TIMEOUT, **_no_window_kwargs())
        except subprocess.TimeoutExpired as exc:
            raise PrintError('Converting the document took too long. Ask the customer for a PDF.') from exc
        except OSError as exc:
            raise PrintError('LibreOffice could not be started to convert the document.') from exc
        target = out / (src.stem + '.pdf')
        if proc.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
            raise PrintError('This document could not be converted to PDF. Ask the customer for a PDF.')
        return target
    finally:
        shutil.rmtree(profile, ignore_errors=True)


# --------------------------------------------------------------------------- page rendering

def _render_pdf_pages(path, indexes, dpi, grayscale):
    # PDFium is not thread-safe: previews (UI thread / preview worker) and printing (job worker)
    # can render at the same time, so every PDFium call is serialised. The lock is held per page,
    # not for the whole job, so a long print does not freeze the previews.
    import pypdfium2 as pdfium
    with PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
    try:
        for i in indexes:
            with PDFIUM_LOCK:
                page = doc[i]
                try:
                    w, h = page.get_size()
                    if not all(math.isfinite(x) and x > 0 for x in (w, h)):
                        raise PrintError(f'Page {i + 1} has invalid dimensions.')
                    # Bound the bitmap: at most ~ 5000 px on the long side.
                    scale = min(dpi / 72.0, 5000 / max(w, h))
                    bitmap = page.render(scale=scale, grayscale=grayscale)
                    try:
                        img = bitmap.to_pil().copy()
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            yield img
    finally:
        with PDFIUM_LOCK:
            doc.close()


def _render_image_pages(path, indexes, grayscale):
    import services
    with services.open_safe_image(str(path), allow_internal=True) as im:
        multi = (getattr(im, 'n_frames', 1) or 1) > 1
        for i in indexes:
            if multi:
                im.seek(i)
            frame = ImageOps.exif_transpose(im.copy())
            if frame.mode in ('RGBA', 'LA', 'P'):
                frame = frame.convert('RGBA')
                bg = Image.new('RGB', frame.size, 'white')
                bg.paste(frame, mask=frame.split()[-1])
                frame = bg
            frame = frame.convert('L' if grayscale else 'RGB')
            yield frame


def render_pages(path, kind, indexes, dpi=150, grayscale=False):
    if kind == 'pdf':
        return _render_pdf_pages(path, indexes, dpi, grayscale)
    if kind == 'image':
        return _render_image_pages(path, indexes, grayscale)
    raise PrintError('Convert this file to PDF before printing.')


def preview_image(path, kind, page_index=0, max_size=(260, 340), dpi=40):
    """Small page thumbnail (first page by default) for previews."""
    for img in render_pages(path, kind, [page_index], dpi=dpi):
        img.thumbnail(max_size)
        return img.convert('RGB')
    return None


# --------------------------------------------------------------------------- printing backends

def _sumatra_settings(opts: PrintOptions, indexes: list[int], total: int) -> str:
    parts = []
    if len(indexes) != total or indexes != list(range(total)):
        parts.append(','.join(str(i + 1) for i in indexes))
    if opts.copies > 1:
        parts.append(f'{opts.copies}x')
    parts.append('color' if opts.color else 'monochrome')
    parts.append({DUPLEX_CHOICES[1]: 'duplexlong', DUPLEX_CHOICES[2]: 'duplexshort'}.get(opts.duplex, 'simplex'))
    parts.append('fit' if opts.fit else 'noscale')
    parts.append(f'paper={opts.paper}')
    # Only options documented for SumatraPDF's -print-settings are used; an unknown word could make
    # some versions reject the whole setting string.
    return ','.join(parts)


def _print_with_sumatra(sumatra, path, opts, indexes, total):
    printer = opts.printer
    cmd = [sumatra]
    cmd += ['-print-to', printer] if printer else ['-print-to-default']
    cmd += ['-print-settings', _sumatra_settings(opts, indexes, total), '-silent', str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=600, **_no_window_kwargs())
    except subprocess.TimeoutExpired as exc:
        raise PrintError('The printer did not accept the job in time. Check it is on and not jammed.') from exc
    except OSError as exc:
        raise PrintError('SumatraPDF could not be started.') from exc
    if proc.returncode != 0:
        raise PrintError(_SUMATRA_ERRORS.get(proc.returncode, f'Printing failed (code {proc.returncode}).'))


def _windows_devmode(win32print, handle, printer, opts):
    props = win32print.GetPrinter(handle, 2)
    dm = props.get('pDevMode')
    if dm is None:
        import pywintypes
        dm = pywintypes.DEVMODEType()
        win32print.DocumentProperties(0, handle, printer, dm, None, _DM_OUT_BUFFER)
    dm.Fields |= _DM_COLOR | _DM_DUPLEX | _DM_COPIES | _DM_PAPERSIZE | _DM_ORIENTATION
    dm.Color = _DMCOLOR_COLOR if opts.color else _DMCOLOR_MONOCHROME
    dm.Duplex = {DUPLEX_CHOICES[1]: _DMDUP_VERTICAL, DUPLEX_CHOICES[2]: _DMDUP_HORIZONTAL}.get(opts.duplex, _DMDUP_SIMPLEX)
    dm.Copies = 1            # copies are looped explicitly so drivers that ignore DEVMODE copies still work
    dm.PaperSize = _DMPAPER.get(opts.paper, 9)
    dm.Orientation = 1       # portrait; landscape pages are rotated to fit
    try:
        win32print.DocumentProperties(0, handle, printer, dm, dm, _DM_IN_BUFFER | _DM_OUT_BUFFER)
    except Exception:
        pass                 # driver refused the merge; the fields above are still applied
    return dm


def _print_with_gdi(path, kind, opts, indexes, job_name):
    import win32con
    import win32gui
    import win32print
    from PIL import ImageWin

    printer = opts.printer or win32print.GetDefaultPrinter()
    if not printer:
        raise PrintError('No printer is selected and Windows has no default printer.')
    try:
        handle = win32print.OpenPrinter(printer)
    except Exception as exc:
        raise PrintError(f'Printer “{printer}” was not found. Check that it is installed.') from exc
    try:
        dm = _windows_devmode(win32print, handle, printer, opts)
    finally:
        win32print.ClosePrinter(handle)
    try:
        hdc = win32gui.CreateDC('WINSPOOL', printer, dm)
    except Exception as exc:
        raise PrintError(f'Could not open printer “{printer}”.') from exc
    try:
        width = win32print.GetDeviceCaps(hdc, win32con.HORZRES)
        height = win32print.GetDeviceCaps(hdc, win32con.VERTRES)
        dpi = min(win32print.GetDeviceCaps(hdc, win32con.LOGPIXELSX) or 300, RENDER_DPI_CAP)
        win32print.StartDoc(hdc, (job_name[:120] or 'Café Desk print', None, None, 0))
        try:
            for _copy in range(opts.copies):
                for img in render_pages(path, kind, indexes, dpi=dpi, grayscale=not opts.color):
                    if (img.width > img.height) != (width > height):
                        img = img.rotate(90, expand=True)
                    if opts.fit or img.width > width or img.height > height:
                        scale = min(width / img.width, height / img.height)
                    else:
                        scale = (win32print.GetDeviceCaps(hdc, win32con.LOGPIXELSX) or dpi) / dpi
                    w, h = max(1, int(img.width * scale)), max(1, int(img.height * scale))
                    x, y = (width - w) // 2, (height - h) // 2
                    win32print.StartPage(hdc)
                    ImageWin.Dib(img).draw(hdc, (x, y, x + w, y + h))
                    win32print.EndPage(hdc)
                    img.close()
        except Exception:
            try:
                win32print.AbortDoc(hdc)
            except Exception:
                pass
            raise
        win32print.EndDoc(hdc)
    finally:
        win32gui.DeleteDC(hdc)


def _print_with_cups(path, opts, indexes, total):
    lp = shutil.which('lp')
    if not lp:
        raise PrintError('No print system was found on this computer.')
    cmd = [lp]
    if opts.printer:
        cmd += ['-d', opts.printer]
    cmd += ['-n', str(opts.copies), '-o', 'collate=true']
    cmd += ['-o', 'print-color-mode=' + ('color' if opts.color else 'monochrome')]
    cmd += ['-o', 'sides=' + {DUPLEX_CHOICES[1]: 'two-sided-long-edge',
                              DUPLEX_CHOICES[2]: 'two-sided-short-edge'}.get(opts.duplex, 'one-sided')]
    cmd += ['-o', 'media=' + opts.paper]
    if opts.fit:
        cmd += ['-o', 'fit-to-page']
    if indexes != list(range(total)):
        cmd += ['-P', ','.join(str(i + 1) for i in indexes)]
    cmd.append(str(path))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PrintError('The print system did not respond.') from exc
    if proc.returncode != 0:
        raise PrintError((proc.stderr or 'Printing failed.').strip()[:300])


def print_file(path, kind: str, total_pages: int, options: PrintOptions, job_name: str = 'Café Desk print') -> dict:
    """Print ``path`` with ``options``. Returns {'engine': ..., 'printed_pages': n}."""
    opts = options.validated()
    p = Path(path)
    if not p.is_file():
        raise PrintError('The file to print is no longer available. Add it again.')
    if kind not in ('pdf', 'image'):
        raise PrintError('Convert this file to PDF before printing.')
    indexes = parse_page_ranges(opts.pages, total_pages)
    printed = len(indexes) * opts.copies
    if printed > MAX_PRINT_PAGES:
        raise PrintError(f'That is {printed} printed pages. Split jobs larger than {MAX_PRINT_PAGES} pages.')
    if sys.platform == 'win32':
        sumatra = find_sumatra() if kind == 'pdf' else None
        if sumatra:
            _print_with_sumatra(sumatra, p, opts, indexes, total_pages)
            return {'engine': 'SumatraPDF', 'printed_pages': printed}
        _print_with_gdi(p, kind, opts, indexes, job_name)
        return {'engine': 'Windows', 'printed_pages': printed}
    _print_with_cups(p, opts, indexes, total_pages)
    return {'engine': 'CUPS', 'printed_pages': printed}
