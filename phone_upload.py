"""Phone upload server: customers send files from their phone browser over the café Wi-Fi.

How it works
    * Café Desk runs a tiny web server on the local network (default port 8765).
    * The Print station screen shows a QR code with a *rotating* secret token, so only
      people standing at the counter can send files (a photo of yesterday's QR code
      stops working).
    * The phone page lets the customer pick files and options. Each upload gets a
      4-digit pickup code; jobs are HELD in the Print Inbox until staff print them.

Security
    * Only private/LAN addresses may connect (192.168.x, 10.x, 172.16-31.x, link-local).
    * No staff/counter features are exposed over HTTP at all: phones can only upload.
    * Size, file-count, rate and queue limits; file types are checked by content, not
      by name; files are never opened with the shell.
    * Every page is self-contained (no CDN, no cookies, no external requests).
"""
from __future__ import annotations

import html
import ipaddress
import secrets
import socket
import threading
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from PIL import Image

import print_engine
from print_inbox import InboxError

DEFAULT_PORT = 8765
TOKEN_ROTATE_SECONDS = 120
TOKEN_TTL_SECONDS = 60 * 60     # long enough for a customer to find files; old QR photos still expire
MAX_UPLOAD_BYTES = 60 * 1024 * 1024
MAX_FILES_PER_UPLOAD = 10
RATE_WINDOW_SECONDS = 10 * 60
RATE_MAX_UPLOADS = 12
REQUEST_TIMEOUT = 90
MAX_PARALLEL_UPLOADS = 3        # each upload is held in memory while parsed; bounds RAM on the counter PC


# --------------------------------------------------------------------------- QR code

def qr_matrix(text: str):
    """Return the QR module matrix (list of rows of bools) using ReportLab's encoder."""
    from reportlab.graphics.barcode import qrencoder
    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(text)
    qr.make()
    n = qr.getModuleCount()
    return [[bool(qr.isDark(r, c)) for c in range(n)] for r in range(n)]


def qr_image(text: str, box: int = 8, border: int = 4) -> Image.Image:
    matrix = qr_matrix(text)
    n = len(matrix)
    size = (n + border * 2) * box
    img = Image.new('L', (size, size), 255)
    px = img.load()
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                x0, y0 = (c + border) * box, (r + border) * box
                for y in range(y0, y0 + box):
                    for x in range(x0, x0 + box):
                        px[x, y] = 0
    return img.convert('RGB')


# --------------------------------------------------------------------------- networking helpers

def is_lan_address(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split('%', 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in (ipaddress.ip_network('10.0.0.0/8'),
                                         ipaddress.ip_network('172.16.0.0/12'),
                                         ipaddress.ip_network('192.168.0.0/16')))
    return ip in ipaddress.ip_network('fc00::/7')


def local_ipv4_addresses() -> list[str]:
    """LAN IPv4 addresses of this PC, the most likely Wi-Fi address first."""
    found: list[str] = []
    try:
        # No packet is sent: connecting a UDP socket only picks the outgoing interface.
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('10.255.255.255', 1))
            found.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out = []
    for a in found:
        if a not in out and is_lan_address(a) and not a.startswith('127.'):
            out.append(a)
    # Windows Mobile Hotspot is normally 192.168.137.1; show it last as an alternative.
    out.sort(key=lambda a: a.startswith('192.168.137.'))
    return out


# --------------------------------------------------------------------------- tokens & rate limits

class TokenRing:
    def __init__(self, rotate=TOKEN_ROTATE_SECONDS, ttl=TOKEN_TTL_SECONDS, clock=time.time):
        self.rotate, self.ttl, self.clock = rotate, ttl, clock
        self._tokens: list[tuple[str, float]] = []
        self._lock = threading.Lock()

    def current(self) -> str:
        now = self.clock()
        with self._lock:
            if not self._tokens or now - self._tokens[-1][1] >= self.rotate:
                self._tokens.append((secrets.token_urlsafe(9), now))
            self._tokens = [(t, ts) for t, ts in self._tokens if now - ts < self.ttl]
            return self._tokens[-1][0]

    def valid(self, token: str) -> bool:
        now = self.clock()
        with self._lock:
            return any(secrets.compare_digest(token, t) and now - ts < self.ttl for t, ts in self._tokens)

    def revoke_all(self):
        with self._lock:
            self._tokens.clear()


class RateLimiter:
    def __init__(self, window=RATE_WINDOW_SECONDS, limit=RATE_MAX_UPLOADS, clock=time.time):
        self.window, self.limit, self.clock = window, limit, clock
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < self.window]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


# --------------------------------------------------------------------------- multipart

def parse_multipart(content_type: str, body: bytes):
    """Return (fields: dict[str,str], files: list[(filename, bytes)])."""
    if not content_type.lower().startswith('multipart/form-data'):
        raise InboxError('Unsupported upload format.')
    head = b'Content-Type: ' + content_type.encode('latin-1', 'replace') + b'\r\nMIME-Version: 1.0\r\n\r\n'
    msg = BytesParser(policy=policy.HTTP).parsebytes(head + body)
    if not msg.is_multipart():
        raise InboxError('The upload was incomplete. Please try again.')
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition') or ''
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b''
        if filename is not None:
            if payload:
                files.append((filename, payload))
        elif name:
            fields[name] = payload.decode('utf-8', 'replace')[:200]
    return fields, files


# --------------------------------------------------------------------------- pages

_CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;background:#0B1220;color:#EAF0FA}
main{max-width:520px;margin:0 auto;padding:22px 18px 40px}h1{font-size:22px;margin:4px 0 6px}p{color:#AFC0DA;line-height:1.45}
.card{background:#141E31;border:1px solid #27344D;border-radius:16px;padding:18px;margin:14px 0}
label{display:block;font-weight:700;font-size:14px;margin:14px 0 6px}input,select{width:100%;font-size:16px;padding:12px;border-radius:10px;border:1px solid #33425F;background:#0E1626;color:#EAF0FA}
input[type=file]{padding:14px;background:#0E1626}button{width:100%;margin-top:20px;font-size:18px;font-weight:800;padding:15px;border:0;border-radius:12px;background:#9BE15D;color:#10200C}
.row{display:flex;gap:10px}.row>div{flex:1}.small{font-size:13px;color:#8EA0BE}.code{font-size:64px;font-weight:900;letter-spacing:10px;color:#B9FF70;text-align:center;margin:6px 0}
.ok{color:#B9FF70}.bad{color:#FFB3A8}.bar{height:10px;background:#0E1626;border-radius:6px;margin-top:12px;overflow:hidden}.fill{height:100%;width:0;background:#9BE15D;transition:width .2s}a.back{display:inline-block;margin-top:10px;color:#9BE15D;font-weight:700}ul{padding-left:20px}li{margin:6px 0}.brand{font-size:12px;letter-spacing:2px;color:#8EA0BE;font-weight:800}
"""


def _page(title: str, body: str) -> bytes:
    doc = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>{html.escape(title)}</title><style>{_CSS}</style></head><body><main>{body}</main></body></html>')
    return doc.encode('utf-8')


_UPLOAD_JS = """
(function(){
  var f=document.getElementById('form'), go=document.getElementById('go'), err=document.getElementById('err'),
      bar=document.getElementById('bar'), fill=document.getElementById('fill'), files=document.getElementById('files');
  var MAXF=%(maxf)d, MAXB=%(maxb)d, MAXT=%(maxt)d;
  function fail(msg){err.textContent=msg;err.style.display='block';go.disabled=false;go.textContent='Send to the counter';
    bar.style.display='none';window.scrollTo(0,0);}
  f.addEventListener('submit',function(e){
    if(!window.XMLHttpRequest||!window.FormData){return;}           /* very old browser: plain form post */
    e.preventDefault(); err.style.display='none';
    var list=files.files||[], total=0;
    if(!list.length){return fail('Choose at least one file.');}
    if(list.length>MAXF){return fail('Choose up to '+MAXF+' files at a time.');}
    for(var i=0;i<list.length;i++){total+=list[i].size;
      if(list[i].size>MAXB){return fail('"'+list[i].name+'" is larger than '+Math.round(MAXB/1048576)+' MB.');}}
    if(total>MAXT){return fail('These files are too large together. Send fewer at a time.');}
    var x=new XMLHttpRequest(); x.open('POST',f.action,true);
    x.upload.onprogress=function(ev){if(ev.lengthComputable){var p=Math.round(ev.loaded*100/ev.total);
      fill.style.width=p+'%%';go.textContent=p<100?('Uploading… '+p+'%%'):'Checking your files…';}};
    x.onload=function(){
      if(x.status===200){document.open();document.write(x.responseText);document.close();return;}
      var msg='Upload failed. Please try again.';
      try{var d=new DOMParser().parseFromString(x.responseText,'text/html');var p=d.querySelector('.card p');
        if(p){msg=p.textContent;}}catch(_){}
      fail(msg);};
    x.onerror=function(){fail('The connection to the counter was lost. Check you are on the shop Wi-Fi and try again.');};
    go.disabled=true; go.textContent='Uploading…'; bar.style.display='block'; fill.style.width='0%%';
    x.send(new FormData(f));
  });
})();
"""


def upload_page(business: str, token: str, accept: str) -> bytes:
    b = html.escape(business or 'Café Desk')
    duplex = ''.join(f'<option value="{i}">{html.escape(d)}</option>' for i, d in enumerate(print_engine.DUPLEX_CHOICES))
    import print_inbox
    js = _UPLOAD_JS % {'maxf': MAX_FILES_PER_UPLOAD, 'maxb': print_inbox.MAX_FILE_BYTES, 'maxt': MAX_UPLOAD_BYTES - 64 * 1024}
    body = f"""
<div class="brand">{b.upper()} • PRINT FROM YOUR PHONE</div>
<h1>Send files to print</h1>
<p>Choose your PDF, photos or Word documents. Nothing prints until you pay at the counter.</p>
<div id="err" class="card bad" style="display:none" role="alert"></div>
<form id="form" class="card" method="post" action="/upload/{html.escape(token)}" enctype="multipart/form-data">
<label for="files">Files (up to {MAX_FILES_PER_UPLOAD})</label>
<input id="files" name="files" type="file" multiple required accept="{html.escape(accept)}">
<div class="row"><div><label for="copies">Copies</label><input id="copies" name="copies" type="number" min="1" max="{print_engine.MAX_COPIES}" value="1" inputmode="numeric"></div>
<div><label for="color">Colour</label><select id="color" name="color"><option value="bw">Black &amp; white</option><option value="colour">Colour</option></select></div></div>
<label for="duplex">Sides</label><select id="duplex" name="duplex">{duplex}</select>
<label for="pages">Pages (optional)</label><input id="pages" name="pages" placeholder="All pages, or e.g. 1-3, 5" maxlength="60">
<label for="customer">Your name (optional)</label><input id="customer" name="customer" maxlength="40" autocomplete="given-name">
<button id="go" type="submit">Send to the counter</button>
<div id="bar" class="bar" style="display:none"><div id="fill" class="fill"></div></div>
<p class="small">Files are kept only until they are printed and are deleted automatically within a few hours.</p>
</form>
<script>{js}</script>"""
    return _page('Send files to print', body)


def message_page(title: str, text: str, ok: bool = False) -> bytes:
    cls = 'ok' if ok else 'bad'
    back = '' if ok else '<a class="back" href="javascript:history.back()">← Go back</a>'
    return _page(title, f'<h1 class="{cls}">{html.escape(title)}</h1><div class="card"><p>{html.escape(text)}</p>{back}</div>')


def result_page(business: str, code: str, accepted: list, rejected: list, estimate: str = '') -> bytes:
    rows = ''.join(f'<li class="ok">{html.escape(n)} — ' + (f'{p} page(s)' if p else 'pages counted at the counter')
                   + '</li>' for n, p in accepted)
    bad = ''.join(f'<li class="bad">{html.escape(msg)}</li>' for msg in rejected)
    est = f'<p>Estimated price: <b>{html.escape(estimate)}</b> (confirmed at the counter).</p>' if estimate else ''
    body = f"""
<div class="brand">{html.escape((business or 'Café Desk').upper())}</div>
<h1 class="ok">Sent! Your pickup code:</h1>
<div class="card"><div class="code">{html.escape(code)}</div>
<p>Show this code at the counter to print and pay.</p>{est}<ul>{rows}</ul>
{('<p class="bad">Not accepted:</p><ul>' + bad + '</ul>') if bad else ''}</div>
<p class="small">Want to add more files to this order? Go back and send them, then tell staff both codes.</p>"""
    return _page('Your pickup code', body)


# --------------------------------------------------------------------------- server

class PhoneUploadServer:
    def __init__(self, inbox, port: int = DEFAULT_PORT, business=lambda: 'Café Desk', rates=lambda: {},
                 currency=lambda: 'R'):
        self.inbox = inbox
        self.preferred_port = port
        self.port = None
        self.business = business
        self.rates = rates
        self.currency = currency
        self.tokens = TokenRing()
        self.limiter = RateLimiter()
        self.upload_slots = threading.BoundedSemaphore(MAX_PARALLEL_UPLOADS)
        self._httpd = None
        self._thread = None
        self.last_error = ''
        self.preferred_ip = ''          # staff-chosen network for the QR code (several adapters / hotspot)
        self._addr_cache = (0.0, [])

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self):
        if self._httpd:
            return self.port
        last_exc = None
        for port in [self.preferred_port] + [self.preferred_port + i for i in range(1, 10)]:
            try:
                httpd = ThreadingHTTPServer(('0.0.0.0', port), _make_handler(self))
                break
            except OSError as exc:
                last_exc = exc
        else:
            self.last_error = f'No free network port near {self.preferred_port}: {last_exc}'
            raise OSError(self.last_error)
        httpd.daemon_threads = True
        self._httpd, self.port = httpd, port
        self._thread = threading.Thread(target=httpd.serve_forever, name='cafedesk-phone-upload', daemon=True)
        self._thread.start()
        return port

    def stop(self):
        httpd, self._httpd = self._httpd, None
        self.tokens.revoke_all()
        if httpd:
            try:
                httpd.shutdown()
            finally:
                httpd.server_close()
        self._thread = None

    def addresses(self, max_age=30.0) -> list[str]:
        """LAN IPs, cached (host-name lookups can be slow) with the staff-chosen one first."""
        stamp, ips = self._addr_cache
        if not stamp or time.monotonic() - stamp > max_age:
            ips = local_ipv4_addresses()
            self._addr_cache = (time.monotonic(), ips)
        if self.preferred_ip in ips:
            ips = [self.preferred_ip] + [ip for ip in ips if ip != self.preferred_ip]
        return list(ips)

    def urls(self) -> list[str]:
        if not self.port:
            return []
        token = self.tokens.current()
        return [f'http://{ip}:{self.port}/u/{token}' for ip in self.addresses()]

    def plain_addresses(self) -> list[str]:
        return [f'http://{ip}:{self.port}' for ip in self.addresses()] if self.port else []

    # ------------------------------------------------------------------ upload handling
    def handle_upload(self, client_ip: str, fields: dict, files: list) -> tuple[int, bytes]:
        business = self.business() or 'Café Desk'
        if not files:
            return 400, message_page('No file chosen', 'Go back and choose at least one file.')
        if len(files) > MAX_FILES_PER_UPLOAD:
            return 400, message_page('Too many files', f'Send up to {MAX_FILES_PER_UPLOAD} files at a time.')
        try:
            copies = max(1, min(print_engine.MAX_COPIES, int(fields.get('copies') or 1)))
        except ValueError:
            copies = 1
        try:
            duplex = print_engine.DUPLEX_CHOICES[int(fields.get('duplex') or 0)]
        except (ValueError, IndexError):
            duplex = print_engine.DUPLEX_CHOICES[0]
        requested = {'copies': copies, 'color': fields.get('color') == 'colour', 'duplex': duplex,
                     'pages': fields.get('pages', '')}
        try:
            code = self.inbox.new_code()
        except InboxError as exc:
            return 503, message_page('Queue is full', str(exc))
        accepted, rejected, printed, uncounted = [], [], 0, False
        for filename, data in files:
            try:
                job = self.inbox.add_bytes(data, filename, 'phone', code=code,
                                           customer=fields.get('customer', ''), requested=requested)
                accepted.append((job.name, job.pages))
                if not job.pages:            # Office file still converting: priced at the counter
                    uncounted = True
                    continue
                try:
                    printed += print_engine.quote(print_engine.PrintOptions(
                        copies=copies, color=requested['color'], pages=requested['pages']), job.pages).printed_pages
                except ValueError:
                    printed += job.pages * copies
            except InboxError as exc:
                rejected.append(str(exc))
            except Exception:
                rejected.append(f'“{filename[:60]}” could not be read.')
        if not accepted:
            return 400, message_page('Nothing was accepted', ' '.join(rejected) or 'Please try another file.')
        estimate = ''
        try:
            rate = (self.rates() or {}).get('colour' if requested['color'] else 'bw')
            if rate and printed and not uncounted:
                from decimal import Decimal
                estimate = f"{self.currency()} {(Decimal(str(rate[1])) * printed).quantize(Decimal('0.01'))}"
        except Exception:
            estimate = ''
        return 200, result_page(business, code, accepted, rejected, estimate)


IMAGE_MIME_TYPES = ('image/jpeg', 'image/png', 'image/gif', 'image/bmp', 'image/tiff', 'image/webp')


def _accept_attr() -> str:
    # Explicit image types instead of image/*: iPhone Safari then converts HEIC photos to JPEG
    # during upload, which avoids the most common "my photo will not print" problem.
    exts = sorted(print_engine.PRINTABLE_EXTS)
    return ','.join(exts + ['application/pdf', *IMAGE_MIME_TYPES])


def _make_handler(server: PhoneUploadServer):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'CafeDeskPrint/1'
        sys_version = ''
        timeout = REQUEST_TIMEOUT

        def log_message(self, fmt, *args):   # never log customer file names or IPs to stderr
            return

        def _send(self, code: int, body: bytes, ctype='text/html; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Frame-Options', 'DENY')
            if self.close_connection:
                self.send_header('Connection', 'close')     # tell the phone not to reuse a half-read socket
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; form-action 'self'; img-src 'self' data:; base-uri 'none'")
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _client_ok(self) -> bool:
            if not is_lan_address(self.client_address[0]):
                self._send(403, message_page('Not available', 'This page only works on the shop Wi-Fi.'))
                return False
            return True

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._client_ok():
                return
            path = urlsplit(self.path).path
            if path == '/favicon.ico':
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith('/u/'):
                token = path[3:].strip('/')
                if server.tokens.valid(token):
                    return self._send(200, upload_page(server.business(), token, _accept_attr()))
                return self._send(403, message_page('QR code expired',
                                                    'Scan the QR code on the counter screen again.'))
            return self._send(200, message_page('Scan the QR code',
                                                'Scan the QR code on the counter screen to send files to print.'))

        def do_POST(self):
            if not self._client_ok():
                return
            path = urlsplit(self.path).path
            if not path.startswith('/upload/') or not server.tokens.valid(path[8:].strip('/')):
                self.close_connection = True
                return self._send(403, message_page('QR code expired',
                                                    'Scan the QR code on the counter screen again, then resend.'))
            if not server.limiter.allow(self.client_address[0]):
                self.close_connection = True
                return self._send(429, message_page('Please wait', 'Too many uploads from this phone. Try again in a few minutes.'))
            if not server.upload_slots.acquire(blocking=False):
                self.close_connection = True
                return self._send(503, message_page('Counter is busy', 'Other customers are sending files right now. '
                                                    'Please try again in a moment.'))
            try:
                self._receive_upload()
            finally:
                server.upload_slots.release()

        def _receive_upload(self):
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = 0
            if length <= 0:
                self.close_connection = True
                return self._send(411, message_page('Upload failed', 'Please try again.'))
            if length > MAX_UPLOAD_BYTES:
                self.close_connection = True       # the unread body must not be parsed as a new request
                return self._send(413, message_page('Files too large',
                                                    f'Send less than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB at a time.'))
            try:
                body = self.rfile.read(length)
                if len(body) != length:
                    raise InboxError('The upload was interrupted.')
                fields, files = parse_multipart(self.headers.get('Content-Type', ''), body)
                code, page = server.handle_upload(self.client_address[0], fields, files)
            except InboxError as exc:
                code, page = 400, message_page('Upload failed', str(exc))
            except (OSError, socket.timeout):
                return
            except Exception:
                code, page = 500, message_page('Upload failed', 'Something went wrong. Please try again.')
            self._send(code, page)

    return Handler
