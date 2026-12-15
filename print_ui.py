"""Print station screen: phone uploads, USB drives and a held print queue.

The ``PrintStation`` controller lives for the whole session (created at start-up), so
phone uploads and USB drives are noticed even while staff use other tools. The screen
built by ``show_print_station`` is just a view over it.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox

import customtkinter as ctk

import phone_upload
import print_engine
import settings_store
import usb_drives
from app_ui import clear_label_image
from print_inbox import InboxError, PrintInbox, SOURCES

BG = '#101522'; WHITE = '#1B2333'; INK = '#F2F4FA'; MUTED = '#A2ACC5'; GREEN = '#445A86'
GREEN_HOVER = '#536B9D'; LIME = '#B9FF70'; BORDER = '#34415A'; AMBER = '#FFDBA2'; RED = '#E89886'
FONT = 'Segoe UI'
POLL_MS = 2500
NAV_NAME = 'Print station'
NAV_ICON = '⎙'
SOURCE_BADGE = {'phone': '📱', 'usb': '🔌', 'computer': '💻'}


def _clear_image(widget, text=''):
    """CTkLabel(image=None) leaves the old Tk image showing; clear the inner label too."""
    clear_label_image(widget, text)


def current_wifi_name() -> str:
    """Best-effort SSID of this PC's Wi-Fi (Windows), shown on the customer QR poster."""
    if sys.platform != 'win32':
        return ''
    try:
        out = subprocess.run(['netsh', 'wlan', 'show', 'interfaces'], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return ''
    for line in out.splitlines():
        key, _, value = line.partition(':')
        if key.strip().upper() == 'SSID' and value.strip():
            return value.strip()[:40]
    return ''


class PrintStation:
    """Session-wide controller: inbox, phone server and USB polling."""

    def __init__(self, app):
        self.app = app
        prefs = self.prefs()
        self.inbox = PrintInbox(retention_seconds=prefs.get('retention_hours', 2) * 3600, background_convert=True)
        self._business = app.business_name.get() if hasattr(app, 'business_name') else 'Café Desk'
        self._settings_cache = settings_store.load_settings()
        self.server = phone_upload.PhoneUploadServer(
            self.inbox, business=lambda: self._business,
            rates=lambda: print_engine.rates_from_settings(self._settings_cache),
            currency=lambda: str(self._settings_cache.get('currency', 'R')))
        self.drives: list[usb_drives.Drive] = []
        self._known_job_ids = set()
        self._printers_cache = (0.0, [], '')
        # Printing runs on its own worker so staff can keep using every other tool while a long job
        # spools (app.job would mark the whole desk busy). One job at a time, in the order released.
        self._print_queue: queue.Queue = queue.Queue()
        self._print_thread = threading.Thread(target=self._print_loop, name='cafedesk-print', daemon=True)
        self._print_thread.start()
        # Drive detection can block for seconds on a slow or faulty USB stick, so it never runs on the
        # Tk thread: a background poller reports changes through the event queue.
        self._stop = threading.Event()
        self._usb_thread = threading.Thread(target=self._usb_loop, name='cafedesk-usb-watch', daemon=True)
        self._usb_thread.start()
        self.view = None            # set by the open screen: object with refresh_queue()/refresh_drives()
        self.inbox.subscribe(self._on_inbox_change_any_thread)
        self._closed = False
        if prefs.get('phone_autostart'):
            try:
                self.server.start()
            except OSError as exc:
                app.status.set('Phone printing could not start: ' + str(exc))
        app.after(POLL_MS, self._tick)

    # ------------------------------------------------------------------ settings helpers
    def prefs(self) -> dict:
        try:
            return dict(settings_store.load_settings().get('print_prefs') or {})
        except Exception:
            return {}

    def rates(self) -> dict:
        return print_engine.rates_from_settings(self._settings_cache)

    def printers(self, max_age=60.0):
        """(printer names, default printer), cached: enumerating network printers can be slow."""
        stamp, names, default = self._printers_cache
        if time.monotonic() - stamp > max_age or not stamp:
            names, default = print_engine.list_printers(), print_engine.default_printer()
            self._printers_cache = (time.monotonic(), names, default)
        return list(names), default

    def reload_settings(self):
        self._settings_cache = settings_store.load_settings()
        self.inbox.retention_seconds = self.prefs().get('retention_hours', 2) * 3600

    # ------------------------------------------------------------------ events
    def _on_inbox_change_any_thread(self):
        if self._closed:
            return
        try:
            self.app.events.put(('ok', lambda _r: self._inbox_changed(), None))
        except Exception:
            pass

    def _inbox_changed(self):
        if self._closed:
            return
        jobs = self.inbox.jobs()
        new_phone = [j for j in jobs if j.id not in self._known_job_ids and j.source == 'phone']
        self._known_job_ids = {j.id for j in jobs}
        if new_phone:
            codes = ', '.join(sorted({j.code for j in new_phone}))
            self.app.status.set(f'📱 New phone print job • pickup code {codes} • open Print station')
            try:
                self.app.bell()
            except Exception:
                pass
        self.update_nav_badge()
        if self.view:
            try:
                self.view.refresh_queue()
            except tk.TclError:
                self.view = None

    def update_nav_badge(self):
        btn = getattr(self.app, 'nav_buttons', {}).get(NAV_NAME)
        if not btn:
            return
        waiting = self.inbox.count_waiting()
        text = f'{NAV_ICON}   {NAV_NAME}' + (f'  ({waiting})' if waiting else '')
        try:
            btn.configure(text=text)
        except tk.TclError:
            pass

    def _tick(self):
        if self._closed:
            return
        try:
            self._business = self.app.business_name.get()
            if self.inbox.purge_expired():
                self.app.status.set('Old print jobs were deleted automatically (privacy)')
        except Exception:
            pass
        finally:
            try:
                self.app.after(POLL_MS, self._tick)
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ USB watcher (background)
    def _usb_loop(self):
        last = None
        while not self._stop.is_set():
            drives = usb_drives.list_removable_drives()
            if drives != last:
                last = drives
                self._post(lambda d=drives: self._drives_changed(d))
            self._stop.wait(POLL_MS / 1000)

    def _drives_changed(self, drives):
        if self._closed:
            return
        added = [d for d in drives if d not in self.drives]
        first_report = not self.drives and not getattr(self, '_drives_reported', False)
        self.drives = drives
        self._drives_reported = True
        if added and not first_report:
            self.app.status.set(f'🔌 USB drive detected: {added[0].title} • open Print station to print from it')
        if self.view:
            try:
                self.view.refresh_drives()
            except tk.TclError:
                self.view = None

    def _post(self, fn):
        """Run ``fn()`` on the Tk thread (out-of-band event, never disturbs the active app.job)."""
        if not self._closed:
            try:
                self.app.events.put(('ok', lambda _r: fn(), None))
            except Exception:
                pass

    # ------------------------------------------------------------------ print worker (background)
    def submit_print(self, job, options, on_done):
        """Queue a print. ``on_done(result_or_None, error_text)`` runs on the Tk thread."""
        self.inbox.mark(job.id, 'printing')
        self._print_queue.put((job.id, options, on_done))

    def _print_loop(self):
        while True:
            item = self._print_queue.get()
            if item is None:
                return
            job_id, options, on_done = item
            job = self.inbox.get(job_id)
            if job is None:
                continue
            try:
                result = print_engine.print_file(job.path, job.kind, job.pages, options, job_name=f'Café Desk {job.code}')
                error = ''
            except print_engine.PrintError as exc:
                result, error = None, str(exc)
            except Exception as exc:     # driver/spooler failures must reach staff, not vanish in a thread
                result, error = None, f'Printing failed: {exc}'
            if error:
                self.inbox.mark(job_id, 'failed', error)
            self._post(lambda r=result, e=error: on_done(r, e))

    def busy_printing(self) -> bool:
        return any(j.status == 'printing' for j in self.inbox.jobs())

    def shutdown(self):
        self._closed = True
        self._stop.set()
        self._print_queue.put(None)
        try:
            self.server.stop()
        except Exception:
            pass
        try:
            self.inbox.close()
        except Exception:
            pass


def get_station(app) -> PrintStation:
    station = getattr(app, 'print_station', None)
    if station is None:
        station = PrintStation(app)
        app.print_station = station
    return station


# ============================================================================ screen

def show_print_station(app, parent, card, label, button, entry):
    station = get_station(app)
    station.reload_settings()
    app.heading(parent, NAV_NAME,
                'Customers send files from their phone (scan the QR code) or plug in a USB drive. Jobs wait here '
                'until you print them; the price is added to Receipts and the file is deleted after printing.')
    view = _PrintStationView(app, station, parent, card, label, button, entry)
    station.view = view
    station.update_nav_badge()


class _PrintStationView:
    def __init__(self, app, station, parent, card, label, button, entry):
        self.app, self.station, self.parent = app, station, parent
        self.card, self.label, self.button, self.entry = card, label, button, entry
        self.filter_code = ''
        self.usb_files: list[usb_drives.FoundFile] = []
        self.qr_photo = None
        self._build_queue()
        self._build_phone()
        self._build_usb()
        self._build_local()
        self._build_settings()
        self.refresh_queue()
        self.refresh_drives()
        self.refresh_phone()

    # ------------------------------------------------------------------ queue
    def _build_queue(self):
        box = self.card(self.parent)
        box.pack(fill='x', pady=(0, 12))
        head = ctk.CTkFrame(box, fg_color='transparent')
        head.pack(fill='x', padx=20, pady=(16, 4))
        self.label(head, 'Print queue', size=16, bold=True).pack(side='left')
        self.queue_summary = self.label(head, '', size=12, color=MUTED)
        self.queue_summary.pack(side='left', padx=12)
        self.button(head, 'Clear queue', self._clear_queue, ghost=True, width=110).pack(side='right')
        find = ctk.CTkFrame(box, fg_color='transparent')
        find.pack(fill='x', padx=20, pady=(4, 6))
        self.label(find, 'Pickup code', size=12, bold=True, color=MUTED).pack(side='left', padx=(0, 8))
        self.code_entry = self.entry(find, '4-digit code', width=130)
        self.code_entry.pack(side='left', padx=(0, 8))
        self.code_entry.bind('<Return>', lambda _e: self._apply_filter())
        self.button(find, 'Find', self._apply_filter, width=80).pack(side='left', padx=(0, 6))
        self.button(find, 'Show all', self._clear_filter, secondary=True, width=90).pack(side='left')
        self.queue_rows = ctk.CTkFrame(box, fg_color='#0E1524', corner_radius=10, border_width=1, border_color=BORDER)
        self.queue_rows.pack(fill='x', padx=20, pady=(6, 8))
        self.label(box, 'Files are deleted as soon as they are printed or removed, and automatically after the retention '
                        'time below. Next customer does not clear other customers’ waiting phone jobs.',
                   size=11, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 14))

    def _apply_filter(self):
        self.filter_code = ''.join(ch for ch in self.code_entry.get() if ch.isdigit())[:6]
        self.refresh_queue()
        if self.filter_code and not self.station.inbox.find_code(self.filter_code):
            messagebox.showinfo('Pickup code', f'No waiting job has code {self.filter_code}.', parent=self.app)

    def _clear_filter(self):
        self.filter_code = ''
        try:
            self.code_entry.delete(0, 'end')
        except tk.TclError:
            pass
        self.refresh_queue()

    def _clear_queue(self):
        if not self.station.inbox.jobs():
            return
        if not messagebox.askyesno('Clear print queue?', 'Delete every waiting print job and its file?', parent=self.app):
            return
        self.station.inbox.clear()

    def refresh_queue(self):
        if not self.queue_rows.winfo_exists():
            raise tk.TclError('view closed')
        for child in self.queue_rows.winfo_children():
            child.destroy()
        jobs = self.station.inbox.jobs()
        waiting = sum(1 for j in jobs if j.status != 'printed')
        self.queue_summary.configure(text=f'{waiting} job(s) waiting' if waiting else 'Empty')
        shown = [j for j in jobs if not self.filter_code or j.code == self.filter_code]
        if not shown:
            msg = (f'No jobs with code {self.filter_code}.' if self.filter_code else
                   'No files yet. Start phone printing below, plug in a USB drive, or add files from this PC.')
            self.label(self.queue_rows, msg, size=12, color=MUTED).pack(anchor='w', padx=14, pady=14)
            return
        for job in shown:
            self._queue_row(job)

    def _queue_row(self, job):
        row = ctk.CTkFrame(self.queue_rows, fg_color='#141D2F', corner_radius=8)
        row.pack(fill='x', padx=8, pady=4)
        left = ctk.CTkFrame(row, fg_color='transparent')
        left.pack(side='left', fill='x', expand=True, padx=10, pady=8)
        title = f"{SOURCE_BADGE.get(job.source, '')} {job.name}"
        self.label(left, title, size=13, bold=True).pack(anchor='w')
        req = job.requested or {}
        bits = [f'Code {job.code}', f'{job.pages} page(s)' if job.pages else 'pages not counted yet',
                SOURCES.get(job.source, job.source),
                datetime.fromtimestamp(job.created).strftime('%H:%M')]
        if job.customer:
            bits.insert(1, job.customer)
        if req:
            bits.append('asked: ' + ', '.join(filter(None, [
                f"{req.get('copies', 1)}×",
                'colour' if req.get('color') else 'B&W',
                (req.get('duplex') or '').replace('Two-sided ', '2-sided ').replace('One-sided', '1-sided'),
                f"pages {req['pages']}" if req.get('pages') else ''])))
        if job.converted_from and job.kind == 'pdf':
            bits.append(f'converted from {job.converted_from.upper()}')
        self.label(left, '  •  '.join(bits), size=11, color=MUTED).pack(anchor='w')
        if job.status == 'failed' and job.error:
            prefix = 'Last attempt failed: ' if job.kind != 'office' else 'Could not convert: '
            self.label(left, prefix + job.error, size=11, color=RED, wraplength=520, justify='left').pack(anchor='w')
        if job.status in ('printing', 'converting'):
            text = 'Printing…' if job.status == 'printing' else f'Converting {job.converted_from.upper()} to PDF…'
            self.label(row, text, size=12, bold=True, color=LIME if job.status == 'printing' else AMBER).pack(
                side='right', padx=12)
            return
        self.button(row, 'Remove', lambda j=job: self._remove(j), ghost=True, width=80).pack(side='right', padx=(4, 10))
        if job.printable:
            self.button(row, 'Print…', lambda j=job: open_print_dialog(self.app, self.station, j), width=90).pack(side='right')

    def _remove(self, job):
        if messagebox.askyesno('Remove job?', f'Delete “{job.name}” (code {job.code}) without printing?', parent=self.app):
            self.station.inbox.remove(job.id)

    # ------------------------------------------------------------------ phone
    def _build_phone(self):
        box = self.card(self.parent)
        box.pack(fill='x', pady=(0, 12))
        self.label(box, '📱  Print from phone (Wi-Fi)', size=16, bold=True).pack(anchor='w', padx=20, pady=(16, 4))
        self.label(box, 'Customers scan the QR code with the phone camera, choose files and get a pickup code. No app is '
                        'needed. The phone must be on the same Wi-Fi as this computer.',
                   size=12, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 8))
        body = ctk.CTkFrame(box, fg_color='transparent')
        body.pack(fill='x', padx=20, pady=(0, 6))
        self.qr_label = ctk.CTkLabel(body, text='', width=210, height=210, fg_color='#0E1524', corner_radius=10)
        self.qr_label.pack(side='left', padx=(0, 16), pady=4)
        right = ctk.CTkFrame(body, fg_color='transparent')
        right.pack(side='left', fill='both', expand=True)
        self.phone_state = self.label(right, '', size=13, bold=True)
        self.phone_state.pack(anchor='w', pady=(4, 4))
        self.phone_addr = self.label(right, '', size=12, color=MUTED, wraplength=500, justify='left')
        self.phone_addr.pack(anchor='w', pady=(0, 8))
        btns = ctk.CTkFrame(right, fg_color='transparent')
        btns.pack(anchor='w', pady=(0, 6))
        self.phone_toggle = self.button(btns, 'Start phone printing', self._toggle_phone, width=190)
        self.phone_toggle.pack(side='left', padx=(0, 8))
        self.button(btns, 'Show QR to customers', self._show_poster, secondary=True, width=180).pack(side='left', padx=(0, 8))
        self.net_row = ctk.CTkFrame(right, fg_color='transparent')
        self.net_row.pack(anchor='w', pady=(0, 6))
        tools = ctk.CTkFrame(right, fg_color='transparent')
        tools.pack(anchor='w', pady=(0, 6))
        if sys.platform == 'win32':
            self.button(tools, 'Allow through firewall', self._allow_firewall, ghost=True, width=170).pack(side='left', padx=(0, 8))
            self.button(tools, 'Mobile hotspot settings', self._open_hotspot, ghost=True, width=180).pack(side='left', padx=(0, 8))
        auto = ctk.BooleanVar(value=bool(self.station.prefs().get('phone_autostart')))
        ctk.CTkCheckBox(tools, text='Start automatically when Café Desk opens', variable=auto,
                        command=lambda: self._save_autostart(auto)).pack(side='left')
        self.label(box, 'If phones cannot open the page: 1) press “Allow through firewall” once (Windows asks for '
                        'permission); 2) make sure the phone is on the same Wi-Fi and not a “guest” Wi-Fi, which blocks '
                        'devices from seeing each other. No router? Turn on Windows Mobile hotspot and let customers join '
                        'it, then pick the hotspot network for the QR code. The QR code changes every few minutes, so '
                        'photos of old codes stop working.',
                   size=11, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 14))
        self._schedule_qr_refresh()

    def _schedule_qr_refresh(self):
        def again():
            try:
                if self.qr_label.winfo_exists():
                    if self.station.server.running:
                        self.refresh_phone()
                    self.app.after(60000, again)
            except tk.TclError:
                pass
        self.app.after(60000, again)

    def refresh_phone(self):
        server = self.station.server
        if server.running:
            urls = server.urls()
            if urls:
                img = phone_upload.qr_image(urls[0], box=6, border=3)
                self.qr_photo = ctk.CTkImage(light_image=img, dark_image=img, size=(200, 200))
                self.qr_label.configure(image=self.qr_photo, text='')
                others = server.plain_addresses()
                self.phone_state.configure(text='● Phone printing is ON', text_color=LIME)
                self.phone_addr.configure(text='Or type this address in the phone browser:\n' + others[0])
            else:
                _clear_image(self.qr_label, 'No network')
                self.phone_state.configure(text='● Running, but this PC has no network address', text_color=AMBER)
                self.phone_addr.configure(text='Connect this computer to the shop Wi-Fi or router, or turn on Mobile hotspot.')
            self.phone_toggle.configure(text='Stop phone printing')
            self._refresh_network_choice()
        else:
            for child in self.net_row.winfo_children():
                child.destroy()
            self.qr_photo = None
            _clear_image(self.qr_label, 'QR code appears\nwhen started')
            self.phone_state.configure(text='○ Phone printing is OFF', text_color=MUTED)
            self.phone_addr.configure(text='Start it to show the QR code for customers.')
            self.phone_toggle.configure(text='Start phone printing')

    def _refresh_network_choice(self):
        """Several adapters (Wi-Fi, cable, hotspot, VPN): let staff choose which one the QR code uses."""
        for child in self.net_row.winfo_children():
            child.destroy()
        server = self.station.server
        ips = server.addresses()
        if len(ips) < 2:
            return

        def title(ip):
            return f'{ip}  (Mobile hotspot)' if ip.startswith('192.168.137.') else ip

        titles = {title(ip): ip for ip in ips}
        self.label(self.net_row, 'QR code network:', size=12, color=MUTED).pack(side='left', padx=(0, 8))
        var = ctk.StringVar(value=title(ips[0]))

        def choose(value):
            server.preferred_ip = titles.get(value, '')
            self.refresh_phone()

        ctk.CTkOptionMenu(self.net_row, values=list(titles), variable=var, command=choose, width=240).pack(side='left')

    def _allow_firewall(self):
        """Add one inbound Windows Firewall rule for the phone-printing ports (asks for admin permission)."""
        base = phone_upload.DEFAULT_PORT
        rule = 'Cafe Desk phone printing'
        # Local subnet only: phones on the shop Wi-Fi can connect, the wider internet cannot.
        args = (f'/c netsh advfirewall firewall delete rule name="{rule}" >nul 2>&1 & '
                f'netsh advfirewall firewall add rule name="{rule}" dir=in action=allow protocol=TCP '
                f'localport={base}-{base + 9} remoteip=localsubnet profile=any')
        try:
            import ctypes
            rc = ctypes.windll.shell32.ShellExecuteW(None, 'runas', 'cmd.exe', args, None, 0)
        except (AttributeError, OSError) as exc:
            return messagebox.showerror('Firewall', f'Could not open the Windows permission prompt:\n{exc}', parent=self.app)
        if rc <= 32:
            return messagebox.showinfo('Firewall not changed', 'Windows did not allow the change (permission was '
                                       'declined). Ask the computer administrator to press this button.', parent=self.app)
        messagebox.showinfo('Firewall updated', 'Phones on the shop Wi-Fi can now reach phone printing. '
                            'Scan the QR code again to test.', parent=self.app)

    def _toggle_phone(self):
        server = self.station.server
        try:
            if server.running:
                server.stop()
                self.app.status.set('Phone printing stopped')
            else:
                port = server.start()
                self.app.status.set(f'Phone printing started on port {port}')
        except OSError as exc:
            messagebox.showerror('Phone printing', f'Could not start phone printing:\n{exc}', parent=self.app)
        self.refresh_phone()

    def _save_autostart(self, var):
        if not self.app.require_staff():
            var.set(not var.get())
            return
        try:
            settings_store.save_print_prefs({'phone_autostart': bool(var.get())})
        except (ValueError, OSError) as exc:
            messagebox.showerror('Could not save', str(exc), parent=self.app)

    def _open_hotspot(self):
        try:
            os.startfile('ms-settings:network-mobilehotspot')   # type: ignore[attr-defined]
        except (OSError, AttributeError):
            messagebox.showinfo('Mobile hotspot', 'Open Settings → Network & internet → Mobile hotspot.', parent=self.app)

    def _show_poster(self):
        server = self.station.server
        if not server.running:
            if not messagebox.askyesno('Phone printing is off', 'Start phone printing now?', parent=self.app):
                return
            self._toggle_phone()
            if not server.running:
                return
        urls = server.urls()
        if not urls:
            return messagebox.showwarning('No network', 'This computer has no network address yet.', parent=self.app)
        win = ctk.CTkToplevel(self.app)
        win.title('Print from your phone')
        win.configure(fg_color='#FFFFFF')
        h_win = min(700, max(560, win.winfo_screenheight() - 90))
        win.geometry(f'580x{h_win}')
        win.minsize(520, 560)
        win.transient(self.app)
        ctk.CTkLabel(win, text=self.app.business_name.get(), text_color='#101522',
                     font=ctk.CTkFont(family=FONT, size=24, weight='bold')).pack(pady=(20, 4))
        ctk.CTkLabel(win, text='Print from your phone', text_color='#2A3550',
                     font=ctk.CTkFont(family=FONT, size=18, weight='bold')).pack(pady=(0, 8))
        holder = {}

        def draw():
            try:
                if not win.winfo_exists():
                    return
            except tk.TclError:
                return
            current = server.urls()
            if current:
                img = phone_upload.qr_image(current[0], box=9, border=4)
                holder['img'] = ctk.CTkImage(light_image=img, dark_image=img, size=(340, 340))
                qr.configure(image=holder['img'])
            win.after(60000, draw)

        qr = ctk.CTkLabel(win, text='')
        qr.pack(pady=6)
        wifi = current_wifi_name()
        steps = (f'1. Join the Wi-Fi “{wifi}”\n' if wifi else '1. Join the shop Wi-Fi\n') + \
                '2. Open the camera and scan the code\n3. Choose your files and tap Send\n4. Show your pickup code at the counter'
        ctk.CTkLabel(win, text=steps, text_color='#101522', justify='left',
                     font=ctk.CTkFont(family=FONT, size=17)).pack(pady=(10, 6))
        ctk.CTkLabel(win, text=server.plain_addresses()[0] if server.plain_addresses() else '',
                     text_color='#55607A', font=ctk.CTkFont(family=FONT, size=13)).pack()
        draw()

    # ------------------------------------------------------------------ USB
    def _build_usb(self):
        box = self.card(self.parent)
        box.pack(fill='x', pady=(0, 12))
        self.label(box, '🔌  Print from USB flash drive', size=16, bold=True).pack(anchor='w', padx=20, pady=(16, 4))
        self.label(box, 'Plug in the customer’s flash drive. Only PDFs, pictures and Office documents are listed, and nothing '
                        'on the drive is opened or run automatically. Click a file to preview it here. Chosen files are '
                        'copied, so the drive can be removed right away.',
                   size=12, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 8))
        self.drive_bar = ctk.CTkFrame(box, fg_color='transparent')
        self.drive_bar.pack(fill='x', padx=20, pady=(0, 6))
        split = ctk.CTkFrame(box, fg_color='transparent')
        split.pack(fill='x', padx=20, pady=(4, 6))
        frame = ctk.CTkFrame(split, fg_color='#121A29', corner_radius=10, border_width=1, border_color=BORDER)
        frame.pack(side='left', fill='both', expand=True, padx=(0, 10))
        self.usb_list = tk.Listbox(frame, height=16, font=(FONT, 11), bg='#121A29', fg=INK, selectbackground='#405270',
                                   selectforeground='#FFFFFF', relief='flat', highlightthickness=0,
                                   exportselection=False, selectmode='extended', activestyle='none')
        scroll = tk.Scrollbar(frame, orient='vertical', command=self.usb_list.yview)
        self.usb_list.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y', pady=10, padx=(0, 6))
        self.usb_list.pack(side='left', fill='both', expand=True, padx=(10, 0), pady=10)
        self.usb_list.bind('<<ListboxSelect>>', lambda _e: self._schedule_usb_preview())
        self.usb_list.bind('<Double-Button-1>', lambda _e: self._add_usb_selected())
        self.usb_list.bind('<Return>', lambda _e: self._add_usb_selected())
        self._build_usb_preview(split)
        row = ctk.CTkFrame(box, fg_color='transparent')
        row.pack(fill='x', padx=20, pady=(0, 6))
        self.button(row, 'Add selected to print queue', self._add_usb_selected, width=220).pack(side='left', padx=(0, 8))
        self.button(row, 'Browse a folder…', self._browse_folder, ghost=True, width=140).pack(side='left', padx=(0, 8))
        self.usb_note = self.label(row, '', size=11, color=MUTED)
        self.usb_note.pack(side='left')
        scan_var = ctk.BooleanVar(value=bool(self.station.prefs().get('defender_scan')))
        if sys.platform == 'win32':
            ctk.CTkCheckBox(box, text='Check USB files with Microsoft Defender before adding (slower)', variable=scan_var,
                            command=lambda: self._save_scan_pref(scan_var)).pack(anchor='w', padx=20, pady=(2, 14))
        else:
            self.label(box, '', size=4).pack(pady=(0, 8))

    # ------------------------------------------------------------------ USB preview
    def _build_usb_preview(self, parent):
        self._preview_gen = 0
        self._preview_after = None
        self._preview_info = None
        self._preview_photo = None
        panel = ctk.CTkFrame(parent, fg_color='#0E1524', corner_radius=10, border_width=1, border_color=BORDER, width=310)
        panel.pack(side='right', fill='y')
        top = ctk.CTkFrame(panel, fg_color='transparent')
        top.pack(fill='x', padx=12, pady=(10, 4))
        self.pv_badge = ctk.CTkLabel(top, text='', width=58, height=26, corner_radius=6, fg_color='#26324A',
                                     text_color='#FFFFFF', font=ctk.CTkFont(family=FONT, size=12, weight='bold'))
        self.pv_badge.pack(side='left')
        self.pv_type = self.label(top, 'Preview', size=12, bold=True, color=MUTED)
        self.pv_type.pack(side='left', padx=8)
        self.pv_image = ctk.CTkLabel(panel, text='Click a file in the list\nto preview it here', width=286, height=386,
                                     fg_color='#141D2F', corner_radius=8, text_color=MUTED,
                                     font=ctk.CTkFont(family=FONT, size=12))
        self.pv_image.pack(padx=12, pady=4)
        nav = ctk.CTkFrame(panel, fg_color='transparent')
        nav.pack(fill='x', padx=12, pady=(2, 2))
        self.pv_prev = ctk.CTkButton(nav, text='◀', width=36, height=28, command=lambda: self._usb_preview_page(-1),
                                     fg_color=GREEN, hover_color=GREEN_HOVER)
        self.pv_prev.pack(side='left')
        self.pv_page = ctk.CTkLabel(nav, text='', text_color=INK, font=ctk.CTkFont(family=FONT, size=12, weight='bold'))
        self.pv_page.pack(side='left', expand=True)
        self.pv_next = ctk.CTkButton(nav, text='▶', width=36, height=28, command=lambda: self._usb_preview_page(1),
                                     fg_color=GREEN, hover_color=GREEN_HOVER)
        self.pv_next.pack(side='right')
        self.pv_name = ctk.CTkLabel(panel, text='', text_color=INK, wraplength=286, justify='left', anchor='w',
                                    font=ctk.CTkFont(family=FONT, size=13, weight='bold'))
        self.pv_name.pack(fill='x', padx=12, pady=(4, 0))
        self.pv_details = ctk.CTkLabel(panel, text='', text_color=MUTED, wraplength=286, justify='left', anchor='w',
                                       font=ctk.CTkFont(family=FONT, size=11))
        self.pv_details.pack(fill='x', padx=12)
        self.pv_warn = ctk.CTkLabel(panel, text='', text_color=AMBER, wraplength=286, justify='left', anchor='w',
                                    font=ctk.CTkFont(family=FONT, size=11, weight='bold'))
        self.pv_warn.pack(fill='x', padx=12, pady=(2, 0))
        btns = ctk.CTkFrame(panel, fg_color='transparent')
        btns.pack(fill='x', padx=12, pady=(6, 12))
        self.pv_enlarge = ctk.CTkButton(btns, text='🔍 Enlarge', width=110, height=32, command=self._usb_enlarge,
                                        fg_color='transparent', border_width=1, border_color=BORDER)
        self.pv_enlarge.pack(side='left')
        self.pv_add = ctk.CTkButton(btns, text='Add & print…', width=150, height=32, command=self._add_usb_selected,
                                    fg_color=LIME, hover_color='#A9EB65', text_color='#142018',
                                    font=ctk.CTkFont(family=FONT, size=12, weight='bold'))
        self.pv_add.pack(side='right')
        self._show_usb_preview(None)

    def _selected_usb_files(self):
        return [self.usb_files[i] for i in self.usb_list.curselection() if i < len(self.usb_files)]

    def _schedule_usb_preview(self, page_index=0, delay=180):
        """Debounced: arrowing quickly through the list only renders the file you stop on."""
        if self._preview_after:
            try:
                self.app.after_cancel(self._preview_after)
            except (tk.TclError, ValueError):
                pass
        self._preview_after = self.app.after(delay, lambda: self._load_usb_preview(page_index))

    def _load_usb_preview(self, page_index=0):
        self._preview_after = None
        try:
            if not self.pv_image.winfo_exists() or not self.usb_list.winfo_exists():
                return
        except tk.TclError:
            return
        picks = self._selected_usb_files()
        if not picks:
            return self._show_usb_preview(None)
        found = picks[-1] if len(picks) > 1 else picks[0]
        self._preview_gen += 1
        gen = self._preview_gen
        tag, desc, group = usb_drives.file_type(found.name)
        self.pv_badge.configure(text=tag, fg_color=usb_drives.TYPE_COLOURS.get(group, '#26324A'))
        self.pv_type.configure(text=desc)
        _clear_image(self.pv_image, 'Loading preview…')
        self.pv_name.configure(text=found.name)
        self.pv_details.configure(text='')
        self.pv_warn.configure(text='')
        if len(picks) > 1:
            self.pv_warn.configure(text=f'{len(picks)} files selected — showing the last one.', text_color=MUTED)
        station = self.station

        def work():
            try:
                result = usb_drives.inspect_file(found.path, page_index)
            except Exception as exc:     # never let a bad file kill the worker silently
                result = usb_drives.FileInfo(found.path, found.name, tag, desc, group, found.size, found.modified,
                                             problems=[f'Could not preview this file: {exc}'])
            if not station._closed:
                station.app.events.put(('ok', lambda info: self._usb_preview_ready(gen, info, len(picks)), result))

        threading.Thread(target=work, name='cafedesk-usb-preview', daemon=True).start()

    def _usb_preview_ready(self, gen, info, selected_count):
        try:
            if gen != self._preview_gen or not self.pv_image.winfo_exists():
                return
        except tk.TclError:
            return
        self._show_usb_preview(info, selected_count)

    def _show_usb_preview(self, info, selected_count=1):
        self._preview_info = info
        if info is None:
            self.pv_badge.configure(text='—', fg_color='#26324A')
            self.pv_type.configure(text='Preview')
            _clear_image(self.pv_image, 'Click a file in the list\nto preview it here')
            for w in (self.pv_name, self.pv_details, self.pv_warn, self.pv_page):
                w.configure(text='')
            for b in (self.pv_prev, self.pv_next, self.pv_enlarge, self.pv_add):
                b.configure(state='disabled')
            return
        self.pv_badge.configure(text=info.tag, fg_color=usb_drives.TYPE_COLOURS.get(info.group, '#26324A'))
        self.pv_type.configure(text=info.description)
        self.pv_name.configure(text=info.name)
        if info.thumbnail is not None:
            img = info.thumbnail
            self._preview_photo = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
            self.pv_image.configure(image=self._preview_photo, text='')
        elif info.snippet:
            _clear_image(self.pv_image, info.snippet)
            self.pv_image.configure(text_color=INK, wraplength=260, justify='left')
        else:
            big = {'word': '📝', 'excel': '📊', 'slides': '📽', 'pdf': '📄', 'image': '🖼'}.get(info.group, '📁')
            _clear_image(self.pv_image, f'{big}\n\n{info.description}\n(no picture preview)')
            self.pv_image.configure(text_color=MUTED)
        if info.thumbnail is not None:
            self.pv_image.configure(text_color=MUTED)
        details = []
        if info.pages:
            details.append(f'{info.pages} page(s)' if info.kind == 'pdf' else
                           (f'{info.pages} frame(s)' if info.pages > 1 else 'Single picture'))
        if info.thumbnail is not None:
            w, h = info.thumbnail.size
            details.append('Landscape' if w > h else 'Portrait')
        details.append(usb_drives.human_size(info.size))
        if info.modified:
            details.append('saved ' + datetime.fromtimestamp(info.modified).strftime('%d %b %Y %H:%M'))
        folder = os.path.dirname(info.path)
        self.pv_details.configure(text='  •  '.join(details) + f'\nFolder: {folder}')
        warn = info.problems or info.notes
        if selected_count > 1:
            warn = [f'{selected_count} files selected — showing the last one.'] + list(warn)
        self.pv_warn.configure(text='\n'.join(warn), text_color=RED if info.problems else MUTED)
        multi = bool(info.pages and info.pages > 1)
        self.pv_page.configure(text=f'Page {info.page_index + 1} of {info.pages}' if info.pages else '')
        self.pv_prev.configure(state='normal' if multi and info.page_index > 0 else 'disabled')
        self.pv_next.configure(state='normal' if multi and info.page_index < info.pages - 1 else 'disabled')
        self.pv_enlarge.configure(state='normal' if info.thumbnail is not None else 'disabled')
        printable = info.kind is not None and not info.problems
        self.pv_add.configure(state='normal' if printable else 'disabled')

    def _usb_preview_page(self, step):
        info = self._preview_info
        if not info or not info.pages:
            return
        target = max(0, min(info.page_index + step, info.pages - 1))
        if target != info.page_index:
            self._schedule_usb_preview(target, delay=0)

    def _usb_enlarge(self):
        info = self._preview_info
        if not info or info.thumbnail is None:
            return
        win = ctk.CTkToplevel(self.app)
        win.title(f'Preview — {info.name}')
        win.configure(fg_color=BG)
        h_win = min(860, max(580, win.winfo_screenheight() - 90))
        win.geometry(f'800x{h_win}')
        win.minsize(640, 560)
        win.transient(self.app)
        win.after(150, win.lift)
        state = {'page': info.page_index, 'photo': None}
        holder = ctk.CTkLabel(win, text='Loading…', text_color=MUTED)
        holder.pack(fill='both', expand=True, padx=16, pady=(16, 6))
        bar = ctk.CTkFrame(win, fg_color='transparent')
        bar.pack(fill='x', padx=16, pady=(0, 14))
        page_lbl = ctk.CTkLabel(bar, text='', text_color=INK, font=ctk.CTkFont(family=FONT, size=13, weight='bold'))

        def render():
            try:
                if not win.winfo_exists():
                    return
            except tk.TclError:
                return
            page = state['page']
            page_lbl.configure(text=f'Page {page + 1} of {info.pages}' if info.pages else '')
            _clear_image(holder, 'Loading…')

            def work():
                try:
                    img = print_engine.preview_image(info.path, info.kind, page, max_size=(780, 880), dpi=110)
                except Exception as exc:
                    img = exc
                if not self.station._closed:
                    self.app.events.put(('ok', lambda r: show(page, r), img))

            threading.Thread(target=work, name='cafedesk-usb-enlarge', daemon=True).start()

        def show(page, img):
            try:
                if not win.winfo_exists() or page != state['page']:
                    return
            except tk.TclError:
                return
            if isinstance(img, Exception) or img is None:
                _clear_image(holder, f'No preview: {img}' if img is not None else 'No preview')
                return
            state['photo'] = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
            holder.configure(image=state['photo'], text='')

        def go(step):
            state['page'] = max(0, min(state['page'] + step, (info.pages or 1) - 1))
            render()

        ctk.CTkButton(bar, text='◀ Previous', width=110, command=lambda: go(-1), fg_color=GREEN,
                      hover_color=GREEN_HOVER).pack(side='left')
        page_lbl.pack(side='left', expand=True)
        ctk.CTkButton(bar, text='Close', width=90, command=win.destroy, fg_color='transparent', border_width=1,
                      border_color=BORDER).pack(side='right', padx=(8, 0))
        ctk.CTkButton(bar, text='Next ▶', width=110, command=lambda: go(1), fg_color=GREEN,
                      hover_color=GREEN_HOVER).pack(side='right')
        win.bind('<Left>', lambda _e: go(-1))
        win.bind('<Right>', lambda _e: go(1))
        win.bind('<Escape>', lambda _e: win.destroy())
        render()

    def refresh_drives(self):
        if not self.drive_bar.winfo_exists():
            raise tk.TclError('view closed')
        for child in self.drive_bar.winfo_children():
            child.destroy()
        drives = self.station.drives
        listing = getattr(self, '_listing_root', None)
        if listing and listing.get('usb') and listing['root'] not in {d.root for d in drives}:
            self._clear_usb_listing()          # the drive being shown was unplugged
        if not drives:
            self.label(self.drive_bar, 'No USB drive detected. Plug one in — it appears here within a few seconds. '
                                       'External hard drive or other folder? Use “Browse a folder…”.',
                       size=12, color=MUTED, wraplength=600, justify='left').pack(side='left')
            return
        for d in drives:
            self.button(self.drive_bar, f'Show files on {d.title}', lambda dr=d: self._scan_drive(dr),
                        secondary=True, width=220).pack(side='left', padx=(0, 8))
        if len(drives) == 1 and not self.usb_files:
            self._scan_drive(drives[0])

    def _clear_usb_listing(self):
        self._listing_root = None
        self.usb_files = []
        self.usb_list.delete(0, 'end')
        self.usb_note.configure(text='')
        self._preview_gen += 1
        self._show_usb_preview(None)

    def _browse_folder(self):
        folder = filedialog.askdirectory(parent=self.app, title='Choose a folder to list printable files from')
        if folder:
            self._scan_drive(usb_drives.Drive(folder, os.path.basename(folder.rstrip('/\\')) or folder), usb=False)

    def _scan_drive(self, drive, usb=True):
        if self.app.busy:
            return messagebox.showinfo('Please wait', 'Another task is still running. Try again in a moment.',
                                       parent=self.app)
        self._listing_root = {'root': drive.root, 'usb': usb}
        self.usb_note.configure(text=f'Looking for printable files on {drive.title}…')

        def done(result):
            files, truncated = result
            try:
                if not self.usb_list.winfo_exists():
                    return
            except tk.TclError:
                return
            self.usb_files = files
            self.usb_list.delete(0, 'end')
            for f in files:
                tag = usb_drives.file_type(f.name)[0]
                where = f' — {f.folder}' if f.folder else ''
                when = datetime.fromtimestamp(f.modified).strftime('%d %b %H:%M')
                self.usb_list.insert('end', f'[{tag}]  {f.name}{where}   ({usb_drives.human_size(f.size)}, {when})')
            self._show_usb_preview(None)
            if files:
                self.usb_list.selection_set(0)
                self.usb_list.activate(0)
                self._schedule_usb_preview()
            note = f'{len(files)} printable file(s) on {drive.title}'
            if truncated:
                note += ' • showing the newest files only'
            if not files:
                note = f'No PDFs, pictures or Office documents found on {drive.title}.'
            self.usb_note.configure(text=note)

        self.app.job(f'Reading USB drive {drive.title}…', lambda: usb_drives.scan_printable(drive.root), done, timeout=60)

    def _save_scan_pref(self, var):
        try:
            settings_store.save_print_prefs({'defender_scan': bool(var.get())})
        except (ValueError, OSError) as exc:
            messagebox.showerror('Could not save', str(exc), parent=self.app)

    def _add_usb_selected(self):
        picks = self._selected_usb_files()
        if not picks:
            return messagebox.showinfo('USB files', 'Select one or more files in the list first.', parent=self.app)
        scan = bool(self.station.prefs().get('defender_scan')) and sys.platform == 'win32'
        _add_paths_in_background(self.app, self.station, [f.path for f in picks], 'usb', scan=scan)

    # ------------------------------------------------------------------ local files
    def _build_local(self):
        box = self.card(self.parent)
        box.pack(fill='x', pady=(0, 12))
        self.label(box, '💻  Add files from this computer', size=16, bold=True).pack(anchor='w', padx=20, pady=(16, 4))
        self.label(box, 'For files received by Bluetooth, e-mail or WhatsApp Desktop (usually in Downloads).',
                   size=12, color=MUTED).pack(anchor='w', padx=20, pady=(0, 8))
        self.button(box, 'Choose files to print…', self._choose_local, secondary=True, width=200).pack(anchor='w', padx=20, pady=(0, 16))

    def _choose_local(self):
        patterns = ' '.join('*' + e for e in sorted(print_engine.PRINTABLE_EXTS))
        paths = filedialog.askopenfilenames(parent=self.app, title='Choose files to print',
                                            filetypes=[('Printable files', patterns), ('PDF', '*.pdf')])
        if paths:
            _add_paths_in_background(self.app, self.station, list(paths), 'computer')

    # ------------------------------------------------------------------ settings
    def _build_settings(self):
        box = self.card(self.parent)
        box.pack(fill='x', pady=(0, 12))
        self.label(box, 'Print rates & defaults (staff)', size=16, bold=True).pack(anchor='w', padx=20, pady=(16, 4))
        settings = self.station._settings_cache
        names = [p['name'] for p in settings.get('prices') or [] if isinstance(p, dict) and p.get('name')]
        unset = 'Not linked'
        links = settings.get('print_price_links') or {}
        if not names:
            self.label(box, 'Add per-page services in Price settings first, e.g. “Print B&W per page | 2.00” and '
                            '“Print colour per page | 5.00”. Then link them here.',
                       size=12, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 10))
        self.label(box, 'Choose which price-list service is charged per printed page. The page count × copies is added '
                        'to the receipt automatically after printing.',
                   size=12, color=MUTED, wraplength=760, justify='left').pack(anchor='w', padx=20, pady=(0, 6))
        rate_vars = {}
        for key, title in (('bw', 'Black & white, per page'), ('colour', 'Colour, per page')):
            row = ctk.CTkFrame(box, fg_color='transparent')
            row.pack(fill='x', padx=20, pady=3)
            self.label(row, title, size=12).pack(side='left')
            var = ctk.StringVar(value=links.get(key) if links.get(key) in names else unset)
            rate_vars[key] = var
            ctk.CTkOptionMenu(row, values=[unset] + names, variable=var, width=280).pack(side='right')
        prefs = self.station.prefs()
        printers = self.station.printers()[0]
        default_label = 'Windows default printer' if sys.platform == 'win32' else 'System default printer'
        printer_var = ctk.StringVar(value=prefs.get('printer') if prefs.get('printer') in printers else default_label)
        row = ctk.CTkFrame(box, fg_color='transparent')
        row.pack(fill='x', padx=20, pady=3)
        self.label(row, 'Default printer', size=12).pack(side='left')
        ctk.CTkOptionMenu(row, values=[default_label] + printers, variable=printer_var, width=280).pack(side='right')
        paper_var = ctk.StringVar(value=prefs.get('paper', 'A4'))
        row = ctk.CTkFrame(box, fg_color='transparent')
        row.pack(fill='x', padx=20, pady=3)
        self.label(row, 'Default paper size', size=12).pack(side='left')
        ctk.CTkOptionMenu(row, values=list(print_engine.PAPER_CHOICES), variable=paper_var, width=280).pack(side='right')
        keep_var = ctk.StringVar(value=str(prefs.get('retention_hours', 2)))
        row = ctk.CTkFrame(box, fg_color='transparent')
        row.pack(fill='x', padx=20, pady=3)
        self.label(row, 'Delete unprinted jobs after (hours)', size=12).pack(side='left')
        ctk.CTkOptionMenu(row, values=['1', '2', '4', '8', '24'], variable=keep_var, width=280).pack(side='right')
        engine = 'SumatraPDF (vector quality)' if print_engine.find_sumatra() else 'built-in renderer'
        office = 'LibreOffice found — Word/Excel/PowerPoint can be printed' if print_engine.find_libreoffice() else \
            'LibreOffice not found — install it (free) to print Word/Excel/PowerPoint files'
        self.label(box, f'PDF printing uses: {engine}.  {office}.', size=11, color=MUTED, wraplength=760,
                   justify='left').pack(anchor='w', padx=20, pady=(8, 4))

        def save():
            if not self.app.require_staff():
                return
            try:
                settings_store.save_print_price_links({k: v.get() for k, v in rate_vars.items() if v.get() != unset})
                settings_store.save_print_prefs({
                    'printer': '' if printer_var.get() == default_label else printer_var.get(),
                    'paper': paper_var.get(), 'retention_hours': int(keep_var.get())})
                self.station.reload_settings()
                messagebox.showinfo('Print settings saved', 'Print rates and defaults were saved.', parent=self.app)
            except (ValueError, OSError) as exc:
                messagebox.showerror('Could not save print settings', str(exc), parent=self.app)

        self.button(box, 'Save print settings', save, width=180).pack(anchor='w', padx=20, pady=(6, 18))


# ============================================================================ adding files

def _add_paths_in_background(app, station, paths, source, scan=False):
    if app.busy:
        return messagebox.showinfo('Please wait', 'Another task is still running.', parent=app)
    try:
        code = station.inbox.new_code()
    except InboxError as exc:
        return messagebox.showerror('Print queue', str(exc), parent=app)

    def work():
        added, problems = [], []
        for p in paths:
            name = os.path.basename(p)
            try:
                if scan:
                    verdict = usb_drives.defender_scan(p)
                    if verdict == 'threat':
                        problems.append(f'{name}: Microsoft Defender flagged this file. It was not added.')
                        continue
                job = station.inbox.add_path(p, source, code=code)
                added.append(job)
            except InboxError as exc:
                problems.append(str(exc))
            except OSError:
                problems.append(f'{name}: could not be read. Was the drive removed?')
        return added, problems

    def done(result):
        added, problems = result
        if added:
            app.status.set(f'{len(added)} file(s) added to the print queue • code {code}')
        if problems:
            messagebox.showwarning('Some files were not added', '\n'.join(problems[:8]), parent=app)
        if added and len(added) == 1 and not problems:
            if added[0].status == 'converting':
                app.status.set(f'Converting {added[0].name} to PDF… it appears in the print queue when ready')
            else:
                open_print_dialog(app, station, added[0])

    app.job(f'Adding {len(paths)} file(s) to the print queue…', work, done, timeout=300)


# ============================================================================ print dialog

def open_print_dialog(app, station, job):
    job = station.inbox.get(job.id)
    if job is None:
        return messagebox.showinfo('Print', 'This job was already printed or removed.', parent=app)
    if job.status == 'converting':
        return messagebox.showinfo('Still converting', f'“{job.name}” is still being converted to PDF. '
                                   'It can be printed in a moment.', parent=app)
    if not job.printable:
        return messagebox.showinfo('Cannot print', job.error or 'This file cannot be printed.', parent=app)
    prefs = station.prefs()
    rates = station.rates()
    currency = str(station._settings_cache.get('currency', 'R'))
    printers, system_default = station.printers()
    default = prefs.get('printer') if prefs.get('printer') in printers else system_default
    if not printers:
        printers = [default] if default else []
    req = job.requested or {}

    win = ctk.CTkToplevel(app)
    win.title(f'Print — {job.name}')
    win.configure(fg_color=BG)
    h_win = min(640, max(560, win.winfo_screenheight() - 100))
    win.geometry(f'780x{h_win}')
    win.minsize(720, 560)
    win.transient(app)
    win.after(150, win.lift)
    try:
        win.grab_set()
    except tk.TclError:
        pass
    outer = ctk.CTkFrame(win, fg_color=WHITE, corner_radius=14)
    outer.pack(fill='both', expand=True, padx=16, pady=16)
    left = ctk.CTkFrame(outer, fg_color='transparent')
    left.pack(side='left', fill='y', padx=(16, 8), pady=16)
    right = ctk.CTkFrame(outer, fg_color='transparent')
    right.pack(side='left', fill='both', expand=True, padx=(8, 16), pady=16)

    preview_holder = {}
    try:
        img = print_engine.preview_image(job.path, job.kind)
        if img:
            preview_holder['img'] = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
    except Exception:
        img = None
    ctk.CTkLabel(left, text='' if preview_holder else 'No preview', image=preview_holder.get('img'),
                 width=260, height=340, fg_color='#0E1524', corner_radius=8).pack()
    ctk.CTkLabel(left, text=f'{job.pages} page(s) • code {job.code}', text_color=MUTED,
                 font=ctk.CTkFont(family=FONT, size=12)).pack(pady=(8, 0))

    def lbl(text):
        ctk.CTkLabel(right, text=text, text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11, weight='bold')).pack(anchor='w', pady=(8, 2))

    ctk.CTkLabel(right, text=job.name, text_color=INK, wraplength=380, justify='left',
                 font=ctk.CTkFont(family=FONT, size=15, weight='bold')).pack(anchor='w')
    lbl('Printer')
    printer_var = ctk.StringVar(value=default or (printers[0] if printers else 'No printer found'))
    ctk.CTkOptionMenu(right, values=printers or ['No printer found'], variable=printer_var, width=380).pack(anchor='w')
    row = ctk.CTkFrame(right, fg_color='transparent')
    row.pack(fill='x')
    colbox = ctk.CTkFrame(row, fg_color='transparent'); colbox.pack(side='left', padx=(0, 12))
    ctk.CTkLabel(colbox, text='Copies', text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11, weight='bold')).pack(anchor='w', pady=(8, 2))
    copies = ctk.CTkEntry(colbox, width=80, height=34)
    copies.insert(0, str(req.get('copies', 1)))
    copies.pack(anchor='w')
    colbox2 = ctk.CTkFrame(row, fg_color='transparent'); colbox2.pack(side='left')
    ctk.CTkLabel(colbox2, text='Colour', text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11, weight='bold')).pack(anchor='w', pady=(8, 2))
    color_var = ctk.StringVar(value='Colour' if req.get('color') else 'Black & white')
    ctk.CTkSegmentedButton(colbox2, values=['Black & white', 'Colour'], variable=color_var,
                           command=lambda _v: update()).pack(anchor='w')
    lbl('Sides')
    duplex_var = ctk.StringVar(value=req.get('duplex') or print_engine.DUPLEX_CHOICES[0])
    ctk.CTkOptionMenu(right, values=list(print_engine.DUPLEX_CHOICES), variable=duplex_var, width=380).pack(anchor='w')
    row2 = ctk.CTkFrame(right, fg_color='transparent')
    row2.pack(fill='x')
    pbox = ctk.CTkFrame(row2, fg_color='transparent'); pbox.pack(side='left', padx=(0, 12))
    ctk.CTkLabel(pbox, text=f'Pages (all = {job.pages})', text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11, weight='bold')).pack(anchor='w', pady=(8, 2))
    pages = ctk.CTkEntry(pbox, width=200, height=34, placeholder_text='All, or e.g. 1-3, 5')
    if req.get('pages'):
        pages.insert(0, req['pages'])
    pages.pack(anchor='w')
    paperbox = ctk.CTkFrame(row2, fg_color='transparent'); paperbox.pack(side='left')
    ctk.CTkLabel(paperbox, text='Paper', text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11, weight='bold')).pack(anchor='w', pady=(8, 2))
    paper_var = ctk.StringVar(value=req.get('paper') or prefs.get('paper', 'A4'))
    ctk.CTkOptionMenu(paperbox, values=list(print_engine.PAPER_CHOICES), variable=paper_var, width=160).pack(anchor='w')
    fit_var = ctk.BooleanVar(value=True)
    ctk.CTkCheckBox(right, text='Fit to page', variable=fit_var).pack(anchor='w', pady=(10, 0))
    add_var = ctk.BooleanVar(value=True)
    add_box = ctk.CTkCheckBox(right, text='Add the price to the receipt after printing', variable=add_var)
    add_box.pack(anchor='w', pady=(8, 0))
    price = ctk.CTkLabel(right, text='', text_color=LIME, font=ctk.CTkFont(family=FONT, size=15, weight='bold'),
                         wraplength=380, justify='left')
    price.pack(anchor='w', pady=(12, 4))
    state = {'quote': None}

    def options():
        printer = printer_var.get()
        return print_engine.PrintOptions(
            printer='' if printer == 'No printer found' else printer, copies=copies.get().strip() or 1,
            color=color_var.get() == 'Colour', duplex=duplex_var.get(), pages=pages.get(),
            paper=paper_var.get(), fit=fit_var.get())

    def update(*_):
        try:
            q = print_engine.quote(options(), job.pages, rates)
            state['quote'] = q
            text = f'{q.pages} page(s) × {q.copies} = {q.printed_pages} printed page(s)'
            if q.total is not None:
                text += f'\nPrice: {currency} {q.total}  ({q.rate_name} @ {currency} {q.unit_price})'
                add_box.configure(state='normal')
            else:
                text += f"\nNo {'colour' if color_var.get() == 'Colour' else 'B&W'} print rate linked — link it under Print rates."
                add_var.set(False)
                add_box.configure(state='disabled')
            price.configure(text=text, text_color=LIME)
        except ValueError as exc:
            state['quote'] = None
            price.configure(text=str(exc), text_color=RED)

    for widget in (copies, pages):
        widget.bind('<KeyRelease>', update)
    update()

    def do_print():
        update()
        q = state['quote']
        if q is None:
            return
        opts = options()
        if not opts.printer and not station.printers()[1]:
            return messagebox.showerror('No printer', 'No printer is installed or selected.', parent=win)
        if print_engine.is_virtual_printer(opts.printer) and not messagebox.askyesno(
                'Not a paper printer', f'“{opts.printer}” saves a file instead of printing on paper. Continue?', parent=win):
            return
        add_to_receipt = bool(add_var.get()) and q.total is not None
        current = station.inbox.get(job.id)
        if current is None or not current.printable:
            win.destroy()
            return messagebox.showinfo('Print', 'This job was already printed, removed or is printing.', parent=app)
        win.destroy()
        app.status.set(f'Printing {job.name}… you can keep working')

        def finished(result, error):
            if error:
                app.status.set(f'Printing failed: {job.name}')
                messagebox.showerror('Printing failed', f'{job.name}\n\n{error}\n\nThe job is still in the print '
                                     'queue. Fix the printer, then press Print again.', parent=app)
                return
            station.inbox.complete(job.id)
            msg = f"Printed {result['printed_pages']} page(s) of {job.name} • file deleted"
            if add_to_receipt and q.rate_name and q.unit_price is not None:
                if app.add_receipt_line(q.rate_name, format(q.unit_price, '.2f'), q.printed_pages):
                    msg += f' • {currency} {q.total} added to Receipts'
                else:
                    msg += ' • finish the current receipt, then add this charge in Receipts'
            app.status.set(msg)

        station.submit_print(current, opts, finished)

    btns = ctk.CTkFrame(right, fg_color='transparent')
    btns.pack(anchor='w', pady=(10, 0))
    ctk.CTkButton(btns, text='Print', command=do_print, width=150, height=40, fg_color=LIME, hover_color='#A9EB65',
                  text_color='#142018', font=ctk.CTkFont(family=FONT, size=14, weight='bold')).pack(side='left', padx=(0, 10))
    ctk.CTkButton(btns, text='Cancel', command=win.destroy, width=110, height=40, fg_color='transparent',
                  border_width=1, border_color=BORDER).pack(side='left')
