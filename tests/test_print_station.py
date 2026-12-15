"""Print station: print engine, Print Inbox, phone upload server and USB scanning."""
import ast
import io
import re
import sys
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.request
import uuid
from decimal import Decimal
from pathlib import Path
from unittest import mock

from PIL import Image
from reportlab.pdfgen import canvas

import phone_upload
import print_engine as pe
import print_inbox
import settings_store
import usb_drives

REPO = Path(__file__).resolve().parents[1]


def make_pdf(pages=3):
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(pages):
        c.drawString(100, 700, f'page {i + 1}')
        c.showPage()
    c.save()
    return buf.getvalue()


def make_png(size=(300, 200), mode='RGB'):
    buf = io.BytesIO()
    Image.new(mode, size, 'red' if mode == 'RGB' else 0).save(buf, 'PNG')
    return buf.getvalue()


class EngineTests(unittest.TestCase):
    def test_sniff_kind_uses_content_not_extension(self):
        self.assertEqual(pe.sniff_kind(make_pdf()[:2048], 'cv.pdf'), 'pdf')
        self.assertEqual(pe.sniff_kind(make_png()[:2048], 'photo.png'), 'image')
        self.assertIsNone(pe.sniff_kind(b'MZ\x90\x00' + b'\0' * 64, 'invoice.pdf'))
        self.assertIsNone(pe.sniff_kind(b'#!/bin/sh\nrm -rf /', 'notes.pdf'))
        self.assertIsNone(pe.sniff_kind(b'PK\x03\x04' + b'\0' * 30, 'archive.zip'))

    def test_page_ranges(self):
        self.assertEqual(pe.parse_page_ranges('', 4), [0, 1, 2, 3])
        self.assertEqual(pe.parse_page_ranges('1-2, 4', 4), [0, 1, 3])
        self.assertEqual(pe.parse_page_ranges('3,3,1', 4), [2, 0])
        for bad in ('0', '5', 'abc', '1-99', ','):
            with self.assertRaises(ValueError, msg=bad):
                pe.parse_page_ranges(bad, 4)

    def test_quote_prices_selected_pages_times_copies(self):
        rates = {'bw': ('Print B&W per page', '2.50'), 'colour': ('Print colour per page', '6.00')}
        q = pe.quote(pe.PrintOptions(copies=2, pages='1-2'), 3, rates)
        self.assertEqual((q.pages, q.copies, q.printed_pages), (2, 2, 4))
        self.assertEqual((q.rate_name, q.unit_price, q.total), ('Print B&W per page', Decimal('2.50'), Decimal('10.00')))
        q = pe.quote(pe.PrintOptions(copies=1, color=True), 3, rates)
        self.assertEqual(q.total, Decimal('18.00'))
        self.assertIsNone(pe.quote(pe.PrintOptions(color=True), 3, {'bw': rates['bw']}).total)
        with self.assertRaises(ValueError):
            pe.quote(pe.PrintOptions(copies=0), 3, rates)
        with self.assertRaises(ValueError):
            pe.quote(pe.PrintOptions(copies=99), 400, rates)

    def test_rates_from_settings_ignore_stale_links(self):
        settings = {'prices': [{'name': 'B&W page', 'price': '2.00'}],
                    'print_price_links': {'bw': 'B&W page', 'colour': 'Deleted service'}}
        self.assertEqual(pe.rates_from_settings(settings), {'bw': ('B&W page', '2.00')})

    def test_sumatra_settings(self):
        opts = pe.PrintOptions(copies=3, color=False, duplex=pe.DUPLEX_CHOICES[1], paper='A4', fit=True).validated()
        s = pe._sumatra_settings(opts, [0, 2], 3)
        self.assertTrue(s.startswith('1,3,3x,'))
        for part in ('monochrome', 'duplexlong', 'fit', 'paper=A4'):
            self.assertIn(part, s.split(','))
        self.assertNotIn('1,2,3', pe._sumatra_settings(opts, [0, 1, 2], 3))
        # Only options documented by SumatraPDF: unknown words can make it ignore the whole string.
        documented = {'fit', 'shrink', 'noscale', 'monochrome', 'color', 'duplexlong', 'duplexshort', 'simplex',
                      'odd', 'even'}
        for part in s.split(','):
            self.assertTrue(re.fullmatch(r'\d+(-\d+)?|\d+x|paper=\w+|bin=\w+', part) or part in documented, part)

    def test_cups_command_is_an_argument_list(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'a.pdf'
            p.write_bytes(make_pdf(3))
            done = types.SimpleNamespace(returncode=0, stderr='')
            with mock.patch.object(pe.sys, 'platform', 'linux'), \
                    mock.patch.object(pe.shutil, 'which', return_value='/usr/bin/lp'), \
                    mock.patch.object(pe.subprocess, 'run', return_value=done) as run:
                result = pe.print_file(p, 'pdf', 3, pe.PrintOptions(printer='Office; rm -rf', copies=2, pages='2-3'))
            cmd = run.call_args[0][0]
            self.assertEqual(cmd[:3], ['/usr/bin/lp', '-d', 'Office; rm -rf'])
            self.assertIn('-P', cmd)
            self.assertEqual(cmd[cmd.index('-P') + 1], '2,3')
            self.assertEqual(result, {'engine': 'CUPS', 'printed_pages': 4})
            self.assertNotIn('shell', run.call_args[1])

    def test_render_and_preview(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'a.pdf'
            p.write_bytes(make_pdf(2))
            self.assertEqual(pe.count_pages(p, 'pdf'), 2)
            pages = list(pe.render_pages(p, 'pdf', [1], dpi=30, grayscale=True))
            self.assertEqual(pages[0].mode, 'L')
            self.assertLessEqual(max(pe.preview_image(p, 'pdf').size), 340)
            img = Path(d) / 'b.png'
            img.write_bytes(make_png(mode='RGBA'))
            self.assertEqual(list(pe.render_pages(img, 'image', [0]))[0].mode, 'RGB')

    def test_gdi_path_with_fake_pywin32(self):
        """The Windows renderer drives the spooler page by page, once per copy."""
        calls = []
        win32print = types.SimpleNamespace(
            GetDefaultPrinter=lambda: 'Office',
            OpenPrinter=lambda name: 'h',
            ClosePrinter=lambda h: None,
            GetPrinter=lambda h, level: {'pDevMode': types.SimpleNamespace(Fields=0)},
            DocumentProperties=lambda *a: 1,
            GetDeviceCaps=lambda hdc, idx: {8: 2480, 10: 3508, 88: 300}.get(idx, 0),
            StartDoc=lambda hdc, info: calls.append('doc'),
            StartPage=lambda hdc: calls.append('page'),
            EndPage=lambda hdc: None,
            EndDoc=lambda hdc: calls.append('end'),
            AbortDoc=lambda hdc: calls.append('abort'),
        )
        win32gui = types.SimpleNamespace(CreateDC=lambda *a: 99, DeleteDC=lambda hdc: calls.append('delete'))
        win32con = types.SimpleNamespace(HORZRES=8, VERTRES=10, LOGPIXELSX=88)

        class Dib:
            def __init__(self, img): self.img = img
            def draw(self, hdc, rect): calls.append(('draw', rect))

        imagewin = types.SimpleNamespace(Dib=Dib)
        import pypdfium2  # noqa: F401  (load the native library before faking the platform)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'a.pdf'
            p.write_bytes(make_pdf(2))
            with mock.patch.dict(sys.modules, {'win32print': win32print, 'win32gui': win32gui, 'win32con': win32con}), \
                    mock.patch('PIL.ImageWin', imagewin, create=True), \
                    mock.patch.object(pe.sys, 'platform', 'win32'), \
                    mock.patch.object(pe, 'find_sumatra', return_value=None), \
                    mock.patch.object(pe, 'RENDER_DPI_CAP', 40):
                result = pe.print_file(p, 'pdf', 2, pe.PrintOptions(copies=2))
        self.assertEqual(result['engine'], 'Windows')
        self.assertEqual(calls.count('page'), 4)
        self.assertEqual(calls[0], 'doc')
        self.assertEqual(calls[-2:], ['end', 'delete'])
        for c in calls:
            if isinstance(c, tuple):
                x0, y0, x1, y1 = c[1]
                self.assertTrue(0 <= x0 < x1 <= 2480 and 0 <= y0 < y1 <= 3508)

    def test_never_uses_shell_print_verbs(self):
        for module in ('print_engine.py', 'print_inbox.py', 'phone_upload.py', 'usb_drives.py'):
            tree = ast.parse((REPO / module).read_text(encoding='utf-8'))
            used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            used |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
            used |= {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
            for banned in ('ShellExecute', 'startfile', 'win32api', 'system', 'popen'):
                self.assertNotIn(banned, used, f'{module} uses {banned}')
            shell_true = [k for n in ast.walk(tree) if isinstance(n, ast.Call) for k in n.keywords
                          if k.arg == 'shell']
            self.assertEqual(shell_true, [], module)


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.inbox = print_inbox.PrintInbox()
        self.addCleanup(self.inbox.close)

    def test_add_names_codes_and_delete_after_print(self):
        job = self.inbox.add_bytes(make_pdf(3), '..\\..\\Windows\\CV<1>.pdf', 'usb', customer='Thandi\x00')
        self.assertEqual((job.name, job.pages, job.kind, job.customer), ('CV1.pdf', 3, 'pdf', 'Thandi'))
        self.assertRegex(job.code, r'^\d{4}$')
        self.assertTrue(job.path.is_file())
        self.assertTrue(str(job.path.resolve()).startswith(str(self.inbox.root.resolve())))
        self.inbox.complete(job.id)
        self.assertFalse(job.path.exists())
        self.assertEqual(self.inbox.jobs(), [])

    def test_rejects_unsafe_or_oversized_files(self):
        with self.assertRaises(print_inbox.InboxError):
            self.inbox.add_bytes(b'MZ' + b'\0' * 200, 'cv.pdf', 'phone')
        with self.assertRaises(print_inbox.InboxError):
            self.inbox.add_bytes(b'', 'empty.pdf', 'phone')
        heic = b'\0\0\0\x18ftypheic' + b'\0' * 40
        with self.assertRaisesRegex(print_inbox.InboxError, 'HEIC'):
            self.inbox.add_bytes(heic, 'IMG_1.HEIC', 'phone')
        small = print_inbox.PrintInbox(max_file_bytes=100)
        self.addCleanup(small.close)
        with self.assertRaisesRegex(print_inbox.InboxError, 'larger'):
            small.add_bytes(make_pdf(), 'big.pdf', 'phone')
        self.assertEqual(list(self.inbox.root.iterdir()), [])

    def test_office_files_are_converted_or_explained(self):
        docx = b'PK\x03\x04' + b'\0' * 26 + b'word/document.xml' + b'\0' * 50
        if pe.sniff_kind(docx[:2048], 'letter.docx') != 'office':
            self.skipTest('office sniffing needs a real docx')

        def fail(src, out):
            raise pe.PrintError('LibreOffice is not installed.')
        inbox = print_inbox.PrintInbox(converter=fail)
        self.addCleanup(inbox.close)
        with self.assertRaisesRegex(print_inbox.InboxError, 'LibreOffice'):
            inbox.add_bytes(docx, 'letter.docx', 'usb')

        def convert(src, out):
            Path(out).mkdir(parents=True, exist_ok=True)
            target = Path(out) / 'source.pdf'
            target.write_bytes(make_pdf(2))
            return target
        inbox2 = print_inbox.PrintInbox(converter=convert)
        self.addCleanup(inbox2.close)
        job = inbox2.add_bytes(docx, 'letter.docx', 'usb')
        self.assertEqual((job.kind, job.pages, job.converted_from), ('pdf', 2, 'docx'))

    def _docx(self):
        docx = b'PK\x03\x04' + b'\0' * 26 + b'word/document.xml' + b'\0' * 50
        if pe.sniff_kind(docx[:2048], 'letter.docx') != 'office':
            self.skipTest('office sniffing needs a real docx')
        return docx

    def _wait(self, inbox, job_id, status, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            job = inbox.get(job_id)
            if job is None or job.status == status:
                return job
            time.sleep(0.02)
        self.fail(f'job never reached {status}')

    def test_background_conversion_never_blocks_the_caller(self):
        import threading
        docx = self._docx()
        gate = threading.Event()

        def slow_convert(src, out):
            self.assertTrue(Path(src).name.endswith('.docx'))      # LibreOffice needs the real extension
            gate.wait(5)
            Path(out).mkdir(parents=True, exist_ok=True)
            target = Path(out) / 'source.pdf'
            target.write_bytes(make_pdf(4))
            return target
        inbox = print_inbox.PrintInbox(converter=slow_convert, background_convert=True)
        self.addCleanup(inbox.close)
        changes = []
        inbox.subscribe(lambda: changes.append(1))
        started = time.time()
        job = inbox.add_bytes(docx, 'letter.docx', 'phone')
        self.assertLess(time.time() - started, 1.0)                # returned before conversion finished
        self.assertEqual((job.status, job.kind, job.pages, job.printable), ('converting', 'office', 0, False))
        self.assertEqual(inbox.count_waiting(), 1)
        gate.set()
        done = self._wait(inbox, job.id, 'waiting')
        self.assertEqual((done.kind, done.pages, done.converted_from, done.printable), ('pdf', 4, 'docx', True))
        self.assertGreaterEqual(len(changes), 2)

    def test_background_conversion_failure_is_shown_not_printable(self):
        docx = self._docx()

        def broken(src, out):
            raise pe.PrintError('LibreOffice could not open this document.')
        inbox = print_inbox.PrintInbox(converter=broken, background_convert=True)
        self.addCleanup(inbox.close)
        job = inbox.add_bytes(docx, 'letter.docx', 'usb')
        failed = self._wait(inbox, job.id, 'failed')
        self.assertIn('could not open', failed.error)
        self.assertFalse(failed.printable)

    def test_removed_while_converting_leaves_no_file(self):
        import threading
        docx = self._docx()
        gate = threading.Event()
        started = threading.Event()
        finished = threading.Event()

        def convert(src, out):
            started.set()
            gate.wait(5)
            Path(out).mkdir(parents=True, exist_ok=True)      # what LibreOffice does with --outdir
            target = Path(out) / 'source.pdf'
            target.write_bytes(make_pdf(1))
            finished.set()
            return target
        inbox = print_inbox.PrintInbox(converter=convert, background_convert=True)
        self.addCleanup(inbox.close)
        job = inbox.add_bytes(docx, 'cv.docx', 'phone')
        folder = inbox.root / job.id
        self.assertTrue(started.wait(5))                           # LibreOffice is mid-conversion
        self.assertTrue(inbox.remove(job.id))
        gate.set()
        self.assertTrue(finished.wait(5))
        end = time.time() + 5
        while folder.exists() and time.time() < end:
            time.sleep(0.02)
        self.assertFalse(folder.exists())
        self.assertIsNone(inbox.get(job.id))

    def test_stored_extension_follows_content_not_customer(self):
        job = self.inbox.add_bytes(make_png(), 'photo.exe', 'phone')
        self.assertEqual(job.path.suffix, '.img')
        job2 = self.inbox.add_bytes(make_pdf(1), 'doc.pdf.lnk', 'phone')
        self.assertEqual(job2.path.suffix, '.pdf')
        job3 = self.inbox.add_bytes(make_png(), 'photo.PNG', 'phone')
        self.assertEqual(job3.path.suffix, '.png')
        self.assertTrue(job3.printable)
        self.inbox.mark(job3.id, 'printing')
        self.assertFalse(self.inbox.get(job3.id).printable)        # no double print while spooling

    def test_retention_purge_and_close(self):
        job = self.inbox.add_bytes(make_png(), 'a.png', 'phone')
        self.assertEqual(self.inbox.purge_expired(now=job.created + 60), 0)
        self.assertEqual(self.inbox.purge_expired(now=job.created + self.inbox.retention_seconds + 1), 1)
        self.inbox.add_bytes(make_png(), 'b.png', 'phone')
        root = self.inbox.root
        self.inbox.close()
        self.assertFalse(root.exists())
        with self.assertRaises(print_inbox.InboxError):
            self.inbox.add_bytes(make_png(), 'c.png', 'phone')

    def test_requested_options_are_whitelisted(self):
        job = self.inbox.add_bytes(make_png(), 'a.png', 'phone', requested={
            'copies': 5000, 'color': 1, 'duplex': 'evil', 'pages': '1-2<script>', 'paper': 'A4', 'x': 1})
        self.assertEqual(job.requested, {'color': True, 'pages': '1-2', 'paper': 'A4'})

    def test_queue_limit(self):
        inbox = print_inbox.PrintInbox(max_jobs=2)
        self.addCleanup(inbox.close)
        inbox.add_bytes(make_png(), 'a.png', 'phone')
        inbox.add_bytes(make_png(), 'b.png', 'phone')
        with self.assertRaisesRegex(print_inbox.InboxError, 'full'):
            inbox.add_bytes(make_png(), 'c.png', 'phone')


class PhoneServerTests(unittest.TestCase):
    def setUp(self):
        self.inbox = print_inbox.PrintInbox()
        self.addCleanup(self.inbox.close)
        self.server = phone_upload.PhoneUploadServer(
            self.inbox, port=28765, rates=lambda: {'bw': ('B&W page', '2.00')}, currency=lambda: 'R')
        self.port = self.server.start()
        self.addCleanup(self.server.stop)

    def post(self, token, files, fields=None):
        b = uuid.uuid4().hex
        parts = []
        for k, v in (fields or {}).items():
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for name, data in files:
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                         f'Content-Type: application/octet-stream\r\n\r\n'.encode() + data + b'\r\n')
        body = b''.join(parts) + f'--{b}--\r\n'.encode()
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/upload/{token}', data=body,
                                     headers={'Content-Type': f'multipart/form-data; boundary={b}'})
        return urllib.request.urlopen(req, timeout=10)

    def test_upload_page_needs_current_token(self):
        token = self.server.tokens.current()
        with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/u/{token}', timeout=10) as r:
            body = r.read().decode()
            self.assertEqual(r.status, 200)
            self.assertIn('Send files to print', body)
            self.assertIn("default-src 'none'", r.headers['Content-Security-Policy'])
            self.assertEqual(r.headers['Cache-Control'], 'no-store')
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f'http://127.0.0.1:{self.port}/u/guess', timeout=10)
        self.assertEqual(ctx.exception.code, 403)

    def test_upload_gives_pickup_code_and_holds_job(self):
        token = self.server.tokens.current()
        with self.post(token, [('cv.pdf', make_pdf(3)), ('virus.pdf', b'MZ' + b'\0' * 100)],
                       {'copies': '2', 'color': 'bw', 'customer': 'Sipho'}) as r:
            html = r.read().decode()
        code = re.search(r'class="code">(\d{4})<', html).group(1)
        self.assertIn('R 12.00', html)            # 3 pages x 2 copies x R2.00
        self.assertIn('Not accepted', html)
        jobs = self.inbox.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0].code, jobs[0].source, jobs[0].customer, jobs[0].status),
                         (code, 'phone', 'Sipho', 'waiting'))
        self.assertEqual(jobs[0].requested['copies'], 2)

    def test_upload_page_has_progress_and_iphone_safe_accept(self):
        token = self.server.tokens.current()
        with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/u/{token}', timeout=10) as r:
            body = r.read().decode()
            csp = r.headers['Content-Security-Policy']
        accept = re.search(r'accept="([^"]*)"', body).group(1)
        self.assertNotIn('image/*', accept)        # image/* makes iPhone send untouched HEIC photos
        self.assertIn('image/jpeg', accept)
        self.assertIn('.pdf', accept)
        self.assertIn('id="fill"', body)
        self.assertIn(str(print_inbox.MAX_FILE_BYTES), body)
        self.assertIn("connect-src 'self'", csp)
        self.assertNotIn('unsafe-eval', csp)

    def test_busy_counter_returns_503_and_closes_connection(self):
        import http.client
        for _ in range(phone_upload.MAX_PARALLEL_UPLOADS):
            self.assertTrue(self.server.upload_slots.acquire(blocking=False))
        try:
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            body = b'x' * 1000
            conn.request('POST', f'/upload/{self.server.tokens.current()}', body=body,
                         headers={'Content-Type': 'multipart/form-data; boundary=zz'})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 503)
            self.assertIn('busy', resp.read().decode())
            self.assertEqual((resp.getheader('Connection') or '').lower(), 'close')
            conn.close()
        finally:
            for _ in range(phone_upload.MAX_PARALLEL_UPLOADS):
                self.server.upload_slots.release()
        self.assertEqual(self.inbox.jobs(), [])
        with self.post(self.server.tokens.current(), [('cv.pdf', make_pdf(1))]) as r:   # slots are free again
            self.assertEqual(r.status, 200)

    def test_preferred_network_goes_first_in_qr(self):
        with mock.patch('phone_upload.local_ipv4_addresses', return_value=['10.0.0.5', '192.168.137.1']):
            self.server._addr_cache = (0.0, [])
            self.assertTrue(self.server.urls()[0].startswith('http://10.0.0.5:'))
            self.server.preferred_ip = '192.168.137.1'
            self.assertTrue(self.server.urls()[0].startswith('http://192.168.137.1:'))
            self.server.preferred_ip = '1.2.3.4'                # gone adapter: ignored, never crashes
            self.assertTrue(self.server.urls()[0].startswith('http://10.0.0.5:'))

    def test_upload_rejected_with_expired_token(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.post('stale', [('cv.pdf', make_pdf(1))])
        self.assertEqual(ctx.exception.code, 403)
        self.assertEqual(self.inbox.jobs(), [])

    def test_stop_revokes_tokens(self):
        token = self.server.tokens.current()
        self.server.stop()
        self.assertFalse(self.server.tokens.valid(token))

    def test_no_counter_or_download_routes_exposed(self):
        self.inbox.add_bytes(make_pdf(1), 'secret.pdf', 'usb')
        for path in ('/jobs', '/counter', '/api/jobs', '/files/x', '/../../etc/passwd'):
            with urllib.request.urlopen(f'http://127.0.0.1:{self.port}{path}', timeout=10) as r:
                self.assertNotIn('secret', r.read().decode())


class PhoneHelpersTests(unittest.TestCase):
    def test_lan_only(self):
        for ok in ('192.168.1.20', '10.0.0.5', '172.20.1.1', '127.0.0.1', '169.254.3.3', '::ffff:192.168.137.4', 'fd00::1'):
            self.assertTrue(phone_upload.is_lan_address(ok), ok)
        for bad in ('8.8.8.8', '41.0.0.1', '172.32.0.1', '2001:4860::1', 'nonsense'):
            self.assertFalse(phone_upload.is_lan_address(bad), bad)

    def test_qr_matrix_has_finder_patterns(self):
        m = phone_upload.qr_matrix('http://192.168.137.1:8765/u/AbCdEfGhIjKl')
        n = len(m)
        self.assertGreaterEqual(n, 21)
        self.assertEqual((n - 17) % 4, 0)
        for r, c in ((0, 0), (0, n - 7), (n - 7, 0)):
            self.assertTrue(all(m[r][c + i] for i in range(7)))
            self.assertTrue(all(m[r + i][c] for i in range(7)))
        self.assertEqual(phone_upload.qr_image('x', box=2, border=1).mode, 'RGB')

    def test_token_ring_rotates_and_expires(self):
        now = [1000.0]
        ring = phone_upload.TokenRing(rotate=10, ttl=30, clock=lambda: now[0])
        first = ring.current()
        self.assertEqual(ring.current(), first)
        now[0] += 11
        second = ring.current()
        self.assertNotEqual(first, second)
        self.assertTrue(ring.valid(first))
        now[0] += 25
        ring.current()
        self.assertFalse(ring.valid(first))

    def test_rate_limiter(self):
        now = [0.0]
        lim = phone_upload.RateLimiter(window=60, limit=2, clock=lambda: now[0])
        self.assertTrue(lim.allow('a') and lim.allow('a'))
        self.assertFalse(lim.allow('a'))
        self.assertTrue(lim.allow('b'))
        now[0] = 61
        self.assertTrue(lim.allow('a'))


class UsbTests(unittest.TestCase):
    def test_scan_lists_printable_files_only(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'CV.pdf').write_bytes(make_pdf(1))
            (root / 'setup.exe').write_bytes(b'MZ')
            (root / 'autorun.inf').write_text('[autorun]')
            (root / 'photo.lnk').write_bytes(b'L')
            (root / '.hidden.pdf').write_bytes(b'%PDF')
            (root / '~$draft.docx').write_bytes(b'x')
            deep = root / 'a' / 'b' / 'c' / 'd' / 'e'
            deep.mkdir(parents=True)
            (deep / 'too-deep.pdf').write_bytes(b'%PDF')
            (root / 'Docs').mkdir()
            (root / 'Docs' / 'pic.JPG').write_bytes(b'\xff\xd8\xff')
            (root / 'System Volume Information').mkdir()
            (root / 'System Volume Information' / 'x.pdf').write_bytes(b'%PDF')
            files, truncated = usb_drives.scan_printable(root)
            self.assertFalse(truncated)
            self.assertEqual(sorted(f.name for f in files), ['CV.pdf', 'pic.JPG'])
            self.assertEqual({f.folder for f in files}, {'', 'Docs'})
            files, truncated = usb_drives.scan_printable(root, max_files=1)
            self.assertTrue(truncated)
            self.assertEqual(len(files), 1)

    def test_inbox_copy_leaves_original_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'ID copy.pdf'
            data = make_pdf(1)
            src.write_bytes(data)
            inbox = print_inbox.PrintInbox()
            self.addCleanup(inbox.close)
            job = inbox.add_path(src, 'usb')
            inbox.complete(job.id)
            self.assertEqual(src.read_bytes(), data)

    def test_scan_keeps_newest_files_when_capped(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            for i in range(12):
                f = Path(d) / f'old{i:02d}.pdf'
                f.write_bytes(b'%PDF-1.4')
                os.utime(f, (1_000_000 + i, 1_000_000 + i))
            newest = Path(d) / 'zz_folder' / 'today_cv.pdf'
            newest.parent.mkdir()
            newest.write_bytes(b'%PDF-1.4')
            files, truncated = usb_drives.scan_printable(d, max_files=5)
        self.assertTrue(truncated)
        self.assertEqual(len(files), 5)
        self.assertEqual(files[0].name, 'today_cv.pdf')
        self.assertEqual([f.name for f in files[1:]], ['old11.pdf', 'old10.pdf', 'old09.pdf', 'old08.pdf'])

    def test_file_type_labels(self):
        self.assertEqual(usb_drives.file_type('CV.PDF'), ('PDF', 'PDF document', 'pdf'))
        self.assertEqual(usb_drives.file_type('a.docx')[1:], ('Word document', 'word'))
        self.assertEqual(usb_drives.file_type('b.xlsx')[2], 'excel')
        self.assertEqual(usb_drives.file_type('c.jpeg')[0], 'JPG')

    def test_inspect_pdf_gives_pages_thumbnail_and_page_navigation(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'Bank statement.pdf'
            src.write_bytes(make_pdf(3))
            before = src.read_bytes()
            info = usb_drives.inspect_file(src)
            self.assertEqual((info.kind, info.pages, info.page_index, info.problems), ('pdf', 3, 0, []))
            self.assertIsNotNone(info.thumbnail)
            self.assertLessEqual(info.thumbnail.width, 280)
            self.assertLessEqual(info.thumbnail.height, 380)
            self.assertEqual(usb_drives.inspect_file(src, page_index=99).page_index, 2)
            self.assertEqual(src.read_bytes(), before)

    def test_inspect_picture(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'photo.png'
            src.write_bytes(make_png((600, 300)))
            info = usb_drives.inspect_file(src)
            self.assertEqual((info.kind, info.pages, info.group), ('image', 1, 'image'))
            self.assertGreater(info.thumbnail.width, info.thumbnail.height)

    def test_inspect_flags_disguised_and_locked_files(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / 'invoice.pdf'
            fake.write_bytes(b'MZ\x90\x00' + b'\0' * 200)
            info = usb_drives.inspect_file(fake)
            self.assertIsNone(info.kind)
            self.assertIsNone(info.thumbnail)
            self.assertIn('not really a PDF', info.problems[0])
            big = Path(d) / 'big.pdf'
            big.write_bytes(make_pdf(1))
            self.assertIn('Too large', usb_drives.inspect_file(big, max_print_bytes=10).problems[0])
            from pypdf import PdfReader, PdfWriter
            w = PdfWriter()
            w.append(PdfReader(io.BytesIO(make_pdf(1))))
            w.encrypt('secret')
            locked = Path(d) / 'locked.pdf'
            with open(locked, 'wb') as fh:
                w.write(fh)
            self.assertIn('Password', usb_drives.inspect_file(locked).problems[0])
            gone = usb_drives.inspect_file(Path(d) / 'removed.pdf')
            self.assertIn('USB drive removed', gone.problems[0])

    def test_inspect_word_document_shows_text(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'Letter.docx'
            with zipfile.ZipFile(src, 'w') as zf:
                zf.writestr('[Content_Types].xml', '<Types/>')
                zf.writestr('word/document.xml', '<w:document><w:body><w:p><w:r><w:t>Dear Sir &amp; Madam</w:t></w:r></w:p>'
                                                 '<w:p><w:r><w:t>I am applying</w:t></w:r></w:p></w:body></w:document>')
            with mock.patch.object(pe, 'find_libreoffice', return_value=None):
                info = usb_drives.inspect_file(src)
            self.assertEqual((info.kind, info.group), ('office', 'word'))
            self.assertEqual(info.snippet, 'Dear Sir & Madam\nI am applying')
            self.assertIn('LibreOffice', info.problems[0])

    def test_pdfium_renders_are_serialised(self):
        import threading
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'a.pdf'
            src.write_bytes(make_pdf(4))
            errors = []

            def worker():
                try:
                    for _ in range(3):
                        list(pe.render_pages(src, 'pdf', [0, 1, 2, 3], dpi=20))
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(errors, [])

    def test_human_size(self):
        self.assertEqual(usb_drives.human_size(512), '512 B')
        self.assertEqual(usb_drives.human_size(1536), '1.5 KB')


class SettingsAndWiringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        p = mock.patch('settings_store.settings_path', return_value=Path(self.temp.name) / 'cfg' / 'settings.json')
        p.start()
        self.addCleanup(p.stop)

    def test_print_links_and_prefs_round_trip(self):
        settings_store.save_prices('R', 'B&W page | 2.00\nColour page | 6.00')
        settings_store.save_print_price_links({'bw': 'B&W page', 'colour': 'Colour page'})
        with self.assertRaises(ValueError):
            settings_store.save_print_price_links({'bw': 'Missing'})
        with self.assertRaises(ValueError):
            settings_store.save_print_price_links({'scan': 'B&W page'})
        prefs = settings_store.save_print_prefs({'printer': 'HP LaserJet', 'paper': 'Tabloid', 'retention_hours': 500})
        self.assertEqual(prefs['printer'], 'HP LaserJet')
        self.assertNotIn('paper', prefs)
        self.assertEqual(prefs['retention_hours'], 24)
        data = settings_store.load_settings(strict=True)
        self.assertEqual(pe.rates_from_settings(data), {'bw': ('B&W page', '2.00'), 'colour': ('Colour page', '6.00')})

    def test_app_wires_print_station(self):
        src = (REPO / 'app.py').read_text(encoding='utf-8')
        shell = (REPO / 'ui_shell.py').read_text(encoding='utf-8')
        # The sidebar entry and screen dispatch moved to the UI shell mixin that
        # CafeDesk composes; shutdown and the print-station hooks stay in app.py.
        self.assertIn('from ui_shell import UIShellMixin', src)
        self.assertIn("('Print station','⎙')", shell)
        self.assertIn("'Print station':lambda:print_ui.show_print_station(", shell)
        self.assertIn('self.print_station.shutdown()', src)
        tree = ast.parse(src)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'CafeDesk')
        names = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
        self.assertTrue({'add_receipt_line', '_start_print_station'} <= names)
        # Telemetry stays at the 17 tracked tools; the Print station is not reported.
        import cloud_sync
        self.assertNotIn('Print station', cloud_sync.ALLOWED_TELEMETRY_SCREENS)

    def _import_print_ui(self):
        """Import print_ui with tkinter/customtkinter stubbed (tkinter is not available on CI)."""
        fake_tk = types.ModuleType('tkinter')
        fake_tk.TclError = RuntimeError
        fake_tk.filedialog = types.ModuleType('tkinter.filedialog')
        fake_tk.messagebox = types.ModuleType('tkinter.messagebox')
        mods = {'tkinter': fake_tk, 'tkinter.filedialog': fake_tk.filedialog,
                'tkinter.messagebox': fake_tk.messagebox, 'customtkinter': types.ModuleType('customtkinter')}
        with mock.patch.dict(sys.modules, mods):
            sys.modules.pop('print_ui', None)
            import print_ui
            sys.modules.pop('print_ui', None)
        return print_ui

    def _bare_station(self, print_ui):
        import queue
        st = object.__new__(print_ui.PrintStation)
        st.inbox = print_inbox.PrintInbox()
        self.addCleanup(st.inbox.close)
        st._closed = False
        st._print_queue = queue.Queue()
        st.app = types.SimpleNamespace(events=queue.Queue())
        return st

    def _pump(self, app, timeout=5.0):
        kind, callback, result = app.events.get(timeout=timeout)[:3]
        self.assertEqual(kind, 'ok')
        callback(result)

    def test_print_worker_runs_off_the_ui_thread_and_reports_back(self):
        import threading
        print_ui = self._import_print_ui()
        st = self._bare_station(print_ui)
        job = st.inbox.add_bytes(make_pdf(2), 'cv.pdf', 'phone')
        seen = {}

        def fake_print(path, kind, pages, options, job_name=''):
            seen['thread'] = threading.current_thread().name
            seen['status'] = st.inbox.get(job.id).status
            return {'printed_pages': pages}
        with mock.patch.object(print_ui.print_engine, 'print_file', fake_print):
            worker = threading.Thread(target=st._print_loop, daemon=True)
            worker.start()
            results = []
            st.submit_print(job, object(), lambda r, e: results.append((r, e)))
            self.assertTrue(st.busy_printing())
            self.assertFalse(st.inbox.get(job.id).printable)       # Print button gone: no double print
            self._pump(st.app)
            st._print_queue.put(None)
            worker.join(5)
        self.assertEqual(results, [({'printed_pages': 2}, '')])
        self.assertEqual(seen['status'], 'printing')
        self.assertNotEqual(seen['thread'], threading.main_thread().name)

    def test_print_worker_failure_keeps_job_for_retry(self):
        import threading
        print_ui = self._import_print_ui()
        st = self._bare_station(print_ui)
        job = st.inbox.add_bytes(make_pdf(1), 'cv.pdf', 'usb')

        def broken(*a, **k):
            raise RuntimeError('spooler stopped')
        with mock.patch.object(print_ui.print_engine, 'print_file', broken):
            worker = threading.Thread(target=st._print_loop, daemon=True)
            worker.start()
            results = []
            st.submit_print(job, object(), lambda r, e: results.append((r, e)))
            self._pump(st.app)
            st._print_queue.put(None)
            worker.join(5)
        self.assertIsNone(results[0][0])
        self.assertIn('spooler stopped', results[0][1])
        kept = st.inbox.get(job.id)
        self.assertEqual(kept.status, 'failed')
        self.assertTrue(kept.printable and kept.path.exists())

    def test_print_ui_wiring_never_blocks_the_desk(self):
        src = (REPO / 'print_ui.py').read_text(encoding='utf-8')
        self.assertIn('background_convert=True', src)
        tree = ast.parse(src)
        funcs = {n.name: ast.get_source_segment(src, n) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        # USB detection is polled by a background thread, never inside the Tk timer.
        self.assertNotIn('list_removable_drives', funcs['_tick'])
        self.assertIn('list_removable_drives', funcs['_usb_loop'])
        # Printing goes through the station worker, not app.job (which locks every other tool).
        self.assertNotIn('app.job', funcs['do_print'])
        self.assertIn('submit_print', funcs['do_print'])
        # Jobs that are converting or already printing never get a Print button / dialog.
        self.assertIn('job.printable', funcs['_queue_row'])
        self.assertIn('not job.printable', funcs['open_print_dialog'])
        # The firewall rule only opens the phone ports to the local network.
        fw = funcs['_allow_firewall']
        self.assertIn('remoteip=localsubnet', fw)
        self.assertIn('dir=in', fw)
        app_src = (REPO / 'app.py').read_text(encoding='utf-8')
        self.assertIn('station.busy_printing()', app_src)

    def test_add_receipt_line_appends_unrecorded_line(self):
        tree = ast.parse((REPO / 'app.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'CafeDesk')
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'add_receipt_line')
        from datetime import datetime
        ns = {'settings_store': settings_store, 'datetime': datetime, 'uuid': uuid}
        exec(compile(ast.Module(body=[method], type_ignores=[]), 'app.py', 'exec'), ns)
        settings_store.save_prices('R', 'B&W page | 2.00')
        app = types.SimpleNamespace(receipt_items=[], receipt_currency=None, receipt_business=None,
                                    receipt_timestamp=None, receipt_recorded=True, receipt_token='t', current='Print station',
                                    business_name=types.SimpleNamespace(get=lambda: 'Shop'))
        self.assertTrue(ns['add_receipt_line'](app, 'B&W page', '2.00', 12))
        self.assertEqual(app.receipt_items, [{'name': 'B&W page', 'price': '2.00', 'qty': 12}])
        self.assertFalse(app.receipt_recorded)
        self.assertEqual((app.receipt_currency, app.receipt_business), ('R', 'Shop'))
        self.assertFalse(ns['add_receipt_line'](app, 'B&W page', '2.00', 1000))
        app.receipt_business = 'Other shop'
        self.assertFalse(ns['add_receipt_line'](app, 'B&W page', '2.00', 1))


if __name__ == '__main__':
    unittest.main()
