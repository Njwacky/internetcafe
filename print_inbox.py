"""Print Inbox: one held queue for files arriving from phones, USB drives and this PC.

Privacy (POPIA s14): customer prints are often ID copies, bank statements and CVs.
Files live only in a private temporary folder, are deleted as soon as they are printed
or removed, are purged automatically after ``retention_seconds``, and the whole folder
is removed when Café Desk closes. File names are never sent anywhere.
"""
from __future__ import annotations

import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import print_engine

MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_ACTIVE_JOBS = 60
MAX_ACTIVE_CODES = 20
DEFAULT_RETENTION_SECONDS = 2 * 60 * 60

SOURCES = {'phone': 'Phone', 'usb': 'USB', 'computer': 'This PC'}


class InboxError(ValueError):
    """A plain-language reason a file was not accepted."""


@dataclass
class Job:
    id: str
    code: str
    source: str
    name: str
    path: Path
    kind: str
    pages: int
    size: int
    created: float
    customer: str = ''
    requested: dict = field(default_factory=dict)
    status: str = 'waiting'          # converting | waiting | printing | printed | failed
    error: str = ''
    converted_from: str = ''

    @property
    def printable(self) -> bool:
        """Ready for the print dialog: converted, counted and not already printing."""
        return self.kind in ('pdf', 'image') and self.pages > 0 and self.status in ('waiting', 'failed')

    def snapshot(self) -> dict:
        return {
            'id': self.id, 'code': self.code, 'source': self.source, 'name': self.name,
            'kind': self.kind, 'pages': self.pages, 'size': self.size, 'created': self.created,
            'customer': self.customer, 'requested': dict(self.requested), 'status': self.status,
            'error': self.error, 'converted_from': self.converted_from,
        }


def safe_display_name(name: str) -> str:
    """A short, harmless display name (no paths, control characters or odd Unicode)."""
    base = Path(str(name or '').replace('\\', '/')).name
    base = ''.join(ch for ch in base if ch.isprintable() and ch not in '<>:"/\\|?*')
    base = re.sub(r'\s+', ' ', base).strip(' .')
    if not base:
        base = 'document'
    if len(base) > 80:
        stem, ext = os.path.splitext(base)
        base = stem[:80 - len(ext)] + ext
    return base


def clean_customer(name: str) -> str:
    text = ''.join(ch for ch in str(name or '') if ch.isprintable())
    return re.sub(r'\s+', ' ', text).strip()[:40]


class PrintInbox:
    def __init__(self, root=None, retention_seconds=DEFAULT_RETENTION_SECONDS,
                 max_file_bytes=MAX_FILE_BYTES, max_jobs=MAX_ACTIVE_JOBS, converter=None,
                 background_convert=False):
        if root is None:
            root = tempfile.mkdtemp(prefix='cafedesk-print-')
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self.retention_seconds = retention_seconds
        self.max_file_bytes = max_file_bytes
        self.max_jobs = max_jobs
        self._converter = converter or print_engine.convert_office_to_pdf
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._listeners = []
        self._reserved: dict[str, float] = {}     # codes handed out but not yet used by a job
        self.closed = False
        # Office -> PDF conversion can take a minute. With background_convert the file is accepted
        # at once (status 'converting') and one worker converts jobs in turn, so a phone upload or
        # the counter UI never waits on LibreOffice, and two conversions never run at the same time.
        self.background_convert = background_convert
        self._convert_queue: queue.Queue = queue.Queue()
        self._convert_thread = None

    # ------------------------------------------------------------------ listeners
    def subscribe(self, callback):
        """``callback()`` runs on the thread that changed the inbox. UI code must marshal."""
        with self._lock:
            self._listeners.append(callback)

    def unsubscribe(self, callback):
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _notify(self):
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    # ------------------------------------------------------------------ codes
    def active_codes(self) -> set[str]:
        now = time.time()
        with self._lock:
            self._reserved = {c: t for c, t in self._reserved.items() if now - t < 900}
            return {j.code for j in self._jobs.values() if j.status != 'printed'} | set(self._reserved)

    def new_code(self) -> str:
        with self._lock:
            used = self.active_codes()
            if len({j.code for j in self._jobs.values()}) >= MAX_ACTIVE_CODES:
                raise InboxError('The print queue is full. Please wait a few minutes and try again.')
            for _ in range(200):
                code = f'{secrets.randbelow(9000) + 1000}'
                if code not in used:
                    self._reserved[code] = time.time()
                    return code
        raise InboxError('Could not create a pickup code. Try again.')

    # ------------------------------------------------------------------ adding
    def _check_capacity(self):
        if self.closed:
            raise InboxError('The print station is closed.')
        with self._lock:
            if sum(1 for j in self._jobs.values() if j.status != 'printed') >= self.max_jobs:
                raise InboxError('The print queue is full. Print or remove some jobs first.')

    def add_bytes(self, data: bytes, filename: str, source: str, code: str | None = None,
                  customer: str = '', requested: dict | None = None) -> Job:
        if source not in SOURCES:
            raise InboxError('Unknown file source.')
        name = safe_display_name(filename)
        if not data:
            raise InboxError(f'“{name}” is empty.')
        if len(data) > self.max_file_bytes:
            raise InboxError(f'“{name}” is larger than {self.max_file_bytes // (1024 * 1024)} MB.')
        self._check_capacity()
        head = bytes(data[:2048])
        kind = print_engine.sniff_kind(head, name)
        if kind is None:
            if print_engine.is_heic(head):
                raise InboxError(f'“{name}” is an iPhone HEIC photo. On the iPhone choose Settings → Camera → '
                                 'Formats → Most Compatible, or share the photo as JPEG.')
            raise InboxError(f'“{name}” is not a PDF, picture or Office document that can be printed.')
        job_id = uuid.uuid4().hex
        folder = self.root / job_id
        folder.mkdir(mode=0o700)
        # The customer's extension is kept only when it matches the detected content (LibreOffice
        # needs it for Office files); anything else gets a neutral, content-based extension.
        ext = Path(name).suffix.lower()
        allowed = {'pdf': print_engine.PDF_EXTS, 'image': print_engine.IMAGE_EXTS,
                   'office': print_engine.OFFICE_EXTS}[kind]
        if ext not in allowed:
            ext = {'pdf': '.pdf', 'image': '.img', 'office': '.bin'}[kind]
        stored = folder / ('source' + ext)
        try:
            with open(stored, 'xb') as fh:
                fh.write(data)
            return self._finish_add(job_id, folder, stored, kind, name, source, code, customer, requested, len(data))
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def add_path(self, src, source: str, code: str | None = None, customer: str = '',
                 requested: dict | None = None) -> Job:
        """Copy a file (e.g. from a USB drive) into the inbox. The original is never modified."""
        p = Path(src)
        if not p.is_file():
            raise InboxError(f'“{safe_display_name(p.name)}” could not be found.')
        try:
            import services
            services.assert_safe_user_input(str(p))
        except ValueError as exc:
            raise InboxError(str(exc)) from exc
        size = p.stat().st_size
        if size > self.max_file_bytes:
            raise InboxError(f'“{safe_display_name(p.name)}” is larger than {self.max_file_bytes // (1024 * 1024)} MB.')
        with open(p, 'rb') as fh:
            data = fh.read(self.max_file_bytes + 1)
        return self.add_bytes(data, p.name, source, code=code, customer=customer, requested=requested)

    def _finish_add(self, job_id, folder, stored, kind, name, source, code, customer, requested, size):
        converted_from = ''
        print_path = stored
        if kind == 'office' and self.background_convert:
            if self._converter is print_engine.convert_office_to_pdf and not print_engine.find_libreoffice():
                raise InboxError(f'“{name}”: Word, Excel and PowerPoint files need LibreOffice on the counter '
                                 'computer. Please send a PDF instead.')
            with self._lock:
                self._check_capacity()
                job = Job(id=job_id, code=code or self.new_code(), source=source, name=name, path=Path(stored),
                          kind='office', pages=0, size=size, created=time.time(), customer=clean_customer(customer),
                          requested=_clean_requested(requested), status='converting',
                          converted_from=Path(name).suffix.lower().lstrip('.'))
                self._jobs[job_id] = job
            self._start_converter()
            self._convert_queue.put(job_id)
            self._notify()
            return job
        if kind == 'office':
            try:
                print_path = self._converter(stored, folder / 'converted')
            except print_engine.PrintError as exc:
                raise InboxError(f'“{name}”: {exc}') from exc
            converted_from = Path(name).suffix.lower().lstrip('.')
            kind = 'pdf'
        try:
            pages = print_engine.count_pages(print_path, kind)
        except ValueError as exc:
            msg = str(exc)
            if 'password' in msg.lower():
                msg = (f'“{name}” is password-protected. Ask the customer to open it and save an unprotected '
                       'copy, or use PDF tools → Remove PDF password.')
            raise InboxError(msg) from exc
        if pages < 1:
            raise InboxError(f'“{name}” has no printable pages.')
        with self._lock:
            self._check_capacity()
            job = Job(id=job_id, code=code or self.new_code(), source=source, name=name, path=Path(print_path),
                      kind=kind, pages=pages, size=size, created=time.time(), customer=clean_customer(customer),
                      requested=_clean_requested(requested), converted_from=converted_from)
            self._jobs[job_id] = job
        self._notify()
        return job

    # ------------------------------------------------------------------ background conversion
    def _start_converter(self):
        with self._lock:
            if self._convert_thread is None or not self._convert_thread.is_alive():
                self._convert_thread = threading.Thread(target=self._convert_loop, name='cafedesk-office-convert',
                                                        daemon=True)
                self._convert_thread.start()

    def _convert_loop(self):
        while True:
            job_id = self._convert_queue.get()
            if job_id is None or self.closed:
                return
            job = self.get(job_id)
            if job is None or job.status != 'converting':
                continue
            folder = self.root / job_id
            error = ''
            try:
                pdf = self._converter(job.path, folder / 'converted')
                pages = print_engine.count_pages(pdf, 'pdf')
                if pages < 1:
                    raise InboxError('The converted document has no pages.')
            except (print_engine.PrintError, InboxError, ValueError, OSError) as exc:
                error = str(exc) or 'This document could not be converted to PDF.'
            except Exception:
                error = 'This document could not be converted to PDF. Ask the customer for a PDF.'
            with self._lock:
                current = self._jobs.get(job_id)
                if current is None:
                    # Removed (or purged) while LibreOffice was running: the converter may have
                    # re-created the folder, so wipe it again — no customer file may outlive its job.
                    shutil.rmtree(folder, ignore_errors=True)
                    continue
                if error:
                    current.status, current.error = 'failed', error[:300]
                else:
                    current.path, current.kind, current.pages, current.status = Path(pdf), 'pdf', pages, 'waiting'
            self._notify()

    # ------------------------------------------------------------------ reading
    def jobs(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def find_code(self, code: str) -> list[Job]:
        code = ''.join(ch for ch in str(code or '') if ch.isdigit())
        with self._lock:
            return [j for j in self.jobs() if j.code == code]

    def count_waiting(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.status in ('waiting', 'failed', 'converting'))

    # ------------------------------------------------------------------ changing
    def mark(self, job_id: str, status: str, error: str = ''):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.status = status
            job.error = str(error or '')[:300]
        self._notify()

    def remove(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if not job:
            return False
        _wipe_dir(self.root / job_id)
        self._notify()
        return True

    def complete(self, job_id: str):
        """Printed successfully: delete the customer's file straight away."""
        self.remove(job_id)

    def purge_expired(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            # A job stuck in 'printing' (e.g. the worker was abandoned) is purged an hour later.
            old = [j.id for j in self._jobs.values()
                   if now - j.created > self.retention_seconds + (3600 if j.status in ('printing', 'converting') else 0)]
        for job_id in old:
            self.remove(job_id)
        return len(old)

    def clear(self):
        with self._lock:
            ids = [j.id for j in self._jobs.values() if j.status != 'printing']
        for job_id in ids:
            self.remove(job_id)

    def close(self):
        self.closed = True
        self._convert_queue.put(None)
        with self._lock:
            self._jobs.clear()
        _wipe_dir(self.root)


def _clean_requested(requested) -> dict:
    out = {}
    if not isinstance(requested, dict):
        return out
    try:
        copies = int(requested.get('copies', 1))
        if 1 <= copies <= print_engine.MAX_COPIES:
            out['copies'] = copies
    except (TypeError, ValueError):
        pass
    if 'color' in requested:
        out['color'] = bool(requested.get('color'))
    duplex = requested.get('duplex')
    if duplex in print_engine.DUPLEX_CHOICES:
        out['duplex'] = duplex
    pages = re.sub(r'[^0-9,\- ]', '', str(requested.get('pages') or ''))[:60].strip()
    if pages:
        out['pages'] = pages
    paper = requested.get('paper')
    if paper in print_engine.PAPER_CHOICES:
        out['paper'] = paper
    return out


def _wipe_dir(path: Path):
    """Best-effort overwrite-then-delete of small customer files, then remove the folder."""
    try:
        for f in Path(path).rglob('*'):
            if f.is_file() and not f.is_symlink():
                try:
                    size = f.stat().st_size
                    if size <= MAX_FILE_BYTES * 2:
                        with open(f, 'r+b') as fh:
                            fh.write(b'\0' * size)
                            fh.flush()
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)
