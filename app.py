"""Café Desk — CustomTkinter desktop application."""
import os, sys, subprocess, queue, threading, webbrowser, tempfile, uuid
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
import time
import customtkinter as ctk
from PIL import Image, ImageOps

import logging_utils
from logging_utils import logger, log_exception
from ctk_safety import install_ctk_entry_guard, safe_destroy
from workers import BackgroundTasks
from app_state import SessionState

# CustomTkinter 5.2.x can fire placeholder/textvariable callbacks on a CTkEntry after the
# widget has been destroyed during a screen change, raising tk.TclError. We used to monkey-patch
# those *private* methods inline here. The patch has been removed entirely: third-party
# library internals are no longer modified (see the architecture review note). Lifecycle
# safety now comes from safe_destroy() during teardown plus tk.TclError swallowing in
# report_callback_exception. install_ctk_entry_guard() is a no-op kept for compatibility.
install_ctk_entry_guard()

from templates import NAMES, CV_NAMES, CATEGORIES, LABELS, CAREER_ENTRY_FIELDS, field_labels_for, uses_company_field, make_document, parse_career_entries, serialize_career_entries
import services
import ai_safety
import ai_key_store
import settings_store
import sales_store
import saved_services
import sales_outbox
import session_billing
import local_crypto
import os_account
import price_list
import projects
from recovery_store import RecoveryStore
import privacy
import clipboard_paste
import bluetooth_access
from sales_ui import show_reports
from collage_ui import PictureSheet
from scanner_ui import show_scanner
from ocr_ui import show_ocr
import cards_renderer
from cards_ui import show_cards
import forms_renderer
from forms_ui import show_forms
import print_ui
import license_guard
import license_ui
import cloud_sync
import app_updater

ctk.set_appearance_mode('dark')
ctk.set_default_color_theme('green')
from version import __version__ as APP_BUILD
BG='#101522'; WHITE='#1B2333'; INK='#F2F4FA'; MUTED='#A2ACC5'; GREEN='#445A86'; GREEN_HOVER='#536B9D'; LIME='#B9FF70'; BORDER='#34415A'; SOFT='#303C55'; RED='#E89886'
FONT='Segoe UI'

# Background-job failures carrying these markers are reported in the status bar instead of
# interrupting staff with a blocking modal dialog (auto-recovery runs every 60 s).
_QUIET_JOB_ERROR_TAGS=('Auto-recovery','recovery copy','Temporary files')

def label(parent,text,size=13,bold=False,color=INK,**kw):
    return ctk.CTkLabel(parent,text=text,text_color=color,font=ctk.CTkFont(family=FONT,size=size,weight='bold' if bold else 'normal'),**kw)

# ---- Button scale -----------------------------------------------------------
# One metric for every screen: primary (the one thing to do), secondary (an equal
# alternative), ghost (small/utility, e.g. "Copy link"). Heights come from the
# scale instead of being hand-tuned per call, so rows line up and nothing is tiny.
BTN_HEIGHT={'primary':38,'secondary':38,'ghost':32}
BTN_PADX=10          # gap between buttons in a row
BTN_PADY=(0,10)      # gap below a button row
BTN_WRAP=620         # px before a button row wraps onto a second line

def button(parent,text,cmd,secondary=False,ghost=False,**kw):
    if ghost:
        opts=dict(text=text,command=cmd,corner_radius=9,height=BTN_HEIGHT['ghost'],
                  font=ctk.CTkFont(family=FONT,size=12,weight='normal'),
                  fg_color='transparent',hover_color=SOFT,text_color=MUTED,border_width=1,border_color=BORDER)
    elif secondary:
        opts=dict(text=text,command=cmd,corner_radius=10,height=BTN_HEIGHT['secondary'],
                  font=ctk.CTkFont(family=FONT,size=13,weight='bold'),
                  fg_color=SOFT,hover_color='#40506D',text_color='#E1E8F6')
    else:
        opts=dict(text=text,command=cmd,corner_radius=10,height=BTN_HEIGHT['primary'],
                  font=ctk.CTkFont(family=FONT,size=13,weight='bold'),
                  fg_color=GREEN,hover_color=GREEN_HOVER,text_color='white')
    opts.update(kw); return ctk.CTkButton(parent,**opts)

def button_row(parent,padx=None,pady=BTN_PADY,wrap=BTN_WRAP):
    """A transparent container for one horizontal group of buttons, with even gaps.

    Use `action_row` for cards: primary first, then secondary, then ghost utilities.
    """
    row=ctk.CTkFrame(parent,fg_color='transparent')
    row.pack(fill='x',padx=padx or 20,pady=pady)
    row._cd_wrap=wrap; row._cd_used=0
    return row

def action_row(parent,primary=(),secondary=(),ghost=(),padx=20,pady=BTN_PADY,wrap=BTN_WRAP):
    """Lay out a card's actions as ONE ordered group on a consistent grid.

    primary/secondary/ghost are tuples of (text, command) pairs. Every button uses
    the shared height scale and an even gap, so mixed hand-picked widths are gone.
    """
    row=button_row(parent,padx=padx,pady=pady,wrap=wrap)
    made=[]
    for spec,opts in ((primary,{}),(secondary,{'secondary':True}),(ghost,{'ghost':True})):
        for text,cmd in spec:
            made.append(button(row,text,cmd,**opts).pack(side='left',padx=(0,BTN_PADX)))
    return row

def utility_row(parent,padx=20,pady=(0,10)):
    """Small right-aligned utilities (Copy / Open) kept visually quieter than actions."""
    return button_row(parent,padx=padx,pady=pady)

def card(parent,**kw): return ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=16,border_width=1,border_color=BORDER,**kw)
def entry(parent,placeholder='',**kw): return ctk.CTkEntry(parent,placeholder_text=placeholder,height=38,corner_radius=9,border_color=BORDER,fg_color='#121A29',text_color=INK,**kw)

class CafeDesk(ctk.CTk):
    def __init__(self):
        super().__init__(); self.title('Café Desk'); self.geometry('1250x800'); self.minsize(950,680); self.configure(fg_color=BG)
        self.events=queue.Queue(); self.busy=False; self.idle=privacy.IdleLock(300); self.recovery_enabled=False; self.session_temp=tempfile.TemporaryDirectory(prefix='cafedesk-'); self.protocol('WM_DELETE_WINDOW',self.close_app); self.cv_photo=None; self.cv_thumbnail=None; self.doc_preview_page=1; self.doc_preview_total=1; self.doc_preview_image=None; self.doc_preview_label=None; self.doc_preview_page_label=None; self.company_cell=None; self.role_label_widget=None; self.company_label_widget=None; self.sheet={'items':[],'preset':'4 per page','page':0,'selected':None,'mode':'Fit whole image','brightness':100,'gray':False}; self.card_state={'kind':'Business card','template':cards_renderer.CARD_NAMES[0],'sheet':cards_renderer.SHEET_OPTIONS['Business card'][0][0],'crop_marks':True,'photo':None,'business_fields':cards_renderer.default_fields('Business card'),'invitation_fields':cards_renderer.default_fields('Invitation card')}; self.form_state=forms_renderer.default_form_spec(); self.staff_unlocked=False; self.failed_attempts=0; self.lockout_until=0; self.receipt_items=[]; self.receipt_currency=None; self.receipt_token=uuid.uuid4().hex; self.receipt_timestamp=None; self.receipt_business=None; self.receipt_recorded=False; self.ocr_text=''; self.ocr_editor=None; self.ocr_images=[]; self.ocr_selected_index=None; self.ocr_scan_animating=True; self.pdf_files=[]; self.image_files=[]; self.split_source=''; self.split_preview_fingerprint=None; self.unlock_pdf_source=''; self.scanner_devices=[]; self.scanner_device_id=None; self.scanned_pages=[]; self.doc_type=ctk.StringVar(value=CATEGORIES[0]); self.template=ctk.StringVar(value=NAMES[0]); self.ai_provider=ctk.StringVar(value='Auto-detect from API key'); self.ai_custom_url=ctk.StringVar(); self.model=ctk.StringVar(value='gpt-4o-mini'); self.key=ctk.StringVar(); self.ai_generation=0; self.values={k:ctk.StringVar() for k in LABELS}; self.status=ctk.StringVar(value=f'Ready  •  v{APP_BUILD}  •  Local document processing')
        # Keep the durable-log secret redactor in step with the key no matter how it
        # enters memory (typing/pasting into the masked entry, programmatic set, clear).
        self.key.trace_add('write',self._sync_key_registration)
        settings_corrupted=False
        try:
            preferences=settings_store.load_settings(strict=True)
        except settings_store.CorruptedSettingsError:
            settings_corrupted=True
            preferences=settings_store.load_settings(strict=False)
        self.business_name=ctk.StringVar(value=preferences['business_name']); self.business_icon=preferences['business_icon']; self.icon_images=self.load_icon_images(); self.clock=ctk.StringVar(); self.body=None; self.doc_editor=None; self.long_fields={}; self.career_entry_hosts:dict[str,ctk.CTkFrame]={}; self.career_entry_controls:dict[str,list[tuple[ctk.StringVar,ctk.CTkTextbox]]]={}; self.doc_text=''; self.nav_buttons={}; self.current=''; self._telemetry_lock=threading.Lock(); self._telemetry_counts={}; self._telemetry_inflight=False; self._telemetry_enabled=False; self._telemetry_consent_asked=False; self._last_telemetry_flush=0.0; self._telemetry_online_anchor=0.0; self._pending_online_seconds=0; self._entitlement_sync_running=False; self._update_check_running=False; self._available_update=None; self._prepared_update=None; self.topbar_update_btn=None; self._last_gui_error=''; self._last_recovery_error=''; self._startup_error=''; self._active_job_id=None; self._close_confirmed_busy=False; self._licence_revoked=False; self._licence_enforcement_shown=False
        # Central state manager owns the shared, mutable session/telemetry containers so
        # screens and workers read from one source of truth (see app_state.SessionState).
        # The legacy self._telemetry_* names keep pointing at the same dict/lock objects.
        self.session_state=SessionState(self.events,self._telemetry_counts,self._telemetry_lock)
        self._workers=BackgroundTasks()
        self._recovery_store=RecoveryStore(self.recovery_dir())
        # A crash while drawing one screen must never leave a half-built, unusable window.
        # The shell, the timers and the event pump are created first, so even a missing
        # asset or a bad widget option still leaves staff a working app plus a clear status.
        try: self.create_shell()
        except Exception as exc:
            log_exception('create_shell', exc); self._startup_error=f'The workspace shell could not be drawn: {exc}'
        try: self.title(self.business_name.get())
        except Exception: pass
        try: settings_store.ensure_sealed()  # Upgrade a legacy plaintext settings.json to sealed-at-rest.
        except Exception: pass
        self._pc_book,self._pc_book_warn,self._pc_book_locked=session_billing.load_book()
        local_crypto.on_unlock(self._pc_on_unlock); self._pc_overlay=None
        # Stagger network and update jobs so the main window stays responsive during startup.
        self.update_clock(); self.after(100,self.poll_events); self.after(5000,self.check_idle); self.after(60000,self.recovery_tick); self.after(45000,self._telemetry_tick); self.after(15000,self.remote_entitlement_tick); self.after(5000,self._consume_startup_update_notice); self.after(20000,self.remote_update_tick); self.after(2500,self._os_account_check); self.after(4000,self._pc_tick)
        try:
            self._telemetry_enabled=settings_store.telemetry_enabled()
            self._telemetry_consent_asked=bool(preferences.get('telemetry_consent_asked'))
            if self._telemetry_enabled:
                self._telemetry_online_anchor=time.monotonic()
        except Exception:
            self._telemetry_enabled=False; self._telemetry_consent_asked=False
        if not self._startup_error:
            try: self.show('Home')
            except Exception as exc:
                log_exception('show Home', exc); self._startup_error=f'The Home screen could not be drawn: {exc}'
        if self._startup_error:
            try: self.status.set('Startup problem • '+self._startup_error+' • use the sidebar or Help & privacy')
            except Exception: pass
        self.after(2200,self._notify_pending_sales)
        self.print_station=None
        self.after(3000,self._start_print_station)
        if settings_corrupted:
            self.status.set('Settings file damaged • staff access locked fail-closed until restored')
        if not settings_corrupted and not self._startup_error:
            try: self.after(2500,self._maybe_ask_telemetry_consent)
            except Exception: self._log_exception('telemetry consent schedule')
        for sequence in ('<KeyPress>','<ButtonPress>','<MouseWheel>','<Motion>'): self.bind_all(sequence,self.note_activity,add='+')
        self.bind_all('<F1>',lambda _e:self.quick_help(),add='+')
        self.bind_all('<Control-l>',lambda _e:self.lock_staff(),add='+')
        self.bind_all('<Control-L>',lambda _e:self.lock_staff(),add='+')
        self.bind_all('<Control-Shift-N>',lambda _e:self.clear_customer(),add='+')
        self.bind_all('<Control-Shift-n>',lambda _e:self.clear_customer(),add='+')
        lic_init=license_guard.current_license_status()
        if lic_init.get('valid') and lic_init.get('days_remaining',999)<=14 and not settings_corrupted:
            self.status.set(f"License expires in {lic_init['days_remaining']} day(s) ({lic_init['expires_at']}) • open About & contact to renew")
    def _start_print_station(self):
        # Phone uploads and USB detection keep working while staff use other tools.
        try: print_ui.get_station(self)
        except Exception as exc:
            log_exception('print station', exc)
            self.status.set('Print station could not start: '+str(exc))
    def add_receipt_line(self,name,price,qty):
        """Append a priced, not-yet-recorded receipt line (used by the Print station)."""
        currency=str(settings_store.load_settings().get('currency','R'));business=self.business_name.get()
        try:
            qty=int(qty)
            if not 1<=qty<=999: raise ValueError
        except (TypeError,ValueError): return False
        if self.receipt_items and (self.receipt_currency!=currency or self.receipt_business!=business):
            return False
        if not self.receipt_items:
            self.receipt_timestamp=datetime.now().astimezone().isoformat(timespec='seconds');self.receipt_business=business;self.receipt_currency=currency
        if self.receipt_recorded or any(x.get('_reference')==self.receipt_token for x in self.receipt_items):self.receipt_token=uuid.uuid4().hex
        self.receipt_recorded=False
        self.receipt_items.append({'name':name,'price':str(price),'qty':qty})
        if getattr(self,'current',None)=='Receipts':self.show('Receipts')
        return True
    def note_activity(self,event=None): self.idle.touch()
    def check_idle(self):
        # Security: the idle lock MUST keep rescheduling even if locking raises.
        # A dead timer would silently disable the 5-minute auto-lock for the whole session.
        try:
            if self.staff_unlocked and self.idle.expired(): self.lock_staff(); self.status.set('Staff access locked after five minutes of inactivity')
        except Exception:
            # Fail closed: drop staff privileges rather than leave the desk unlocked.
            try: self.staff_unlocked=False; self._set_key_memory(''); self.update_lock_button()
            except Exception: pass
            self._log_exception('check_idle')
        finally:
            self.after(5000,self.check_idle)
    def has_unsaved_work(self):
        """Return True if any active tool holds unsaved customer text, files, scans, cards or forms."""
        if self.current=='Career documents': self.sync_career_entries()
        if self.current=='Cards & invitations' and callable(getattr(self,'_sync_cards_hook',None)):
            try: self._sync_cards_hook()
            except Exception: pass
        if self.current=='Forms creator' and callable(getattr(self,'_sync_forms_hook',None)):
            try: self._sync_forms_hook()
            except Exception: pass
        ocr_live=(self.ocr_editor and self.ocr_editor.winfo_exists() and self.ocr_editor.get('1.0','end-1c').strip())
        card_dirty=bool(
            self.card_state.get('photo')
            or any(str(v).strip() for v in self.card_state.get('business_fields',{}).values())
            or any(str(v).strip() for v in self.card_state.get('invitation_fields',{}).values())
        )
        default_form=forms_renderer.default_form_spec(self.form_state.get('template','General Application Form'))
        form_dirty=(
            str(self.form_state.get('organization','')).strip()!=''
            or self.form_state.get('title')!=default_form.get('title')
            or self.form_state.get('subtitle')!=default_form.get('subtitle')
            or self.form_state.get('instructions')!=default_form.get('instructions')
            or bool(self.form_state.get('fillable',True))!=bool(default_form.get('fillable',True))
            or bool(self.form_state.get('signature_block',True))!=bool(default_form.get('signature_block',True))
            or self.form_state.get('fields')!=default_form.get('fields')
        )
        return bool(
            self.current_text().strip()
            or any(v.get().strip() for v in self.values.values())
            or self.cv_photo
            or self.sheet['items']
            or self.receipt_items
            or self.scanned_pages
            or self.ocr_text.strip()
            or ocr_live
            or self.ocr_images
            or self.pdf_files
            or self.image_files
            or self.split_source
            or self.unlock_pdf_source
            or card_dirty
            or form_dirty
        )
    def close_app(self,force=False):
        # Ask once if a job is still running, but never trap the user: the watchdog frees
        # `busy` after a timeout, and a second attempt always closes.
        # `force=True` skips every confirmation: it is used when the owner has revoked the
        # licence and the app must actually stop (a revoked licence cannot be kept alive by
        # declining a close prompt).
        if not force and self.busy and not getattr(self,'_close_confirmed_busy',False):
            self._close_confirmed_busy=True
            if not messagebox.askyesno('Task still running','A document is still being processed. Closing now abandons that task.\n\nClose Café Desk anyway?',parent=self):
                self._close_confirmed_busy=False; return
        station=getattr(self,'print_station',None)
        if not force and station is not None and station.busy_printing() and not messagebox.askyesno('Still printing','A customer print is still being sent to the printer. Closing now can cut the print short and deletes the file.\n\nClose Café Desk anyway?',parent=self):return
        if not force and saved_services.unprotected_sales(self.receipt_items) and not messagebox.askyesno('Saved sales are not protected','Some saved work has neither a sales record nor a durable retry copy. Closing now can lose those earnings. Retry Record sale from Receipts first. Close anyway?',parent=self):return
        if not force and self.has_unsaved_work() and not messagebox.askyesno('Close Café Desk?','Current workspace data (drafts, scans, OCR text/images, PDF queues, cards, forms or sheets) will be closed. Save any work you need first. If recovery is enabled, the latest copy may not include recent changes. Close anyway?',parent=self): return
        if not force and getattr(self,'_pc_book',None):
            running=[r['pc'] for r in session_billing.active_view(self._pc_book)]
            if running and not messagebox.askyesno('PC timers still running',f"These PCs still have running timers: {', '.join(running)}.\n\nClosing keeps the timers — they resume on next launch and keep charging. End & charge them first if the customers are done. Close anyway?",parent=self):return
        self._recovery_store.invalidate()
        try: sales_store.seal_database(remove_plaintext=True)  # Only the sealed vault remains at rest after close.
        except Exception: pass
        if getattr(self,'print_station',None) is not None: self.print_station.shutdown()
        self.remove_session_files(); self.destroy()
    def _enforce_licence_revocation(self,reasons):
        """Actually enforce an owner revocation - never rely on a cancelable close.

        Locks the workspace, marks the session revoked and shows a non-dismissable
        notice; the only way forward is quitting (which force-closes). A revoked
        licence must not stay usable because the user declined a close prompt.
        """
        self._licence_revoked=True
        try:
            self.lock_staff()
            self.status.set('License access paused by the admin • the workspace is locked')
        except tk.TclError:
            # The shell is already gone: enforce by force-closing.
            self.close_app(force=True)
            return
        if getattr(self,'_licence_enforcement_shown',False):
            # Already enforced and displayed: stay locked without stacking dialogs.
            return
        self._licence_enforcement_shown=True
        try:
            dlg=ctk.CTkToplevel(self)
            dlg.title('Café Desk access paused')
            dlg.configure(fg_color=BG)
            dlg.transient(self)
            dlg.grab_set()
            # The notice cannot be dismissed: the licence was revoked by the owner.
            dlg.protocol('WM_DELETE_WINDOW',lambda:None)
            box=ctk.CTkFrame(dlg,fg_color=WHITE,corner_radius=14)
            box.pack(fill='both',expand=True,padx=24,pady=24)
            label(box,'This computer’s Café Desk licence was paused by the admin.',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,8))
            detail='\n\n'.join(str(r) for r in (reasons or []) if str(r).strip())
            label(box,(detail+'\n\n' if detail else '')+'The workspace is locked and the app cannot be used with this licence. Quit Café Desk; contact the Café Desk team to request approval again.',size=12,color=MUTED,wraplength=560,justify='left').pack(anchor='w',padx=20,pady=(0,16))
            button(box,'Quit Café Desk',lambda:self.close_app(force=True),fg_color=RED).pack(anchor='w',padx=20,pady=(0,20))
        except tk.TclError:
            # No display available (or the shell is already gone): enforce by force-closing.
            self.close_app(force=True)
    def remove_session_files(self):
        try: self.session_temp.cleanup()
        except OSError: messagebox.showwarning('Temporary files remain',f'Could not remove temporary files. Check this folder manually:\n{self.session_temp.name}',parent=self)
    def load_icon_images(self):
        root=Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
        images={}
        for key in settings_store.ICONS:
            if key=='custom': continue
            with Image.open(root / 'assets' / 'icons' / (key+'.png')) as image:
                images[key]=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(40,40))
        with Image.open(root / 'assets' / 'icons' / 'bluetooth.png') as image:
            images['bluetooth_card']=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(34,34))
        with Image.open(root / 'assets' / 'icons' / 'bluetooth-nav.png') as image:
            cropped=image.crop(image.getbbox() or (0,0,image.width,image.height))
            images['bluetooth_nav']=ctk.CTkImage(light_image=cropped.copy(),dark_image=cropped.copy(),size=(13,16))
        with Image.open(root / 'assets' / 'icons' / 'bluetooth-nav-muted.png') as image:
            cropped=image.crop(image.getbbox() or (0,0,image.width,image.height))
            images['bluetooth_nav_muted']=ctk.CTkImage(light_image=cropped.copy(),dark_image=cropped.copy(),size=(13,16))
        with Image.open(root / 'assets' / 'icons' / 'enlarge.png') as image:
            images['enlarge']=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(16,16))
        with Image.open(root / 'assets' / 'icons' / 'lock-staff.png') as image:
            images['lock_staff']=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(18,18))
        with Image.open(root / 'assets' / 'icons' / 'unlock-staff.png') as image:
            images['unlock_staff']=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(18,18))
        try:
            with services.open_safe_image(settings_store.logo_path(),allow_internal=True) as image: images['custom']=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(40,40))
        except (OSError,ValueError): images['custom']=images['office']
        return images
    def update_clock(self):
        try: self.clock.set(datetime.now().strftime('%a, %d %b  %H:%M:%S'))
        except Exception: self._log_exception('update_clock')
        finally: self.after(1000,self.update_clock)
    def business_screen(self):
        self.heading(self.body,'Business settings','Make this workspace feel like your own.')
        box=card(self.body); box.pack(fill='x')
        label(box,'Your business name & icon',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        label(box,'Choose a name, an icon or your own logo. The name also appears in the window title.',size=12,color=MUTED,justify='left',wraplength=700).pack(anchor='w',padx=20,pady=(0,15))
        label(box,'Business name • up to 48 characters',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        business_input=entry(box,'Enter your business name'); business_input.insert(0,self.business_name.get()); business_input.pack(fill='x',padx=20,pady=(0,10))
        label(box,'Business icon • 10 options or custom logo',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,5))
        icon_row=ctk.CTkFrame(box,fg_color='transparent'); icon_row.pack(fill='x',padx=20,pady=(0,13))
        icon_preview=ctk.CTkLabel(icon_row,image=self.icon_images[self.business_icon],text=''); icon_preview.pack(side='left',padx=(0,12))
        icon_choice=ctk.StringVar(value=settings_store.ICONS[self.business_icon]); selected_logo={'path':None}
        def on_icon_change(selection):
            key=next(k for k,v in settings_store.ICONS.items() if v==selection); icon_preview.configure(image=self.icon_images[key])
        ctk.CTkOptionMenu(icon_row,values=list(settings_store.ICONS.values()),variable=icon_choice,command=on_icon_change,fg_color=GREEN,button_color=GREEN_HOVER,height=36,width=180).pack(side='left')
        def choose_logo():
            path=filedialog.askopenfilename(parent=self,filetypes=[('Image files','*.png *.jpg *.jpeg *.bmp')])
            if not path: return
            try:
                with services.open_safe_image(path) as original:
                    image=ImageOps.exif_transpose(original).convert('RGBA'); image.thumbnail((256,256)); sample=ctk.CTkImage(light_image=image.copy(),dark_image=image.copy(),size=(40,40))
                selected_logo['path']=path; selected_logo['sample']=sample; icon_choice.set(settings_store.ICONS['custom']); icon_preview.configure(image=sample)
            except Exception as exc: messagebox.showerror('Invalid logo',str(exc),parent=self)
        button(icon_row,'Upload logo',choose_logo,secondary=True,width=125).pack(side='left',padx=(12,0))
        def save():
            try:
                icon=next(k for k,v in settings_store.ICONS.items() if v==icon_choice.get())
                if icon=='custom' and selected_logo['path']:
                    services.save_custom_logo(selected_logo['path'],settings_store.logo_path()); self.icon_images['custom']=selected_logo['sample']
                elif icon=='custom' and not settings_store.logo_path().exists(): raise ValueError('Upload a logo before selecting Custom logo.')
                value=settings_store.save_settings(business_input.get(),icon); self.business_name.set(value); self.title(value); self.business_icon=icon; self.brand_icon.configure(image=self.icon_images[icon])
                business_input.delete(0,'end'); business_input.insert(0,value)
                self.status.set('Business identity saved on this computer account')
                messagebox.showinfo('Business settings saved','Your business name and icon have been saved on this computer account.',parent=self)
            except (ValueError,OSError) as exc: messagebox.showerror('Could not save business name',str(exc),parent=self)
        action_row(box,
                   primary=(('Save business settings',save),),
                   secondary=(('Change staff PIN',self.change_pin),),
                   pady=(0,15))
        note=ctk.CTkFrame(box,fg_color='#273248',corner_radius=10); note.pack(fill='x',padx=20,pady=(0,20))
        label(note,'Shared workspace',size=12,bold=True,color='#B9FF70').pack(anchor='w',padx=14,pady=(11,3))
        label(note,'Business settings are staff PIN-protected. The name and icon are stored for this computer user, not on the USB.',size=12,color='#B9C7DC',justify='left',wraplength=680).pack(anchor='w',padx=14,pady=(0,12))

        # --- Multi-PC Shop & Supabase Cloud Configuration Card ---
        mp_cfg=settings_store.load_settings()
        lic_cur=license_guard.current_license_status()
        mp_box=card(self.body); mp_box.pack(fill='x',pady=(12,12))
        label(mp_box,'Multi-PC Shop (2+ Computers) & Supabase Cloud Sync',size=16,bold=True,color=LIME).pack(anchor='w',padx=20,pady=(18,4))
        label(
            mp_box,
            'Running 2, 4, or 10+ computers in one shop? Give each PC a clear Station Name (e.g. "Counter 1", "Desk 2") so Sales Reports show which PC recorded each sale. '
            'Sync prices & sales across PCs offline via a Shop Pack / Shared LAN Folder, or over the internet via Supabase (customer documents are NEVER uploaded).',
            size=12,color=MUTED,justify='left',wraplength=740,
        ).pack(anchor='w',padx=20,pady=(0,12))

        grid_mp=ctk.CTkFrame(mp_box,fg_color='transparent'); grid_mp.pack(fill='x',padx=20,pady=(0,10))
        grid_mp.grid_columnconfigure(0,weight=1); grid_mp.grid_columnconfigure(1,weight=1)

        c_left=ctk.CTkFrame(grid_mp,fg_color='transparent'); c_left.grid(row=0,column=0,sticky='ew',padx=(0,8))
        label(c_left,'This Computer / Station Name (shown on Sales Reports)',size=11,bold=True,color=MUTED).pack(anchor='w',pady=(0,4))
        st_in=entry(c_left,'e.g. Counter PC 1 or Desk 2')
        st_in.insert(0,mp_cfg.get('station_name') or lic_cur.get('seat_label') or '')
        st_in.pack(fill='x')

        c_right=ctk.CTkFrame(grid_mp,fg_color='transparent'); c_right.grid(row=0,column=1,sticky='ew',padx=(8,0))
        label(c_right,'Shop ID (shared by all PCs in your shop, e.g. SHOP-SUNRISE)',size=11,bold=True,color=MUTED).pack(anchor='w',pady=(0,4))
        sh_in=entry(c_right,'e.g. SHOP-SUNRISE')
        sh_in.insert(0,mp_cfg.get('shop_id') or lic_cur.get('shop_id') or '')
        sh_in.pack(fill='x')

        label(mp_box,'Shop City / Suburb / Branch Area (optional — shown on Admin Cloud Analytics)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        city_in=entry(mp_box,'e.g. Benoni, Gauteng  or  Johannesburg CBD')
        if mp_cfg.get('city_label'): city_in.insert(0,mp_cfg['city_label'])
        city_in.pack(fill='x',padx=20,pady=(0,10))

        label(mp_box,'Optional Shared LAN / USB Sync Folder (for offline multi-PC sales sync)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        lan_row=ctk.CTkFrame(mp_box,fg_color='transparent'); lan_row.pack(fill='x',padx=20,pady=(0,10))
        lan_in=entry(lan_row,'e.g. \\\\COUNTER-PC\\CafeDeskSync or D:\\ShopSync')
        if mp_cfg.get('lan_sync_folder'): lan_in.insert(0,mp_cfg['lan_sync_folder'])
        lan_in.pack(side='left',fill='x',expand=True,padx=(0,8))
        def pick_lan_dir():
            d=filedialog.askdirectory(parent=self,title='Choose Shared LAN / USB Sync Folder')
            if d: lan_in.delete(0,'end'); lan_in.insert(0,d)
        button(lan_row,'Browse…',pick_lan_dir,secondary=True,width=105).pack(side='left')

        label(mp_box,'Optional Supabase Project URL (for remote over-the-internet updates & cloud shop sync)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        sb_url_in=entry(mp_box,'https://your-project.supabase.co')
        if mp_cfg.get('supabase_url'): sb_url_in.insert(0,mp_cfg['supabase_url'])
        sb_url_in.pack(fill='x',padx=20,pady=(0,10))

        label(mp_box,'Supabase Public Anon Key (PUBLIC anon key ONLY — NEVER enter service_role key here)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        sb_key_row=ctk.CTkFrame(mp_box,fg_color='transparent');sb_key_row.pack(fill='x',padx=20,pady=(0,14))
        sb_key_in=entry(sb_key_row,'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...')
        if mp_cfg.get('supabase_anon_key'): sb_key_in.insert(0,mp_cfg['supabase_anon_key'])
        sb_key_in.pack(side='left',fill='x',expand=True,padx=(0,8))
        button(sb_key_row,'📋 Paste key',lambda:clipboard_paste.paste_into_entry(sb_key_in),secondary=True,width=120).pack(side='left')

        def save_mp():
            try:
                saved=settings_store.save_multi_pc_settings(
                    st_in.get(),
                    shop_id=sh_in.get(),
                    lan_sync_folder=lan_in.get(),
                    supabase_url=sb_url_in.get(),
                    supabase_anon_key=sb_key_in.get(),
                    city_label=city_in.get(),
                )
                self.status.set(f"Saved Multi-PC station '{saved['station_name']}'" + (f" • Shop {saved['shop_id']}" if saved.get('shop_id') else ''))
                messagebox.showinfo('Multi-PC & Cloud Settings Saved',f"Saved settings for station: {saved['station_name']}",parent=self)
                self._flush_telemetry_async(force=True)
            except Exception as exc:
                messagebox.showerror('Could not save settings',str(exc),parent=self)

        def export_pack():
            dest=filedialog.asksaveasfilename(
                parent=self,
                defaultextension='.cafeshop.json',
                filetypes=[('Café Desk Shop Pack','*.cafeshop.json'),('JSON','*.json')],
                initialfile=f"{(sh_in.get().strip() or 'shop').lower()}-prices.cafeshop.json",
            )
            if not dest: return
            try:
                save_mp()
                settings_store.export_shop_profile_pack(dest)
                messagebox.showinfo('Shop Price Pack Exported',f'Saved Shop Pack to:\n{dest}\n\nCopy this file to your other shop PCs and click "Import Shop Pack" there to clone all prices in 1 click.',parent=self)
            except Exception as exc:
                messagebox.showerror('Export failed',str(exc),parent=self)

        def import_pack():
            src=filedialog.askopenfilename(
                parent=self,
                title='Select .cafeshop.json Price & Profile Pack',
                filetypes=[('Café Desk Shop Pack','*.cafeshop.json *.json'),('All files','*.*')],
            )
            if not src: return
            try:
                updated=settings_store.import_shop_profile_pack(src)
                self.business_name.set(updated['business_name']); self.title(updated['business_name'])
                messagebox.showinfo('Shop Pack Imported',f"Imported {len(updated.get('prices',[]))} service price(s) for '{updated['business_name']}' (this PC's Station Name & PIN were preserved).",parent=self)
                self.show('Business settings')
            except Exception as exc:
                messagebox.showerror('Import failed',str(exc),parent=self)

        def cloud_push_prices():
            try:
                saved=settings_store.save_multi_pc_settings(st_in.get(),shop_id=sh_in.get(),lan_sync_folder=lan_in.get(),supabase_url=sb_url_in.get(),supabase_anon_key=sb_key_in.get(),city_label=city_in.get())
            except Exception as exc:
                return messagebox.showerror('Check settings',str(exc),parent=self)
            if not saved.get('shop_id') or not cloud_sync.is_supabase_configured(saved):
                return messagebox.showinfo('Setup needed','Enter a Shop ID plus your Supabase Project URL and Anon Key above first.',parent=self)
            sec=simpledialog.askstring('Push Shop Prices to Supabase',f"Set/enter Shop Sync Passcode for {saved['shop_id']} (10+ characters):",show='•',parent=self)
            if not sec: return
            self.job('Uploading shop price list to Supabase…',lambda:cloud_sync.push_shop_price_profile(saved,sec),lambda _:messagebox.showinfo('Prices Pushed to Cloud',f"Uploaded {len(saved.get('prices',[]))} price(s) for {saved['shop_id']}. Other PCs in your shop can now click 'Pull Prices from Cloud'.",parent=self))

        def cloud_pull_prices():
            try:
                saved=settings_store.save_multi_pc_settings(st_in.get(),shop_id=sh_in.get(),lan_sync_folder=lan_in.get(),supabase_url=sb_url_in.get(),supabase_anon_key=sb_key_in.get(),city_label=city_in.get())
            except Exception as exc:
                return messagebox.showerror('Check settings',str(exc),parent=self)
            if not saved.get('shop_id') or not cloud_sync.is_supabase_configured(saved):
                return messagebox.showinfo('Setup needed','Enter your Shop ID plus Supabase URL and Anon Key above first.',parent=self)
            sec=simpledialog.askstring('Pull Shop Prices from Supabase',f"Enter Shop Sync Passcode for {saved['shop_id']}:",show='•',parent=self)
            if not sec: return
            def _do_pull():
                res=cloud_sync.pull_shop_price_profile(saved,sec)
                lines='\n'.join(f"{p.get('name','')} | {p.get('price','0.00')}" for p in (res.get('prices') or []) if isinstance(p,dict) and p.get('name'))
                settings_store.save_prices(str(res.get('currency') or 'R'),lines)
                settings_store.save_name(str(res.get('business_name') or saved['business_name']))
                return res
            def _done_pull(res):
                bname=str(res.get('business_name') or self.business_name.get())
                self.business_name.set(bname); self.title(bname)
                messagebox.showinfo('Prices Synced from Cloud',f"Pulled latest prices for '{bname}' (updated by {res.get('updated_by') or 'shop'}).",parent=self)
                self.show('Business settings')
            self.job('Pulling shop price list from Supabase…',_do_pull,_done_pull)

        label(mp_box,'Shop pack',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,6))
        action_row(mp_box,
                   primary=(('Save Multi-PC & Cloud Settings',save_mp),),
                   secondary=(('Export Shop Pack (.cafeshop)',export_pack),
                              ('Import Shop Pack',import_pack)),
                   pady=(0,14))

        label(mp_box,'Cloud price sync',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,6))
        action_row(mp_box,
                   secondary=(('Push Prices to Cloud',cloud_push_prices),
                              ('Pull Prices from Cloud',cloud_pull_prices)),
                   pady=(0,18))
    def require_staff(self):
        if getattr(self,'_licence_revoked',False):
            # Fail closed: a revoked licence must not be re-unlocked with the staff PIN.
            # The deny path is the default; unlocking is a narrow exception that revocation
            # removes (see _enforce_licence_revocation).
            self._enforce_licence_revocation(None)
            return False
        if self.staff_unlocked: return True
        try:
            rem=settings_store.lockout_remaining()
            if rem>0 or time.monotonic()<self.lockout_until:
                wait_s=max(1,int(max(rem,self.lockout_until-time.monotonic())))
                messagebox.showwarning('Try again later',f'Too many incorrect PIN attempts. Wait {wait_s} seconds.',parent=self); return False
            if not settings_store.pin_is_set():
                messagebox.showinfo('Set up staff access','The first staff member must set a 6–12 digit PIN. Keep it private. This is a basic local access control, not protection against someone with computer administrator access.',parent=self)
                pin=simpledialog.askstring('Create staff PIN','Choose a 6–12 digit PIN:',show='*',parent=self)
                if pin is None: return False
                confirm=simpledialog.askstring('Confirm staff PIN','Enter the PIN again:',show='*',parent=self)
                if confirm is None: return False
                if pin!=confirm: raise ValueError('PINs do not match.')
                settings_store.set_pin(pin)
            else:
                pin=simpledialog.askstring('Staff access','Enter your staff PIN:',show='*',parent=self)
                if pin is None: return False
                if not settings_store.verify_pin(pin):
                    rem_after=settings_store.lockout_remaining()
                    if rem_after>0: self.lockout_until=time.monotonic()+rem_after
                    messagebox.showerror('Staff access','Incorrect PIN. After 5 failed attempts, staff access locks for 60 seconds.',parent=self); return False
            self.staff_unlocked=True; self.idle.touch(); self.failed_attempts=0; self.lockout_until=0; self.update_lock_button(); self.status.set('Staff settings unlocked • click the lock icon before leaving the computer')
            try: local_crypto.note_unlocked(pin)  # Unseal PIN-encrypted sales/recovery data & run unlock callbacks.
            except Exception: pass
            if self._licence_revoked:
                # Revocation landed while the PIN dialog was open: re-enforce immediately.
                self._enforce_licence_revocation(None); return False
            self._load_saved_ai_key(pin)
            return True
        except settings_store.CorruptedSettingsError as exc:
            bak=settings_store.settings_path().with_name('settings.json.bak')
            if bak.is_file() and messagebox.askyesno('Settings damaged (fail-closed)',f'{exc}\n\nA verified backup (settings.json.bak) exists. Restore settings.json.bak now so you can enter your staff PIN?',parent=self):
                try:
                    restored=settings_store.restore_backup_settings()
                    self.business_name.set(restored['business_name']); self.title(restored['business_name'])
                    messagebox.showinfo('Backup restored','settings.json.bak was restored (the damaged file was quarantined as settings.json.corrupt). Click again to enter your staff PIN.',parent=self)
                except Exception as r_exc:
                    messagebox.showerror('Restore failed',f'Could not restore settings.json.bak:\n{r_exc}\n\nAn OS administrator must inspect:\n{settings_store.settings_path().parent}',parent=self)
            else:
                messagebox.showerror('Settings damaged (fail-closed)',f'{exc}\n\nFolder:\n{settings_store.settings_path().parent}',parent=self)
            return False
        except (ValueError,OSError) as exc: messagebox.showerror('Staff access',str(exc),parent=self); return False
    def _load_saved_ai_key(self,pin):
        """After a correct PIN, unlock a key saved with “Remember on this computer”."""
        try:
            info=ai_key_store.saved_key_info()
            if not info or self.key.get().strip(): return
            if info.get('damaged'): self.status.set('Staff unlocked • saved AI key file is damaged (AI settings → Forget saved key)'); return
            data=ai_key_store.load_key(pin)
            if not data: return
            resolved_ep,_=services.detect_ai_provider(data['api_key'],data.get('provider',''),data['custom_url'])  # https/loopback host & known provider only
            clean_custom=ai_safety.validate_custom_ai_url(data['custom_url'],data['api_key'],expand_v1=False) if data.get('custom_url') else ''
            saved_prov=(data.get('provider') or '').strip() or 'Auto-detect from API key'
            self._set_key_memory(data['api_key'])
            self.ai_provider.set(saved_prov)
            self.model.set(data.get('model') or services.normalize_ai_model('',resolved_ep))
            self.ai_custom_url.set(clean_custom if saved_prov=='Custom OpenAI-compatible URL' else '')
            self.status.set(f"Staff unlocked • saved AI key loaded ({info.get('hint','')})")
        except (ai_key_store.SavedKeyError,ValueError) as exc:
            self._set_key_memory('')
            self.status.set(f'Staff unlocked • saved AI key not loaded: {exc}')
        except Exception:
            self._log_exception('load_saved_ai_key')
    def change_pin(self):
        try:
            rem=settings_store.lockout_remaining()
            if rem>0 or time.monotonic()<self.lockout_until:
                wait_s=max(1,int(max(rem,self.lockout_until-time.monotonic())))
                return messagebox.showwarning('Try again later',f'Too many incorrect PIN attempts. Wait {wait_s} seconds.',parent=self)
            old=simpledialog.askstring('Change staff PIN','Enter current PIN:',show='*',parent=self)
            if old is None: return
            if not settings_store.verify_pin(old):
                rem_after=settings_store.lockout_remaining()
                if rem_after>0: self.lockout_until=time.monotonic()+rem_after
                return messagebox.showerror('Staff access','Incorrect current PIN.',parent=self)
            new=simpledialog.askstring('Change staff PIN','Enter a new 6–12 digit PIN:',show='*',parent=self)
            if new is None: return
            confirm=simpledialog.askstring('Confirm staff PIN','Enter the new PIN again:',show='*',parent=self)
            if confirm is None: return
            if new!=confirm: raise ValueError('PINs do not match.')
            had_saved_key=bool(ai_key_store.saved_key_info())
            settings_store.set_pin(new)
            try: local_crypto.rekey_pin(old,new)  # Re-seal PIN-encrypted data under the new PIN.
            except Exception: pass
            note=''
            if had_saved_key:
                try: rewrapped=ai_key_store.rewrap_for_new_pin(old,new)
                except (OSError,ValueError): rewrapped=False
                note='\n\nThe saved AI key now unlocks with the new PIN.' if rewrapped else '\n\nThe saved AI key could not be moved to the new PIN. Open AI settings and save the key again.'
            messagebox.showinfo('PIN updated','Staff PIN changed.'+note,parent=self)
        except (ValueError,OSError) as exc: messagebox.showerror('Could not update PIN',str(exc),parent=self)
    def update_lock_button(self):
        btn=getattr(self,'lock_staff_btn',None)
        if btn and btn.winfo_exists():
            btn.configure(image=self.icon_images['unlock_staff' if self.staff_unlocked else 'lock_staff'])
    def _sync_key_registration(self,*_):
        """Register/unregister the in-memory key with the log redactor on every change.

        Driven by a trace on the key StringVar so the registry matches memory whether
        the key arrived by typing, pasting, a programmatic set or a clear - no action
        call site can forget to register it.
        """
        value=self.key.get()
        old=getattr(self,'_registered_key','')
        if old and old!=value: logging_utils.unregister_secret(old)
        if value: logging_utils.register_secret(value)
        self._registered_key=value
    def _set_key_memory(self,value):
        """Set the in-memory AI key; the StringVar trace syncs the log redactor."""
        self.key.set(value or '')
    def lock_staff(self):
        self.staff_unlocked=False; self._set_key_memory(''); self.ai_generation+=1; self.update_lock_button()
        try: local_crypto.forget_pins()  # Re-lock PIN-sealed sales/recovery data too.
        except Exception: pass
        if self.current in ('Business settings','Price settings','AI settings','Sales reports','PC time'): self.show('Home')
        self.status.set('Staff access locked • session API key cleared')
    def _career_snapshot(self):
        if self.current=='Career documents': self.sync_career_entries()
        return {'category':self.doc_type.get(),'template':self.template.get(),'fields':{k:v.get() for k,v in self.values.items()},'draft':self.current_text(),'photo':self.cv_photo}
    def _sheet_snapshot(self):
        return {**self.sheet,'items':[dict(item) for item in self.sheet['items']]}
    def save_project(self,kind):
        if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
        snapshot=self._career_snapshot() if kind=='career' else self._sheet_snapshot()
        if kind=='career' and not snapshot['draft'].strip() and not any(x.strip() for x in snapshot['fields'].values()) and not snapshot['photo']:
            return messagebox.showinfo('No work to save','Enter a document or details first.',parent=self)
        if kind=='sheet' and not snapshot['items']: return messagebox.showinfo('No pictures','Add pictures first.',parent=self)
        if not messagebox.askyesno('Save private project','The project will include document details and copies of any photos. It is not encrypted. Save only where appropriate for the customer. Continue?',parent=self): return
        filename='career-project.cafeproject' if kind=='career' else 'picture-sheet.cafeproject'
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.cafeproject',filetypes=[('Café Desk project','*.cafeproject')],initialfile=filename)
        if path:self.saved_job('Saving project…',lambda:projects.save(kind,snapshot,path),lambda _:self.status.set(f'Project saved • {path} (keep it private; it includes photos)'),'project')
    def open_project(self,path=None,allow_recovery=False):
        if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
        path=path or filedialog.askopenfilename(parent=self,filetypes=[('Café Desk project','*.cafeproject')])
        if not path:return
        if not allow_recovery and settings_store.is_internal_path(path):
            return messagebox.showerror('Staff recovery required','Projects inside the Café Desk recovery or configuration folder require Staff recovery. Use Recover career / Recover picture sheet instead.',parent=self)
        def loaded(result):
            kind,data=result;what='career document' if kind=='career' else 'picture sheet'
            if not messagebox.askyesno('Open project',f'Opening this project replaces the current {what} in the workspace. Save your current work first if needed. Continue?',parent=self):return
            self.show('Home')
            if kind=='career':
                self.doc_type.set(data['category']);self.template.set(data['template']);self.doc_text=data['draft'];self.cv_photo=data['photo']
                for key,var in self.values.items():var.set(data['fields'].get(key,''))
                self.show('Career documents')
            else:self.sheet=data;self.show('A4 picture sheets')
            self.status.set('Project opened • included photos are temporary until saved again')
        session=self.session_temp.name
        self.job('Opening project…',lambda:projects.load(path,session,allow_internal=allow_recovery),loaded)
    def recovery_dir(self):return settings_store.settings_path().parent/'recovery'
    def recovery_exists(self):return any((self.recovery_dir()/(name+ext)).exists() for name in ('career','sheet') for ext in ('.cafeproject','.prev.cafeproject'))
    def delete_recovery_copies(self,notify=True):
        try:
            failed=self._recovery_store.clear()
        except OSError:
            # The cross-process publication lock is held by another instance that
            # is mid-publish. Deleting now could let that worker resurrect the file
            # afterwards, so report the failure instead of clearing unprotected.
            failed=['recovery-lock']
        if failed:messagebox.showwarning('Recovery files remain','Some recovery files could not be removed (another Café Desk instance may be saving). Check the recovery folder manually.',parent=self)
        elif notify:messagebox.showinfo('Recovery cleared','Recovery copies were deleted. Saved projects and original files were not deleted.',parent=self)
    def recover_project(self,kind):
        if not self.require_staff():return
        primary=self.recovery_dir()/(kind+'.cafeproject')
        prev=self.recovery_dir()/(kind+'.prev.cafeproject')
        candidates=[p for p in (primary,prev) if p.exists()]
        if not candidates:return messagebox.showinfo('No recovery copy','No recovery copy exists for this project type.',parent=self)
        session=self.session_temp.name
        def load_with_fallback():
            last_err=None
            for idx,cand in enumerate(candidates):
                try:
                    return projects.load(str(cand),session,allow_internal=True), idx>0
                except Exception as exc:
                    last_err=exc
            raise last_err
        def loaded(res):
            (proj_kind,data),used_fallback=res
            what='career document' if proj_kind=='career' else 'picture sheet'
            note='\n\nNote: The latest recovery file was unreadable, so the previous verified checkpoint (.prev.cafeproject) was loaded.' if used_fallback else ''
            if not messagebox.askyesno('Open recovery copy',f'Opening this recovery copy replaces the current {what} in the workspace. Save your current work first if needed.{note}\n\nContinue?',parent=self):return
            self.show('Home')
            if proj_kind=='career':
                self.doc_type.set(data['category']);self.template.set(data['template']);self.doc_text=data['draft'];self.cv_photo=data['photo']
                for key,var in self.values.items():var.set(data['fields'].get(key,''))
                self.show('Career documents')
            else:self.sheet=data;self.show('A4 picture sheets')
            self.status.set('Recovery project restored' + (' from previous checkpoint' if used_fallback else '') + ' • temporary until saved')
        self.job('Opening recovery copy…',load_with_fallback,loaded)
    def perform_recovery(self):
        if not self.recovery_enabled or self.busy:return
        career=self._career_snapshot();sheet=self._sheet_snapshot();jobs=[]
        if career['draft'].strip() or any(v.strip() for v in career['fields'].values()) or career['photo']:jobs.append(('career',career))
        if sheet['items']:jobs.append(('sheet',sheet))
        if not jobs:return
        generation=self._recovery_store.generation()
        def work():
            return self._recovery_store.save(generation,jobs)
        def on_fail(err_msg):
            self.status.set(f'Auto-recovery failed ({err_msg}) • save your work manually!')
            self._last_recovery_error=str(err_msg)
        self.job('Saving recovery copy…',work,lambda saved:self.status.set('Recovery copy saved locally • previous checkpoint retained • encrypted at rest with the staff PIN') if saved else None,error_cb=on_fail)
    def recovery_tick(self):
        try: self.perform_recovery()
        except Exception: self._log_exception('recovery_tick')
        finally: self.after(60000,self.recovery_tick)
    def remote_entitlement_tick(self):
        # Remote pause/resume and new approvals are applied on launch and every 10 minutes.
        self.after(600000,self.remote_entitlement_tick)
        try:
            cfg=settings_store.load_settings()
            if self._entitlement_sync_running or not cloud_sync.is_supabase_configured(cfg): return
            self._entitlement_sync_running=True
        except Exception:
            self._log_exception('remote_entitlement_tick')
            self._entitlement_sync_running=False
            return
        self._workers.run_remote_entitlement_sync(
            cfg,
            lambda result: self.events.put(('ok', self._finish_remote_entitlement_sync, result, None)),
        )
    def _finish_remote_entitlement_sync(self,result):
        self._entitlement_sync_running=False
        if not isinstance(result,dict) or not result.get('ok'): return
        revoked=result.get('revoked') or []
        activated=result.get('activated') or []
        if revoked:
            self.status.set('License access paused by the admin • contact support if unexpected')
            messagebox.showwarning('Café Desk access paused', 'This computer’s license was paused. Contact the Café Desk team to request approval again.\n\n'+'\n'.join(result.get('revocation_reasons') or []),parent=self)
            if license_guard.is_license_required() and not license_guard.current_license_status().get('valid'):
                self._enforce_licence_revocation(result.get('revocation_reasons') or [])
        elif activated:
            self.status.set('Cloud license approval applied successfully')
    def _consume_startup_update_notice(self):
        try:
            self._workers._pool.run(app_updater.cleanup_stale_staging)
            notice=app_updater.consume_last_update_result()
            if not isinstance(notice,dict): return
            if notice.get('status')=='completed':
                self.status.set(f'Updated to Café Desk v{APP_BUILD}  •  License, PIN, prices & sales history preserved')
            elif notice.get('status')=='failed':
                detail=str(notice.get('detail') or 'Installer could not finish.')
                self.status.set(f'Previous in-app update did not finish ({detail}) • still running v{APP_BUILD}')
        except Exception:
            self._log_exception('_consume_startup_update_notice')
    def remote_update_tick(self):
        # Quietly check for signed in-app updates after launch and every 4 hours.
        self.after(14400000,self.remote_update_tick)
        try:
            cfg=settings_store.load_settings()
            if self._update_check_running or not cloud_sync.is_supabase_configured(cfg): return
            self._update_check_running=True
        except Exception:
            self._log_exception('remote_update_tick')
            self._update_check_running=False
            return
        self._workers.run_app_update_badge(
            lambda: cloud_sync.check_for_app_update(cfg,current_version=APP_BUILD),
            lambda res: self.events.put(('ok',self._finish_silent_update_check,res,None)),
        )
    def _finish_silent_update_check(self,res):
        self._update_check_running=False
        if not isinstance(res,dict) or not res.get('ok'): return
        if app_updater.can_apply_in_app(res):
            was_known=bool(self._available_update and self._available_update.get('latest_version')==res.get('latest_version'))
            self._set_available_update(res,notify_status=not was_known)
            if self.current=='Home' and not was_known and not self.busy:
                try: self.show('Home')
                except Exception: pass
        else:
            self._set_available_update(None)
    def _set_available_update(self,res,notify_status=False):
        self._available_update=res if app_updater.can_apply_in_app(res) else None
        btn=getattr(self,'topbar_update_btn',None)
        if btn is not None and btn.winfo_exists():
            if self._available_update:
                ver=str(self._available_update.get('latest_version') or '').strip()
                btn.configure(text=f'↑ Update v{ver}' if ver else '↑ Update now')
                btn.pack(side='right',padx=(0,8),pady=15)
            else:
                btn.pack_forget()
        if notify_status and self._available_update and not self.busy:
            ver=str(self._available_update.get('latest_version') or '').strip()
            self.status.set(f'Update ready: Café Desk v{ver} — click “↑ Update v{ver}” in the top bar to update in-app')
    def _show_update_progress(self,version):
        self.update_progress_text.set(f'Downloading Café Desk v{version}…')
        self.update_progress_percent.set('Connecting…')
        self.update_progress_panel.grid()
        self.update_progress_bar.stop()
        self.update_progress_bar.configure(mode='indeterminate')
        self.update_progress_bar.start()
        self._update_progress_mode='indeterminate'
    def _set_update_progress(self,done_bytes,total_bytes):
        done=max(0,int(done_bytes or 0))
        total=max(0,int(total_bytes or 0))
        if total:
            if self._update_progress_mode!='determinate':
                self.update_progress_bar.stop()
                self.update_progress_bar.configure(mode='determinate')
                self._update_progress_mode='determinate'
            fraction=min(1.0,done/total)
            self.update_progress_bar.set(fraction)
            self.update_progress_percent.set(f'{int(fraction*100)}%')
            self.update_progress_text.set(
                f'Downloading update… {done/1048576:.1f} / {total/1048576:.1f} MB'
            )
        else:
            if self._update_progress_mode!='indeterminate':
                self.update_progress_bar.stop()
                self.update_progress_bar.configure(mode='indeterminate')
                self.update_progress_bar.start()
                self._update_progress_mode='indeterminate'
            self.update_progress_percent.set(f'{done/1048576:.1f} MB')
            self.update_progress_text.set('Downloading update…')
    def _hide_update_progress(self):
        self.update_progress_bar.stop()
        self.update_progress_panel.grid_remove()
        self._update_progress_mode='determinate'
    def _confirm_ready_for_update_restart(self,latest_version):
        if self.busy:
            messagebox.showinfo('Please wait','Wait for the current task to finish before restarting for the update.',parent=self)
            return False
        if saved_services.unprotected_sales(self.receipt_items) and not messagebox.askyesno(
            'Saved sales are not protected',
            'Some saved work has neither a sales record nor a durable retry copy. Retry Record sale from Receipts first, or restart anyway?',
            parent=self,
        ):
            return False
        if self.has_unsaved_work() and not messagebox.askyesno(
            f'Restart into Café Desk v{latest_version}?',
            f'Save any open customer drafts, scans, OCR text, PDF queues, cards or forms before Café Desk restarts into v{latest_version}.\n\nRestart and apply the update now?',
            parent=self,
        ):
            self.status.set(f'Update v{latest_version} verified & ready — save your work, then click “↑ Update v{latest_version}” to restart')
            return False
        return True
    def _apply_prepared_update_and_restart(self,prepared):
        if not self._confirm_ready_for_update_restart(prepared.version):
            return False
        # Clean up session temp BEFORE spawning the external updater and never block
        # exit with a modal warning dialog once the child PID-waiter has started.
        self._recovery_store.invalidate()
        try: self.session_temp.cleanup()
        except OSError: pass
        try:
            app_updater.apply_prepared_update(prepared)
        except Exception as exc:
            messagebox.showerror('Could not apply update',str(exc),parent=self)
            return False
        self._prepared_update=None
        self.destroy()
        return True
    def check_and_update_in_app(self):
        if self.busy:
            return messagebox.showinfo('Please wait','Another task is still running.',parent=self)
        cfg=settings_store.load_settings()
        if not cloud_sync.is_supabase_configured(cfg):
            return messagebox.showinfo(
                'Configure Cloud Updates',
                'Add your Supabase Project URL and Public Anon Key in Business Settings → Multi-PC Shop & Supabase Cloud Sync to enable 1-click in-app updates.',
                parent=self,
            )
        def _run_chk():
            return {
                'update': cloud_sync.check_for_app_update(cfg,current_version=APP_BUILD),
                'announcements': cloud_sync.fetch_app_announcements(cfg),
            }
        def _done_chk(result):
            res=result['update']
            announcements=result.get('announcements') or []
            if announcements:
                notice_text='\n\n'.join(f"{str(a.get('title') or 'Café Desk notice')}\n{str(a.get('message') or '')}" for a in announcements[:5])
                messagebox.showinfo('Café Desk news & offers',notice_text,parent=self)
            if not res.get('ok'):
                return messagebox.showerror('Update Check Failed',str(res.get('error') or 'Could not check updates.'),parent=self)
            if not res.get('update_available'):
                self._set_available_update(None)
                self.status.set(f'Up to date • Café Desk v{APP_BUILD}')
                if self.current=='About & contact':
                    try: self.show('About & contact')
                    except Exception: pass
                return messagebox.showinfo('Up to Date',f'You already have the latest Café Desk version (v{APP_BUILD}).',parent=self)
            self._set_available_update(res)
            if self.current=='About & contact':
                try: self.show('About & contact')
                except Exception: pass
            self.start_in_app_update(res)
        self.job('Checking for Café Desk updates…',_run_chk,_done_chk)
    def start_in_app_update(self,res=None):
        if self.busy:
            return messagebox.showinfo('Please wait','Another task is still running.',parent=self)
        target_res=res if isinstance(res,dict) else self._available_update
        if not isinstance(target_res,dict) or not target_res.get('update_available'):
            return self.check_and_update_in_app()
        ver=str(target_res.get('latest_version') or '').strip()
        notes=target_res.get('release_notes') or 'Bug fixes and improvements.'
        mode=app_updater.detect_install_mode()
        if not str(target_res.get('signature') or '').strip() and not str(target_res.get('portable_signature') or '').strip():
            return messagebox.showwarning(
                'Update Not Signed',
                f'Version {ver} is published but is NOT signed by the Café Desk team.\n\n'
                'For safety Café Desk will not apply an unverified update. '
                'Ask the Café Desk team to publish a signed release, then check again.',
                parent=self,
            )
        if mode=='source':
            return messagebox.showinfo(
                f'Update v{ver} Available (Source Mode)',
                f'Café Desk v{ver} is available (you are running v{APP_BUILD} from a Python source checkout).\n\n'
                'Run `git pull` to update source files. Packaged Windows and USB portable builds apply updates in-place automatically.',
                parent=self,
            )
        try:
            app_updater.select_release_package(target_res,mode)
        except app_updater.UnsignedUpdateError:
            return messagebox.showwarning(
                'Update Not Signed',
                f'Version {ver} is published without an official Café Desk signature for this edition.\n\n'
                'Ask the Café Desk team to publish a signed release, then check again.',
                parent=self,
            )
        except Exception as exc:
            return messagebox.showerror('Update Unavailable',str(exc),parent=self)

        # If this exact update was already staged & verified earlier in the session, re-verify
        # its SHA-256 and extracted payload (closes TOCTOU in %TEMP%) and apply immediately.
        prep=self._prepared_update
        if prep is not None and prep.version==ver.lstrip('vV'):
            if app_updater.is_prepared_update_intact(prep):
                self._apply_prepared_update_and_restart(prep)
                return
            self._prepared_update=None

        ask_msg=(
            f'Café Desk v{ver} is ready to install inside the app (you have v{APP_BUILD}).\n\n'
            f"What's new:\n{notes}\n\n"
            'Update in-place now and restart Café Desk automatically?\n'
            '(No separate download or setup wizard needed — your computer license, PIN, prices, and sales history stay untouched.)'
        )
        if not messagebox.askyesno('Update Café Desk In-App',ask_msg,parent=self):
            return

        self._show_update_progress(ver)
        progress_gate={'last':0.0}
        def _progress(done_bytes,total_bytes):
            now_t=time.monotonic()
            if total_bytes and done_bytes<total_bytes and (now_t-progress_gate['last'])<0.15:
                return
            progress_gate['last']=now_t
            self.events.put(('ok',lambda progress:self._set_update_progress(*progress),(done_bytes,total_bytes),None))

        def _run_stage():
            return app_updater.prepare_in_app_update(target_res,install_mode=mode,progress_cb=_progress)
        def _done_stage(prepared):
            self._prepared_update=prepared
            self.update_progress_bar.stop()
            self.update_progress_bar.configure(mode='determinate')
            self.update_progress_bar.set(1)
            self._update_progress_mode='determinate'
            self.update_progress_percent.set('100%')
            self.update_progress_text.set('Download verified • preparing restart…')
            self.status.set(f'Release signature & SHA-256 verified for v{prepared.version} • restarting Café Desk…')
            if not self._apply_prepared_update_and_restart(prepared):
                self._hide_update_progress()
        def _stage_failed(error):
            self._hide_update_progress()
            self.status.set(f'Update failed: {error}')
        self.job(f'Updating Café Desk to v{ver} in-app…',_run_stage,_done_stage,error_cb=_stage_failed,timeout=600)
    def projects_screen(self):
        self.heading(self.body,'Projects & recovery','Save your work to reopen and keep working later.')
        box=card(self.body);box.pack(fill='x',pady=(0,12));label(box,'Save or open a project',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,4))
        label(box,'A project includes the document or picture-sheet layout and copies of its photos. It is not encrypted.',size=12,color=MUTED,wraplength=720,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        action_row(box,
                   primary=(('Save career project',lambda:self.save_project('career')),),
                   secondary=(('Save picture sheet',lambda:self.save_project('sheet')),
                              ('Open a project',self.open_project)),
                   pady=(0,18))
        box=card(self.body);box.pack(fill='x',pady=(0,12));label(box,'Optional recovery copies',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,4))
        label(box,'When enabled, a local copy is saved about every 60 seconds into:\n'+str(self.recovery_dir())+'\nIt includes private text and photos and is encrypted at rest (sealed with the staff PIN). Keep the computer and backups secure.',size=12,color=MUTED,wraplength=720,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        toggle=ctk.BooleanVar(value=self.recovery_enabled)
        def change():
            if toggle.get():
                if not messagebox.askyesno('Enable recovery?', 'Recovery saves customer text and photos to this computer about every 60 seconds, including after a crash or normal exit. The copies are encrypted at rest with the staff PIN. Get customer permission and use Next customer when finished. Enable?',parent=self):toggle.set(False);return
                self.recovery_enabled=True;self.after(1200,self.perform_recovery)
            else:
                self.recovery_enabled=False
                self._recovery_store.invalidate()
        ctk.CTkSwitch(box,text='Save recovery copies during this session',variable=toggle,command=change).pack(anchor='w',padx=20,pady=(0,14))
        recovery_row=action_row(box,
                   secondary=(('Recover career',lambda:self.recover_project('career')),
                              ('Recover picture sheet',lambda:self.recover_project('sheet'))),
                   pady=(0,14))
        def delete():
            if self.busy:return messagebox.showinfo('Please wait','Wait until the current task finishes.',parent=self)
            if not self.require_staff():return
            if messagebox.askyesno('Delete recovery copies?','Delete the local career and picture-sheet recovery copies? Saved project files are not deleted.',parent=self):self.recovery_enabled=False;toggle.set(False);self.delete_recovery_copies()
        destroy_row=button_row(box,pady=(0,18));button(destroy_row,'Delete recovery copies',delete,ghost=True).pack(side='left')
    def _telemetry_card(self):
        """Visible, always-available switch for the anonymized usage counters (default OFF)."""
        box=card(self.body);box.pack(fill='x',pady=(0,10))
        label(box,'Anonymous usage statistics (optional)',size=15,bold=True,color='#B9FF70').pack(anchor='w',padx=18,pady=(16,4))
        label(box,
              'OFF by default. When enabled, Café Desk sends small counters to the developer so it is clear '
              'which tools cafés actually use. It never sends document contents, filenames, scanned images, '
              'OCR text, customer names or sales figures.\n\n'
              'What IS sent: this computer’s Machine ID, the business/shop name, station name, the city label '
              'you entered, app version, operating system, and how many times each sidebar screen was opened.',
              size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,10))
        var=ctk.BooleanVar(value=bool(self._telemetry_enabled))
        def toggle():
            enabled=bool(var.get())
            if enabled and not messagebox.askyesno(
                'Share anonymous usage statistics?',
                'Send anonymous usage counters and this computer’s Machine ID, business/town labels and app version '
                'to the developer’s Supabase project?\n\n'
                'No document contents, filenames, images, OCR text, customer details or sales amounts are sent.\n\n'
                'You can switch this off again at any time on this screen.',
                parent=self,
            ):
                var.set(False); return
            try:
                settings_store.save_telemetry_preference(enabled)
            except Exception as exc:
                var.set(not enabled)
                return messagebox.showerror('Could not save preference',str(exc),parent=self)
            self._telemetry_enabled=enabled
            self._telemetry_consent_asked=True
            with self._telemetry_lock:
                if not enabled:
                    self._telemetry_counts.clear()
                    self._pending_online_seconds=0
                    self._telemetry_online_anchor=0.0
                else:
                    # Start a fresh online-duration window; never bank pre-consent time.
                    self._pending_online_seconds=0
                    self._telemetry_online_anchor=time.monotonic()
            self.status.set('Anonymous usage statistics ' + ('enabled • thank you' if enabled else 'disabled • nothing is uploaded'))
        ctk.CTkSwitch(box,text='Share anonymous usage statistics',variable=var,command=toggle).pack(anchor='w',padx=18,pady=(0,10))
        label(box,'Turning this off also stops the online station heartbeat. Licences, updates and key sync still work.',
              size=11,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,16))

    def _maybe_ask_telemetry_consent(self):
        """Ask once, on the Home screen, whether this café wants to share usage counters."""
        try:
            if self._telemetry_consent_asked or self._telemetry_enabled: return
            if not self.current=='Home': return
            self._telemetry_consent_asked=True
            answer=messagebox.askyesno(
                'Help improve Café Desk?',
                'May Café Desk send anonymous usage statistics to the developer?\n\n'
                '• Default is NO — nothing is uploaded unless you agree.\n'
                '• Only screen-open counters, this computer’s Machine ID, your business/town labels and the app version.\n'
                '• Never document contents, filenames, images, OCR text, customer details or sales amounts.\n\n'
                'You can change this later in Help & privacy.',
                parent=self,
            )
            settings_store.save_telemetry_preference(bool(answer))
            self._telemetry_enabled=bool(answer)
            self.status.set('Anonymous usage statistics ' + ('enabled • thank you' if answer else 'left off • nothing is uploaded'))
        except Exception:
            self._log_exception('telemetry consent')

    def open_online_templates(self):
        from online_templates_ui import OnlineTemplatesDialog
        dlg=getattr(self,'_online_templates_dlg',None)
        if dlg is not None and dlg.winfo_exists():
            dlg.lift(); dlg.focus_force(); return
        self._online_templates_dlg=OnlineTemplatesDialog(self)

    def quick_help(self):
        messages={
            'Home':'Use the menu to choose a tool. Open Help & privacy for a step-by-step guide.',
            'Projects & recovery':'Save a career or picture-sheet project with its photos, or open a saved project. Recovery copies are encrypted at rest with the staff PIN.',
            'PC time':'Start an hourly timer per PC. The counter warns when time is up; ending a session records the charge as a normal sale (proof of usage).',
            'Help & privacy':'Read the quick steps below, use the direct link to download Tesseract OCR, or delete a selected customer file (staff).',
            'About & contact':'View Café Desk version details, WhatsApp and email contacts — click to open or copy.',
            'Price list':'Search the read-only price list. Staff add prices and units in PIN-protected Price settings.',
            'PDF tools':'Add PDFs, arrange them, then merge and save. Extract or split pages, or unlock password-protected PDFs (paid Machine-ID add-on with admin approval).',
            'Print station':'Start phone printing and show the QR code: customers scan it, send files and get a 4-digit pickup code. Plug in a USB drive to list its PDFs, pictures and Office files. Jobs wait in the queue until you press Print; the per-page price is added to Receipts and the file is deleted after printing.',
            'Bluetooth files':'On Windows, pair the phone in Bluetooth settings, open the Windows Bluetooth transfer window, and choose Receive files. After saving, select the file to use it in Café Desk.' ,
            'Scan & images':'On Windows, find and select a WIA scanner, then scan each page in the app and save a PDF. Preview selected images and recognise English text with OCR (direct Tesseract download link is in Help & privacy).',
            'A4 picture sheets':'Add images, choose a layout, move and resize in Free layout, then save a PDF or project. Print PDFs at actual size.',
            'Career documents':'Add your details, create and edit a draft, then choose the Document type and Template right beside the live A4 preview (click the enlarge icon to inspect full size).',
            'Cards & invitations':'Design Business cards or Invitation cards across all 13 templates, preview a single card or A4 sheet live, and save printable A4 PDFs with optional trim marks.',
            'Forms creator':'Build printable or digitally fillable AcroForm A4 PDFs — general applications, affidavits, consent forms, customer intake sheets, or custom fields.',
            'Receipts':'Saved customer exports automatically add priced services to receipts and sales history. Saving a receipt also records any manual lines, without duplicating saved work.',
            'Sales reports':'Choose a date range to view locally recorded totals, export a CSV or save a selected sale record. Simple internal service log — payment status, cash/card drawer reconciliation and tax/VAT are NOT calculated.',
            'Price settings':'Enter each business service and price on its own line as service | price. Include units in the service name.',
            'Business settings':'Change the business name, icon, logo or staff PIN. Settings are local to this computer user.',
            'AI settings':'Enter your API key (optionally save it encrypted with the staff PIN) — Google Gemini (AIza... from aistudio.google.com/api-keys), OpenRouter, OpenAI, Groq, DeepSeek or custom URL. Confirm before sending any draft.\n\nShortcuts: F1 = Quick help  •  Ctrl+L = Lock staff  •  Ctrl+Shift+N = Next customer'}
        messagebox.showinfo('Quick help • '+self.current,messages.get(self.current,'Open Help & privacy for the full guide.'),parent=self)
    def open_user_manual(self):
        root=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent)); path=root/'cafe-desk-manual.html'
        try:
            if not path.exists(): raise FileNotFoundError('The full HTML manual is missing from this installation.')
            if not webbrowser.open(path.as_uri()): raise RuntimeError('Could not open your browser.')
            self.status.set('Opened full Café Desk Manual & Sales Guide in your browser')
        except Exception as exc: messagebox.showerror('Could not open manual',str(exc),parent=self)
    def _build_notice_card(self):
        """One quiet, owner-only line about build hygiene — never an error dialog.

        Release builds (real owner key applied) render nothing here at all. Preview builds
        show a calm notice with the exact fix, so the person who owns the build still gets
        told while a café's counter PC never looks broken or unsafe.
        """
        if not license_guard.is_demo_public_key_active():
            return
        note=card(self.body);note.pack(fill='x',pady=(0,10))
        label(note,'Admin notice  •  preview build',size=11,bold=True,color='#FFDBA2').pack(anchor='w',padx=18,pady=(14,3))
        label(note,license_guard.OWNER_BUILD_NOTE,size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,6))
        label(note,license_guard.demo_key_warning() or '',size=11,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,8))
        steps='   →   '.join(f'{title}: {cmd}' for title,cmd in license_guard.OWNER_BUILD_FIX_STEPS)
        label(note,steps,size=11,color='#C9D4E6',wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,14))
    def help_screen(self):
        self.heading(self.body,'Help & privacy','A quick guide for staff and customers.')
        manual_banner=card(self.body);manual_banner.pack(fill='x',pady=(0,10))
        label(manual_banner,'Full Printable User Manual, Menu Guide & Sales Handbook',size=15,bold=True,color=LIME).pack(anchor='w',padx=18,pady=(15,4))
        label(manual_banner,'Open the complete formatted HTML handbook (all 19 sidebar tools, 5-minute shop setup, 30-second pitch & printable A4 handout) locally in your browser.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,10))
        button(manual_banner,'Open Full Manual & Sales Guide (HTML)  ↗',self.open_user_manual,fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(anchor='w',padx=18,pady=(0,15))
        self._build_notice_card()
        sections=[('1  Set prices','A staff member opens Price settings, enters each service and price (include units such as per page), and saves. Everyone can view the read-only Price list.'),('2  Create a CV','Open Career documents, choose a template, add details and optionally a photo. Create the draft, edit it, then save a PDF or a project to continue later.'),('3  Merge PDFs','In the CV screen, add the draft to PDF merge, or open PDF tools and add existing PDFs. Arrange them and save the merged file.'),('4  Scan and extract text','Open Scan & images. On Windows, find and select a WIA scanner, scan each page and save a PDF. Alternatively use your scanner app. Preview selected images and extract English text with Tesseract OCR (direct download link below).'),('5  Print photos','Open A4 picture sheets, add pictures and choose a layout or custom dimensions. Save the PDF, then print from your PDF viewer at actual size.'),('6  Receipts and reports','Successfully saved customer exports automatically appear in Receipts and sales totals. Saving a receipt records manual lines too. PC time charges also land here as normal sales. Unsaved drafts and temporary files never count. Sales reports offer Today and This month. Payment and tax are not tracked.'),('7  Finish with a customer','Use Next customer to clear the current workspace, temporary merge files and recovery copies and lock staff. Saved files and originals stay on the computer.')]
        for title,description in sections:
            box=card(self.body);box.pack(fill='x',pady=(0,8));label(box,title,size=14,bold=True).pack(anchor='w',padx=18,pady=(14,4));label(box,description,size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,14))
        ocr_box=card(self.body);ocr_box.pack(fill='x',pady=(0,10))
        label(ocr_box,'Direct download: Tesseract OCR (for English text recognition)',size=15,bold=True,color='#B9FF70').pack(anchor='w',padx=18,pady=(16,4))
        label(ocr_box,'If you share Café Desk with another computer, install Tesseract OCR (keep English language data ticked during setup), then restart Café Desk. Click a direct link below or copy the URL.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,10))
        def open_ocr_url(direct_exe=False):
            try:
                url=services.open_tesseract_link(direct_installer=direct_exe)
                self.status.set('Opened Tesseract OCR download link in your browser  •  '+url)
            except ValueError as exc:
                messagebox.showerror('Could not open link',str(exc),parent=self)
        def copy_ocr_url():
            self.clipboard_clear();self.clipboard_append(services.TESSERACT_DOWNLOAD_URL);self.update_idletasks()
            self.status.set('Copied Tesseract OCR link to clipboard')
            messagebox.showinfo('Link copied',f'Copied to clipboard:\n{services.TESSERACT_DOWNLOAD_URL}',parent=self)
        ocr_btns=ctk.CTkFrame(ocr_box,fg_color='transparent');ocr_btns.pack(fill='x',padx=18,pady=(0,10))
        button(ocr_btns,'Download Tesseract OCR (Windows .exe)  ↗',lambda:open_ocr_url(True),fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(side='left',padx=(0,BTN_PADX))
        button(ocr_btns,'Open downloads page  ↗',lambda:open_ocr_url(False),secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(ocr_btns,'Copy link',copy_ocr_url,ghost=True).pack(side='left')
        url_entry=entry(ocr_box);url_entry.insert(0,services.TESSERACT_DOWNLOAD_URL);url_entry.configure(state='readonly');url_entry.pack(fill='x',padx=18,pady=(0,16))
        self._telemetry_card()
        usb_box=card(self.body);usb_box.pack(fill='x',pady=(0,10))
        label(usb_box,'Share Café Desk to other computers via USB',size=15,bold=True,color='#B9FF70').pack(anchor='w',padx=18,pady=(16,4))
        mode_note='ACTIVE (saving inside CafeDeskData beside the app)' if settings_store.is_portable_data_mode() else 'Per-PC mode (create a "CafeDeskData" folder beside CafeDesk.exe to store prices/settings on USB)'
        label(usb_box,'1. Build once on Windows by double-clicking packaging\\build-windows.bat (or download CafeDesk-Windows-USB-Portable.zip from GitHub Actions on the repository).\n2. Copy the ENTIRE CafeDesk folder (including _internal) onto a USB flash drive — target Windows 10/11 PCs run CafeDesk.exe directly with NO Python installation needed.\n3. Optional USB Portable Data Mode: '+mode_note+'.\n4. Optional USB OCR: install Tesseract OCR on the target PC or place a Tesseract-OCR folder right inside the USB CafeDesk folder.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,16))
        box=card(self.body);box.pack(fill='x',pady=(0,12));label(box,'Privacy, local data folders & file removal',size=15,bold=True).pack(anchor='w',padx=18,pady=(16,4));label(box,'Staff access locks after five minutes without activity. The PIN is basic app-level protection — run Café Desk inside a standard (non-Administrator) Windows/OS kiosk user account on shared PCs.\n\n• Session temp folder (wiped on Next customer & app close): '+str(self.session_temp.name)+'\n• App configuration, sales & recovery folder (protected from public exports): '+str(settings_store.settings_path().parent)+'\n\nNext customer clears in-app workspace data, temporary merge copies and recovery files, and locks staff, without deleting customer-saved PDFs or Downloads/Bluetooth files. A staff member can deliberately remove a selected customer file below.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=18,pady=(0,12))
        hbtns=ctk.CTkFrame(box,fg_color='transparent');hbtns.pack(fill='x',padx=18,pady=(0,18))
        button(hbtns,'Delete a selected customer file',self.delete_selected_file,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        def open_data_folder():
            if not self.require_staff():return
            folder=str(settings_store.settings_path().parent)
            Path(folder).mkdir(parents=True,exist_ok=True,mode=0o700)
            try:
                if sys.platform.startswith('win'):os.startfile(folder)
                elif sys.platform=='darwin':subprocess.Popen(['open',folder])
                else:subprocess.Popen(['xdg-open',folder])
            except Exception:messagebox.showinfo('Local data folder',f'App configuration & recovery folder:\n{folder}',parent=self)
        button(hbtns,'Staff: open local data folder',open_data_folder,ghost=True).pack(side='left')
    def about_screen(self):
        self.heading(self.body,'About & contact','Information about Café Desk, licence details and developer contacts.')
        hero=card(self.body);hero.pack(fill='x',pady=(0,12))
        top=ctk.CTkFrame(hero,fg_color='transparent');top.pack(fill='x',padx=20,pady=(18,10))
        ctk.CTkLabel(top,text='',image=self.icon_images[self.business_icon]).pack(side='left',padx=(0,14))
        info_col=ctk.CTkFrame(top,fg_color='transparent');info_col.pack(side='left')
        label(info_col,f'{self.business_name.get()}  •  Café Desk Document Studio',size=18,bold=True).pack(anchor='w')
        label(info_col,f'Version {APP_BUILD}  •  Local-first desktop workspace',size=12,bold=True,color=LIME).pack(anchor='w',pady=(2,0))
        label(hero,'Café Desk helps copy shops, print shops, typing centres and internet-café document desks handle everyday paperwork locally on one workspace: PDF merge/split/extract, WIA scanning, English OCR, A4 picture sheets, 13-template CVs & cover letters, 13-template business & invitation cards, printable & AcroForm-fillable forms, Bluetooth file shortcuts, price lists, simple receipts, and a PC time timer that charges hourly PC use as a normal sale. It is a document studio with simple usage metering — it does not lock or unlock client PCs or manage prepaid/postpaid accounts or vouchers.',size=12,color=MUTED,wraplength=760,justify='left').pack(anchor='w',padx=20,pady=(0,18))

        def open_link(url,desc):
            try:
                services.open_external_url(url)
                self.status.set(f'Opened {desc}')
            except ValueError as exc:
                messagebox.showerror('Could not open link',str(exc),parent=self)
        def copy_val(val,desc):
            self.clipboard_clear();self.clipboard_append(val);self.update_idletasks()
            self.status.set(f'Copied {desc} to clipboard')
            messagebox.showinfo('Copied',f'{desc} copied to clipboard:\n{val}',parent=self)

        contact_box=card(self.body);contact_box.pack(fill='x',pady=(0,12))

        # --- Seamless In-App Self-Updater Card ---
        upd_box=card(self.body); upd_box.pack(fill='x',pady=(0,12),before=contact_box)
        label(upd_box,'In-App Updates & Online Key Sync',size=16,bold=True,color=LIME).pack(anchor='w',padx=20,pady=(18,4))
        label(
            upd_box,
            f'Current installed version: v{APP_BUILD}. Updates download in the background, verify the official Ed25519 signature and SHA-256 checksum, apply in-place, and reopen Café Desk automatically — no separate app download or reinstall needed. Your license, PIN, price list, and sales history stay untouched.',
            size=12,color=MUTED,wraplength=740,justify='left',
        ).pack(anchor='w',padx=20,pady=(0,12))

        def update_dot_state(res_obj):
            if not update_dot.winfo_exists(): return
            available=bool(isinstance(res_obj,dict) and res_obj.get('update_available'))
            ver=str((res_obj or {}).get('latest_version') or '').strip()
            if available and app_updater.can_apply_in_app(res_obj):
                update_dot.configure(text=f'● v{ver} ready to install in-app' if ver else '● Update ready')
                update_dot.pack(side='left',before=check_updates_button,padx=(0,10))
                if check_updates_button.winfo_exists():
                    check_updates_button.configure(text=f'Update to v{ver} Now' if ver else 'Update In-App Now')
            elif available:
                cur_mode=app_updater.detect_install_mode()
                sub='source checkout' if cur_mode=='source' else 'awaiting release signature'
                update_dot.configure(text=f'● v{ver} available ({sub})' if ver else f'● Update available ({sub})')
                update_dot.pack(side='left',before=check_updates_button,padx=(0,10))
                if check_updates_button.winfo_exists():
                    check_updates_button.configure(text='Check & Update In-App')
            else:
                update_dot.pack_forget()
                if check_updates_button.winfo_exists():
                    check_updates_button.configure(text='Check & Update In-App')

        def sync_keys_online_click():
            cfg=settings_store.load_settings()
            if not cloud_sync.is_supabase_configured(cfg):
                return messagebox.showinfo(
                    'Cloud Not Configured',
                    'Add your Supabase Project URL and Public Anon Key in Business Settings first, or enter keys offline below.',
                    parent=self,
                )
            def _do_k():
                return cloud_sync.sync_machine_entitlements_from_cloud(cfg)
            def _done_k(res):
                act=res.get('activated') or []
                rev=res.get('revoked') or []
                msg_lines=[]
                if act: msg_lines.append('Activated / refreshed:\n• ' + '\n• '.join(act))
                if rev: msg_lines.append('Remotely revoked:\n• ' + '\n• '.join(rev))
                if not msg_lines: msg_lines.append(f"Checked Machine ID {res.get('machine_id')}: no new cloud keys waiting.")
                messagebox.showinfo('Online Key Sync',('\n\n'.join(msg_lines)),parent=self)
                self.show('About & contact')
            self.job('Syncing Machine ID approvals from cloud…',_do_k,_done_k)

        urow=ctk.CTkFrame(upd_box,fg_color='transparent'); urow.pack(fill='x',padx=20,pady=(0,18))
        known_ver=str((self._available_update or {}).get('latest_version') or '').strip() if self._available_update else ''
        update_dot=ctk.CTkLabel(urow,text=f'● v{known_ver} ready to install in-app' if known_ver else '● Update available',text_color='#FFCC66',font=('Segoe UI',11,'bold'))
        check_updates_button=button(
            urow,
            f'Update to v{known_ver} Now' if known_ver else 'Check & Update In-App',
            lambda:self.start_in_app_update(self._available_update) if self._available_update else self.check_and_update_in_app(),
            fg_color=LIME,hover_color='#A9EB65',text_color='#142018',
        )
        check_updates_button.pack(side='left',padx=(0,BTN_PADX))
        if known_ver:
            update_dot.pack(side='left',before=check_updates_button,padx=(0,10))
            button(urow,'Check Again',self.check_and_update_in_app,ghost=True).pack(side='left',padx=(0,BTN_PADX))
        button(urow,'Sync Approved Keys Online',sync_keys_online_click,secondary=True).pack(side='left')
        if cloud_sync.is_supabase_configured(settings_store.load_settings()):
            self._workers.run_app_update_badge(
                lambda: cloud_sync.check_for_app_update(settings_store.load_settings(), current_version=APP_BUILD),
                lambda res: self.events.put((
                    'ok',
                    lambda r: (
                        self._set_available_update(r if r.get('update_available') else None),
                        update_dot_state(r),
                    ) if isinstance(r, dict) and r.get('ok') else None,
                    res,
                    None,
                )),
            )
        lic_status=license_guard.current_license_status()
        lic_box=card(self.body);lic_box.pack(fill='x',pady=(0,12),before=contact_box)

        # ---- Licence card: status pill + one summary line + expiry meter -----------
        # The old card opened with a paragraph of red DEMO-SIGNING-KEY text. A customer
        # reading that assumed the app was cracked or infected. Build hygiene now lives
        # behind a quiet "About this build" toggle, and the licence itself reads as a
        # clear, calm status: active / expiring / unactivated, with days left at a glance.
        lhead=ctk.CTkFrame(lic_box,fg_color='transparent');lhead.pack(fill='x',padx=20,pady=(18,4))
        label(lhead,'1-Year Computer License & Machine ID',size=16,bold=True).pack(side='left')
        mid_val=lic_status.get('machine_id') or license_guard.get_machine_id()
        if lic_status.get('valid'):
            days_left=int(lic_status.get('days_remaining',0) or 0)
            if days_left<=14:
                pill_text,pill_fg,pill_tx,accent='EXPIRING SOON','#4A2F22','#FFD9A8','#FFB463'
            elif days_left<=30:
                pill_text,pill_fg,pill_tx,accent='RENEWAL DUE','#3A3320','#FFE9B0','#FFD36E'
            else:
                pill_text,pill_fg,pill_tx,accent='LICENSED','#20301F','#CBF5A8',LIME
        else:
            days_left=0
            pill_text,pill_fg,pill_tx,accent='NOT ACTIVATED','#332B1F','#FFE0AE','#FFCC66'
        ctk.CTkLabel(lhead,text=f' {pill_text} ',fg_color=pill_fg,corner_radius=20,text_color=pill_tx,
                     font=ctk.CTkFont(family=FONT,size=10,weight='bold')).pack(side='right',pady=(3,0))

        if lic_status.get('valid'):
            seat_badge=''
            if lic_status.get('seat_no') and lic_status.get('seat_max'):
                seat_badge=f"  •  Seat {lic_status['seat_no']} of {lic_status['seat_max']}"
                if lic_status.get('seat_label'):
                    seat_badge+=f" ({lic_status['seat_label']})"
            elif lic_status.get('shop_id'):
                seat_badge=f"  •  Shop {lic_status['shop_id']}"
            label(lic_box,f'Licensed to {lic_status["customer"]}{seat_badge}',size=13,bold=True,color=INK).pack(
                anchor='w',padx=20,pady=(0,2))
            label(lic_box,f'Valid until {lic_status["expires_at"]}  •  {days_left} days remaining',size=12,color=MUTED).pack(
                anchor='w',padx=20,pady=(0,10))
            # A quiet meter answers "how long have I got?" without reading a sentence.
            meter=ctk.CTkFrame(lic_box,fg_color='#141C2B',corner_radius=6,height=8)
            meter.pack(fill='x',padx=20,pady=(0,14));meter.pack_propagate(False)
            fill_pct=max(0.02,min(1.0,days_left/365))
            ctk.CTkFrame(meter,fg_color=accent,corner_radius=6,height=8).place(relwidth=fill_pct,relheight=1.0,x=0,y=0)
        else:
            label(lic_box,f'Developer / unactivated mode  •  {lic_status.get("reason","No per-PC license installed yet.")}',
                  size=12,bold=True,color='#FFDBA2',wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,12))

        # ---- Owner-only build notice, collapsed by default --------------------------
        if license_guard.is_demo_public_key_active():
            note=ctk.CTkFrame(lic_box,fg_color='#182231',corner_radius=12,border_width=1,border_color=BORDER)
            note.pack(fill='x',padx=20,pady=(0,14))
            nrow=ctk.CTkFrame(note,fg_color='transparent');nrow.pack(fill='x',padx=14,pady=(10,10))
            label(nrow,'About this build',size=12,bold=True,color=INK).pack(side='left',padx=(0,8))
            label(nrow,'preview / admin build',size=11,color=MUTED).pack(side='left')
            body=ctk.CTkFrame(note,fg_color='transparent')
            detail_open={'v':False}
            def toggle_note():
                if detail_open['v']:
                    body.pack_forget();toggle_btn.configure(text='Why am I seeing this?  ▾')
                else:
                    body.pack(fill='x',padx=14,pady=(0,12));toggle_btn.configure(text='Hide details  ▴')
                detail_open['v']=not detail_open['v']
            toggle_btn=ctk.CTkButton(nrow,text='Why am I seeing this?  ▾',command=toggle_note,corner_radius=8,height=30,
                                     width=200,fg_color='transparent',hover_color=SOFT,text_color=LIME,border_width=1,border_color=BORDER,
                                     font=ctk.CTkFont(family=FONT,size=12,weight='bold'))
            toggle_btn.pack(side='right')
            label(body,license_guard.OWNER_BUILD_NOTE,size=12,color='#D9E2F2',wraplength=660,justify='left').pack(
                anchor='w',pady=(0,10))
            for step_title,step_cmd in license_guard.OWNER_BUILD_FIX_STEPS:
                step_row=ctk.CTkFrame(body,fg_color='#0F1725',corner_radius=8)
                step_row.pack(fill='x',pady=(0,6))
                label(step_row,step_title,size=11,bold=True,color=LIME).pack(anchor='w',padx=10,pady=(6,0))
                ctk.CTkLabel(step_row,text=step_cmd,text_color=MUTED,anchor='w',
                             font=ctk.CTkFont(family='Consolas',size=11)).pack(anchor='w',padx=10,pady=(0,6))
            label(body,license_guard.OWNER_BUILD_BENEFIT,size=11,color=MUTED,wraplength=660,justify='left').pack(
                anchor='w',pady=(2,0))

        mrow=ctk.CTkFrame(lic_box,fg_color='transparent');mrow.pack(fill='x',padx=20,pady=(0,10))
        m_entry=entry(mrow);m_entry.insert(0,f'Machine ID: {mid_val}');m_entry.configure(state='readonly');m_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        button(mrow,'Copy',lambda:copy_val(mid_val,'Machine ID'),ghost=True).pack(side='left',padx=(0,BTN_PADX))
        button(mrow,'Enter / Renew 1-Year Key',lambda:license_ui.open_renewal_modal(self,on_updated=lambda _info:self.show('About & contact')),fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(side='left')
        button(lic_box,'Request license online',lambda:license_ui.open_license_request(self,mid_val),secondary=True).pack(anchor='w',padx=20,pady=(0,10))

        addon_info=license_guard.current_addon_status(license_guard.FEATURE_PDF_UNLOCK)
        def view_saved_keys():
            if not self.require_staff(): return
            lic_path=license_guard.license_file_path()
            add_path=license_guard.addon_license_file_path(license_guard.FEATURE_PDF_UNLOCK)
            dlg=ctk.CTkToplevel(self); dlg.title('Saved Machine ID & Activated Keys on This PC')
            dlg.geometry('660x430'); dlg.configure(fg_color=BG); dlg.transient(self); dlg.grab_set()
            wrap=card(dlg); wrap.pack(fill='both',expand=True,padx=20,pady=18)
            label(wrap,f'This Computer\'s Machine ID:  {mid_val}',size=15,bold=True,color=LIME).pack(anchor='w',padx=18,pady=(16,4))
            label(wrap,f'Saved locally per-PC inside: {lic_path.parent}\n(Kept private on this computer — never uploaded)',size=11,color=MUTED,justify='left').pack(anchor='w',padx=18,pady=(0,10))

            label(wrap,'1-Year Computer Key (CDLIC1 • license.json)',size=11,bold=True,color=INK).pack(anchor='w',padx=18,pady=(2,3))
            b_tok=lic_status.get('token') or 'No active CDLIC1 key saved on this PC.'
            t1=ctk.CTkTextbox(wrap,height=68,corner_radius=8,border_width=1,border_color=BORDER,fg_color='#0D1320',text_color=INK,font=ctk.CTkFont(family='Consolas',size=11))
            t1.pack(fill='x',padx=18,pady=(0,10)); t1.insert('1.0',b_tok); t1.configure(state='disabled')

            label(wrap,'Paid PDF Password Remover Key (CDADD1 • addon-pdf_unlock.json)',size=11,bold=True,color=INK).pack(anchor='w',padx=18,pady=(2,3))
            a_tok=addon_info.get('token') or 'Not activated on this PC yet.'
            t2=ctk.CTkTextbox(wrap,height=68,corner_radius=8,border_width=1,border_color=BORDER,fg_color='#0D1320',text_color=INK,font=ctk.CTkFont(family='Consolas',size=11))
            t2.pack(fill='x',padx=18,pady=(0,12)); t2.insert('1.0',a_tok); t2.configure(state='disabled')

            brow=ctk.CTkFrame(wrap,fg_color='transparent'); brow.pack(fill='x',padx=18,pady=(0,14))
            if lic_status.get('token'):
                button(brow,'Copy CDLIC1 Key',lambda:copy_val(lic_status['token'],'CDLIC1 License Key'),secondary=True).pack(side='left',padx=(0,BTN_PADX))
            if addon_info.get('token'):
                button(brow,'Copy CDADD1 Key',lambda:copy_val(addon_info['token'],'CDADD1 Add-on Key'),secondary=True).pack(side='left',padx=(0,BTN_PADX))
            def open_lic_dir():
                lic_path.parent.mkdir(parents=True,exist_ok=True)
                try:
                    if sys.platform.startswith('win'): os.startfile(str(lic_path.parent))
                    elif sys.platform=='darwin': subprocess.Popen(['open',str(lic_path.parent)])
                    else: subprocess.Popen(['xdg-open',str(lic_path.parent)])
                except Exception:
                    messagebox.showinfo('License folder',f'Saved at:\n{lic_path.parent}',parent=dlg)
            button(brow,'Open License Folder',open_lic_dir,ghost=True).pack(side='left')
            button(brow,'Close',dlg.destroy,secondary=True,width=90).pack(side='right')

        krow=ctk.CTkFrame(lic_box,fg_color='transparent'); krow.pack(fill='x',padx=20,pady=(0,14))
        label(krow,f'Local license folder (private per-PC, never uploaded): {license_guard.host_license_dir()}',size=11,color=MUTED).pack(side='left',fill='x',expand=True,anchor='w')
        button(krow,'View saved keys',view_saved_keys,ghost=True).pack(side='right')
        addon_bar=ctk.CTkFrame(lic_box,fg_color='#141C2B',corner_radius=12,border_width=1,border_color=BORDER)
        addon_bar.pack(fill='x',padx=20,pady=(0,18))
        label(addon_bar,'PAID ADD-ON  •  PDF PASSWORD REMOVER (LOCKED TO THIS MACHINE ID)',size=10,bold=True,color='#FFDBA2').pack(anchor='w',padx=16,pady=(12,3))
        arow=ctk.CTkFrame(addon_bar,fg_color='transparent'); arow.pack(fill='x',padx=16,pady=(0,12))
        if addon_info.get('valid'):
            a_txt=f"ACTIVE  •  Approved until {addon_info['expires_at']} ({addon_info['days_remaining']} days remaining)"
            a_col=LIME
        else:
            a_txt='LOCKED  •  Requires admin approval & Paid Add-on Key (CDADD1...) for this Machine ID'
            a_col=MUTED
        label(arow,a_txt,size=12,bold=True,color=a_col).pack(side='left',fill='x',expand=True,anchor='w')
        button(arow,'Enter / Renew PDF Unlock Key',lambda:license_ui.open_addon_modal(self,on_updated=lambda _info:self.show('About & contact')),secondary=bool(addon_info.get('valid')),fg_color=SOFT if addon_info.get('valid') else LIME,hover_color='#40506D' if addon_info.get('valid') else '#A9EB65',text_color='#E1E8F6' if addon_info.get('valid') else '#142018').pack(side='right')
        label(contact_box,'Developer & support contacts',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,4))
        label(contact_box,'Have feedback, feature ideas, or need help setting up Café Desk? Reach out on WhatsApp or email.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,14))

        # WhatsApp row
        wa_card=ctk.CTkFrame(contact_box,fg_color='#141C2B',corner_radius=12,border_width=1,border_color=BORDER);wa_card.pack(fill='x',padx=20,pady=(0,10))
        label(wa_card,'WHATSAPP SUPPORT & LICENSING',size=10,bold=True,color=LIME).pack(anchor='w',padx=16,pady=(12,2))
        wrow=ctk.CTkFrame(wa_card,fg_color='transparent');wrow.pack(fill='x',padx=16,pady=(0,12))
        w_entry=entry(wrow);w_entry.insert(0,f'{services.DEVELOPER_WHATSAPP_LOCAL}  (+27 72 227 9505)');w_entry.configure(state='readonly');w_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        button(wrow,'WhatsApp chat',lambda:open_link(services.whatsapp_chat_url(f'Hi, I am using Cafe Desk (Machine ID: {mid_val}) and need assistance.'),'WhatsApp chat'),fg_color='#25D366',hover_color='#1EBE5D',text_color='#0B1F13').pack(side='left',padx=(0,BTN_PADX))
        button(wrow,'Copy number',lambda:copy_val('0722279505','WhatsApp number'),ghost=True).pack(side='left')

        # Email row
        email_card=ctk.CTkFrame(contact_box,fg_color='#141C2B',corner_radius=12,border_width=1,border_color=BORDER);email_card.pack(fill='x',padx=20,pady=(0,18))
        label(email_card,'EMAIL',size=10,bold=True,color=LIME).pack(anchor='w',padx=16,pady=(12,2))
        erow=ctk.CTkFrame(email_card,fg_color='transparent');erow.pack(fill='x',padx=16,pady=(0,12))
        e_entry=entry(erow);e_entry.insert(0,services.DEVELOPER_EMAIL);e_entry.configure(state='readonly');e_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        button(erow,'Send email',lambda:open_link('mailto:'+services.DEVELOPER_EMAIL,'email app'),fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(side='left',padx=(0,BTN_PADX))
        button(erow,'Copy email',lambda:copy_val(services.DEVELOPER_EMAIL,'Email address'),ghost=True).pack(side='left')

        priv_box=card(self.body);priv_box.pack(fill='x',pady=(0,12))
        label(priv_box,'Local-first & privacy summary',size=15,bold=True).pack(anchor='w',padx=20,pady=(16,4))
        label(priv_box,'All PDFs, scans, OCR text, picture sheets, CVs, forms and cards are processed locally on this computer. Nothing is uploaded unless a staff member unlocks AI settings and confirms sending a draft to your chosen AI provider.',size=12,color=MUTED,wraplength=760,justify='left').pack(anchor='w',padx=20,pady=(0,16))
    def delete_selected_file(self):
        if self.busy:return messagebox.showinfo('Please wait','Wait until the current task finishes.',parent=self)
        if not self.require_staff():return
        path=filedialog.askopenfilename(parent=self,title='Choose ONE customer file to permanently delete',filetypes=[('Customer files','*.cafeproject *.pdf *.txt *.png *.jpg *.jpeg *.tif *.tiff')])
        if not path:return
        p=Path(path)
        if p.is_symlink() or not p.is_file():return messagebox.showerror('Cannot delete','Choose a regular file, not a link or folder.',parent=self)
        if p.suffix.lower() not in ('.cafeproject','.pdf','.txt','.png','.jpg','.jpeg','.tif','.tiff'):return messagebox.showerror('Cannot delete','Choose a supported customer document or image file.',parent=self)
        if p.resolve().is_relative_to(settings_store.settings_path().parent.resolve()):return messagebox.showerror('Cannot delete','App settings, sales records and recovery files are not removed here. Use the recovery controls instead.',parent=self)
        if not messagebox.askyesno('Permanent deletion',f'Permanently delete this file? It will not go to the Recycle Bin and cannot be undone:\n\n{path}\n\nDeleting an original photo can break a project. This does not securely erase other copies or backups.',parent=self):return
        confirm=simpledialog.askstring('Confirm deletion','Type DELETE to permanently remove the selected file:',parent=self)
        if confirm!='DELETE':return
        try:services.secure_delete(p);messagebox.showinfo('File deleted','The selected file was securely overwritten and deleted. Other copies and backups were not removed.',parent=self)
        except OSError as exc:messagebox.showerror('Could not delete file',str(exc),parent=self)
    def price_list_screen(self):
        self.heading(self.body,'Price list','A clear, read-only guide to this business’s services and prices.')
        box=card(self.body);box.pack(fill='x',pady=(0,14))
        label(box,self.business_name.get(),size=17,bold=True).pack(anchor='w',padx=20,pady=(18,3))
        label(box,'Look up a service below. Rates can include units such as per page. Staff update them in Price settings.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,10))
        search=ctk.StringVar();ctk.CTkEntry(box,textvariable=search,height=38,corner_radius=9,border_color=BORDER,fg_color='#121A29',text_color=INK,placeholder_text='Search services…').pack(fill='x',padx=20,pady=(0,13))
        rows_frame=ctk.CTkFrame(box,fg_color='transparent');rows_frame.pack(fill='x',padx=20,pady=(0,12))
        try:
            currency,all_rows=price_list.read_prices(settings_store.load_settings())
        except ValueError as exc:
            all_rows=[];currency='';messagebox.showerror('Price list',str(exc),parent=self)
        def render(*_):
            for widget in rows_frame.winfo_children(): safe_destroy(widget)
            q=search.get().strip().casefold();rows=[r for r in all_rows if q in r['name'].casefold()]
            if not all_rows:
                label(rows_frame,'No prices have been added yet.',size=14,bold=True).pack(anchor='w',pady=(8,3));label(rows_frame,'A staff member can add this business’s rates in Price settings.',size=12,color=MUTED).pack(anchor='w',pady=(0,8))
            elif not rows:label(rows_frame,'No services match your search.',size=12,color=MUTED).pack(anchor='w',pady=10)
            else:
                for item in rows:
                    line=ctk.CTkFrame(rows_frame,fg_color='#242F42',corner_radius=9);line.pack(fill='x',pady=(0,6))
                    label(line,item['name'],size=13,bold=True,anchor='w',wraplength=490,justify='left').pack(side='left',fill='x',expand=True,padx=12,pady=10)
                    label(line,f"{currency} {item['price']}",size=13,bold=True,color='#B9FF70').pack(side='right',padx=12,pady=10)
        search.trace_add('write',render);render()
        actions=button_row(box,pady=(0,8))
        button(actions,'Create a receipt',lambda:self.show('Receipts')).pack(side='left',padx=(0,BTN_PADX))
        def export():
            try:text=price_list.as_text(self.business_name.get(),currency,all_rows)
            except ValueError as exc:return messagebox.showinfo('Price list',str(exc),parent=self)
            out=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF','*.pdf')],initialfile='price-list.pdf')
            if out:self.job('Saving price list…',lambda:services.export_document_pdf(text,out,'Price list',0),lambda _:messagebox.showinfo('Price list saved',f'All services saved to:\n{out}',parent=self))
        button(actions,'Save full list as PDF',export,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(actions,'Staff: edit prices',lambda:self.show('Price settings'),secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(actions,'Refresh',lambda:self.show('Price list'),ghost=True).pack(side='left')
        label(box,'The PDF includes the full list, even when a search filter is active.',size=11,color=MUTED).pack(anchor='w',padx=20,pady=(0,16))
    def price_screen(self):
        self.heading(self.body,'Price settings','Set your own services and prices. The initial list is empty.')
        try:
            data=settings_store.load_settings(strict=True)
        except settings_store.CorruptedSettingsError as exc:
            messagebox.showerror('Settings damaged (fail-closed)',str(exc),parent=self); self.show('Home'); return
        box=card(self.body); box.pack(fill='x')
        label(box,'Your price list',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        label(box,'Enter one service per line: service name | price. Example format: Printing | 2.50.\nThe example is not a preset price; enter your own rates and include units in the service name.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        label(box,'Currency symbol or code',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20); currency=entry(box,'R or USD'); currency.insert(0,str(data.get('currency','R'))); currency.pack(fill='x',padx=20,pady=(3,10))
        rates=ctk.CTkTextbox(box,height=210,fg_color='#121A29',border_color=BORDER,border_width=1,text_color=INK); rates.pack(fill='x',padx=20,pady=(0,12)); rates.insert('1.0','\n'.join(f"{x['name']} | {x['price']}" for x in data['prices']))
        def save():
            try:
                if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
                if not self.can_clear_receipt():return
                if self.receipt_items and not self.receipt_recorded and not messagebox.askyesno('Discard unrecorded receipt?','Saving new prices clears the current unrecorded receipt. Continue?',parent=self): return
                settings_store.save_prices(currency.get(),rates.get('1.0','end-1c')); self.reset_receipt()
                messagebox.showinfo('Price list saved','Your rates were saved. The current receipt view has been cleared; recorded sales remain in history.',parent=self)
                self.show('Price settings')
            except (ValueError,OSError) as exc: messagebox.showerror('Could not save rates',str(exc),parent=self)
        action_row(box,primary=(('Save price list',save),),pady=(0,20))
        links_box=card(self.body);links_box.pack(fill='x',pady=(12,0))
        label(links_box,'Automatic receipt rates',size=16,bold=True).pack(anchor='w',padx=20,pady=(16,5))
        label(links_box,'Each successful customer export adds one job to Receipts and sales totals.\nChoose per-job rates, not per-page rates. Drafts, previews, temporary merge files and recovery copies never count.\nUnlinked tools ask staff to choose a rate for every save — the choice applies to that save only and is not remembered. Link a service here to skip the prompt. Save your price list before linking rates.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        link_vars={};names=[p['name'] for p in data['prices']];unset='— Not linked (ask each save) —'
        saved_links=data.get('receipt_service_links',{})
        if not isinstance(saved_links,dict):saved_links={}
        for key,title in saved_services.SERVICES.items():
            row=ctk.CTkFrame(links_box,fg_color='transparent');row.pack(fill='x',padx=20,pady=4)
            label(row,title,size=12).pack(side='left')
            value=saved_links.get(key,unset)
            var=ctk.StringVar(value=value if value in names else unset);link_vars[key]=var
            ctk.CTkOptionMenu(row,values=[unset]+names,variable=var,width=260).pack(side='right')
        def save_links():
            try:
                settings_store.save_receipt_service_links({k:v.get() for k,v in link_vars.items() if v.get()!=unset})
                messagebox.showinfo('Automatic rates saved','Future saved jobs will use these price-list rates. Existing sales stay unchanged.',parent=self)
            except (ValueError,OSError) as exc:messagebox.showerror('Could not save automatic rates',str(exc),parent=self)
        action_row(links_box,primary=(('Save automatic rates',save_links),),pady=(12,20))
    def _notify_pending_sales(self):
        try:
            count=sales_outbox.pending_count()
            if count:
                self.status.set(f'{count} saved sale(s) await recording • open Sales reports → Retry pending saved sales')
                messagebox.showwarning('Saved sales need attention',f'{count} saved-sale retry file(s) need checking. Sales totals may be incomplete. Open Sales reports → Retry pending saved sales. These may be from an earlier session; any unreadable files will be reported for staff attention.',parent=self)
        except (ValueError,OSError) as exc:
            self.status.set('Could not inspect pending saved sales: '+str(exc))
    def can_clear_receipt(self):
        if saved_services.unprotected_sales(getattr(self,'receipt_items',[])):
            messagebox.showerror('Record saved work first','Some saved work has neither a confirmed sales record nor a durable retry copy. Use Record sale in Receipts before clearing it. Check available disk space and permissions.',parent=self)
            return False
        return True
    def reset_receipt(self):
        if not self.can_clear_receipt():return False
        self.receipt_items=[];self.receipt_currency=None;self.receipt_token=uuid.uuid4().hex;self.receipt_timestamp=None;self.receipt_business=None;self.receipt_recorded=False
        return True
    def receipt_screen(self):
        self.heading(self.body,'Receipts','Saved customer work appears here automatically. Unsaved drafts never count toward sales.')
        data=settings_store.load_settings();prices=data['prices'];currency=data.get('currency','R');box=card(self.body);box.pack(fill='x')
        label(box,'Add a service',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        if not prices:
            label(box,'No prices have been set. A staff member can add services under Price settings.',size=12,color=MUTED).pack(anchor='w',padx=20,pady=(0,16))
            button(box,'Open price settings',lambda:self.show('Price settings'),secondary=True,width=150).pack(anchor='w',padx=20,pady=(0,20))
        lookup={x['name']:x['price'] for x in prices};row=ctk.CTkFrame(box,fg_color='transparent');row.pack(fill='x',padx=20,pady=(4,12))
        choice=ctk.StringVar(value=prices[0]['name'] if prices else 'No services');ctk.CTkOptionMenu(row,values=list(lookup) or ['No services'],variable=choice,fg_color=GREEN,button_color=GREEN_HOVER,width=220).pack(side='left',padx=(0,8))
        qty=entry(row,'Qty');qty.insert(0,'1');qty.configure(width=75);qty.pack(side='left',padx=(0,8))
        receipt=ctk.CTkTextbox(box,height=225,fg_color='#121A29',border_color=BORDER,border_width=1,text_color=INK);receipt.pack(fill='x',padx=20,pady=(0,10))
        status=label(box,'',size=11,bold=True,color='#B9FF70');status.pack(anchor='w',padx=20,pady=(0,8))
        def draft_text():
            return saved_services.receipt_text(self.receipt_business,self.receipt_currency,self.receipt_items,timestamp=self.receipt_timestamp,reference=self.receipt_token)
        def refresh():
            try:
                saved_services.reconcile_receipt(self.receipt_items)
                active=[x for x in self.receipt_items if not x.get('_excluded')]
                self.receipt_recorded=bool(active) and all(x.get('_recorded') for x in active)
                note='Recorded in sales history' if self.receipt_recorded else 'Unrecorded lines remain • save receipt or record sale to retry'
            except Exception as exc:
                note='Sales status could not be verified: '+str(exc)
            if not receipt.winfo_exists():return
            receipt.configure(state='normal');receipt.delete('1.0','end')
            if self.receipt_items:receipt.insert('1.0',draft_text())
            receipt.configure(state='disabled');status.configure(text=note)
            try:render_lines()
            except Exception:pass
        def add():
            if choice.get() not in lookup:return
            if self.busy:return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
            if self.receipt_currency and (self.receipt_currency!=currency or self.receipt_business!=self.business_name.get()):
                return messagebox.showinfo('New receipt needed','Start a new receipt before changing business or currency.',parent=self)
            try:
                n=int(qty.get());assert 1<=n<=999
            except (ValueError,AssertionError):return messagebox.showerror('Quantity','Enter a quantity from 1 to 999.',parent=self)
            if not self.receipt_items:
                self.receipt_timestamp=datetime.now().astimezone().isoformat(timespec='seconds');self.receipt_business=self.business_name.get();self.receipt_currency=currency
            if self.receipt_recorded or any(x.get('_reference')==self.receipt_token for x in self.receipt_items):self.receipt_token=uuid.uuid4().hex
            self.receipt_recorded=False
            self.receipt_items.append({'name':choice.get(),'price':lookup[choice.get()],'qty':n});refresh()
        button(row,'Add service',add).pack(side='left')
        label(box,'Receipt lines',size=14,bold=True).pack(anchor='w',padx=20,pady=(14,4))
        label(box,'Toggle Bill OFF for a line you do not want to charge this customer. A recorded sale is removed from history; unrecorded lines are simply not billed.',size=11,color=MUTED).pack(anchor='w',padx=20,pady=(0,6))
        lines_box=ctk.CTkScrollableFrame(box,fg_color='#0E1524',border_color=BORDER,border_width=1,corner_radius=10);lines_box.pack(fill='x',padx=20,pady=(0,10))
        line_widgets=[]
        def render_lines():
            for w in line_widgets:
                try:w.destroy()
                except Exception:pass
            line_widgets.clear()
            if not self.receipt_items:
                label(lines_box,'No lines yet. Saved work and manual services appear here.',size=12,color=MUTED).pack(anchor='w',padx=14,pady=14)
                return
            for i,item in enumerate(self.receipt_items):
                lrow=ctk.CTkFrame(lines_box,fg_color='transparent');lrow.pack(fill='x',padx=10,pady=4)
                bill=ctk.BooleanVar(value=not item.get('_excluded',False))
                state_txt='Bill' if bill.get() else 'Excluded'
                cb=ctk.CTkCheckBox(lrow,text=state_txt,variable=bill,width=90,
                                  fg_color=GREEN if bill.get() else MUTED,
                                  checkmark_color=INK if bill.get() else MUTED,
                                  text_color=INK if bill.get() else MUTED,
                                  command=lambda idx=i,var=bill:toggle_line(idx,var.get()))
                cb.pack(side='left',padx=(8,10),pady=8)
                state_note=''
                if item.get('_voided'):state_note=' · voided from history'
                elif item.get('_excluded'):state_note=' · not billed'
                label(lrow,f"{item['name']}  x {item['qty']}  @ {self.receipt_currency or ''}{item['price']}{state_note}",size=12).pack(side='left',pady=8,fill='x',expand=True)
                line_widgets.append((lrow,bill))
        def toggle_line(index,included):
            if self.busy:
                bill_var=line_widgets[index][1] if index<len(line_widgets) else None
                if bill_var:bill_var.set(not included)
                return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
            item=self.receipt_items[index]
            if included:
                if not item.get('_excluded'):return
                if not self.require_staff():
                    line_widgets[index][1].set(False);return
                saved_services.include_line(item)
            else:
                if item.get('_excluded'):return
                if not self.require_staff():
                    line_widgets[index][1].set(True);return
                if not messagebox.askyesno('Exclude this line?','This line will not be billed to this customer.'+(' A recorded sale will be removed from sales history.' if item.get('_recorded') else '')+'\n\nRe-including it later will record it again. Continue?',parent=self):
                    line_widgets[index][1].set(True);return
                saved_services.exclude_line(item)
            try:saved_services.reconcile_receipt(self.receipt_items)
            except Exception:pass
            self.receipt_recorded=bool(self.receipt_items) and all(x.get('_recorded') for x in self.receipt_items if not x.get('_excluded'))
            render_lines();refresh()
        render_lines()
        buttons=button_row(box,pady=(0,10))
        def sync_recorded(items):
            for current,snapshot in zip(self.receipt_items,items):
                current.update(snapshot)
            active=[x for x in self.receipt_items if not x.get('_excluded')]
            self.receipt_recorded=bool(active) and all(x.get('_recorded') for x in active)
            refresh()
        def save_receipt():
            if self.busy:return
            if not self.receipt_items:return messagebox.showinfo('Receipt','Add a service first.',parent=self)
            try:saved_services.reconcile_receipt(self.receipt_items)
            except Exception as exc:return messagebox.showerror('Could not verify sales status',str(exc),parent=self)
            if not saved_services.billable_lines(self.receipt_items):return messagebox.showinfo('Receipt','All services on this receipt are voided or excluded. There is nothing to bill.',parent=self)
            if any(not x.get('_recorded') and not x.get('_saved_work') and not x.get('_excluded') for x in self.receipt_items) and not self.require_staff():return
            out=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF','*.pdf')],initialfile='receipt.pdf')
            if not out:return
            text=draft_text();items=[dict(x) for x in self.receipt_items]
            business=self.receipt_business;curr=self.receipt_currency;token=self.receipt_token;station=data.get('station_name','')
            def work():
                services.export_document_pdf(text,out,'Receipt',0)
                when=datetime.now().astimezone().isoformat(timespec='seconds')
                for item in items:
                    if not item.get('_recorded') and not item.get('_excluded'):
                        item['_saved_work']=True;item.setdefault('_created_at',when);item.setdefault('_station',station)
                try:saved_services.record_pending(items,business,curr,token)
                except Exception as exc:
                    raise ValueError('Receipt PDF saved, but sales recording failed. Retry saving the receipt or use Record sale. '+str(exc)) from exc
            def done(_):
                sync_recorded(items)
                messagebox.showinfo('Receipt saved',f'Saved to:\n{out}\n\nAll services are in sales history. Previously recorded lines were not counted twice.',parent=self)
            self.job('Saving receipt and sales…',work,done,error_cb=lambda _:sync_recorded(items))
        def record():
            if self.busy:return
            if not self.receipt_items:return messagebox.showinfo('Receipt','Add a service first.',parent=self)
            if not saved_services.billable_lines(self.receipt_items):return messagebox.showinfo('Nothing to record','All services are voided or excluded. There is nothing to add to history.',parent=self)
            if self.receipt_recorded:return messagebox.showinfo('Already recorded','All these services are already in sales history.',parent=self)
            if not self.require_staff():return
            items=[dict(x) for x in self.receipt_items];business=self.receipt_business;curr=self.receipt_currency;token=self.receipt_token
            def complete(_):
                sync_recorded(items)
                messagebox.showinfo('Sale recorded','Only unrecorded services were added. This does not confirm payment.',parent=self)
            self.job('Recording sale…',lambda:saved_services.record_pending(items,business,curr,token),complete,error_cb=lambda _:sync_recorded(items))
        def remove_line():
            if self.busy:return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
            removable=[i for i,item in enumerate(self.receipt_items) if not item.get('_recorded') and not item.get('_saved_work')]
            if not removable:
                return messagebox.showinfo('Saved services','Only unsaved manual lines can be undone. Staff can void mistaken saved services in Sales reports.',parent=self)
            self.receipt_items.pop(removable[-1])
            active=[x for x in self.receipt_items if not x.get('_excluded')]
            self.receipt_recorded=bool(active) and all(x.get('_recorded') for x in active)
            refresh()
        def new_receipt():
            if self.busy:return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
            if self.receipt_items and not self.receipt_recorded and not messagebox.askyesno('Start a new receipt?','Clear this receipt view? Unsaved manual lines will be discarded. Saved work and queued sales remain in sales history or the retry queue.',parent=self):return
            if self.reset_receipt():refresh()
        button(buttons,'Record sale',record).pack(side='left',padx=(0,BTN_PADX))
        button(buttons,'Save receipt PDF',save_receipt,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(buttons,'Undo last item',remove_line,ghost=True).pack(side='left',padx=(0,BTN_PADX))
        button(buttons,'New receipt',new_receipt,ghost=True).pack(side='left')
        label(box,'Each line has a Bill toggle: switch it OFF to skip charging that service to this customer. A recorded sale is removed from history when excluded; re-including it records it again.\nSaved work is already recorded. Saving this receipt records only new manual lines.\nSaved work cannot be undone here; staff can void mistakes in Sales reports. Payment and tax are not tracked.',size=11,color=MUTED).pack(anchor='w',padx=20,pady=(0,18));refresh()
    # ------------------------------------------------------------------ PC time
    # Timed-access billing (P0 audit fix #1): hourly PC sessions that warn at
    # expiry, block the counter with a staff-PIN overlay, and record the charge
    # as a normal sale so usage is provable in Sales reports.
    def _pc_reload(self):
        """Reload the sealed session book; False only while it is PIN-locked.

        A damaged/foreign history file returns a usable fresh book (with a
        warning) so the feature self-heals on the next save; a PIN-locked book
        returns False and must never be saved over.
        """
        book,warn,locked=session_billing.load_book()
        self._pc_book,self._pc_book_warn,self._pc_book_locked=book,warn,locked
        return not locked

    def _pc_on_unlock(self):
        """local_crypto callback: the staff PIN was entered, so the book is readable."""
        try:
            self._pc_reload()
            if self.current=='PC time': self.pc_time_screen()
        except Exception: self._log_exception('pc_on_unlock')

    def _pc_tick(self):
        """Every 5 s: refresh the live countdown and raise the expiry overlay."""
        try:
            if self._pc_book is not None and not getattr(self,'_pc_book_locked',True):
                expired=session_billing.expired_sessions(self._pc_book)
                if expired and (self._pc_overlay is None or not self._pc_overlay.winfo_exists()):
                    self._pc_show_expiry_overlay(expired)
                elif self._pc_overlay is not None and self._pc_overlay.winfo_exists():
                    self._pc_refresh_overlay(expired)
                if self.current=='PC time': self._pc_refresh_active()
        except Exception: self._log_exception('pc_tick')
        finally:
            try: self.after(5000,self._pc_tick)
            except tk.TclError: pass

    def _pc_refresh_active(self):
        frame=getattr(self,'_pc_active_frame',None)
        if frame is None or not frame.winfo_exists(): return
        for child in list(frame.winfo_children()): child.destroy()
        self._pc_render_active(frame)

    def _pc_cur(self):
        """Currency symbol for PC time amounts (fresh each render — settings are cheap to open)."""
        try: return str(settings_store.load_settings().get('currency') or 'R')
        except Exception: return 'R'

    def _pc_render_active(self,frame):
        rows=session_billing.active_view(self._pc_book)
        if not rows:
            label(frame,'No PCs are running. Start a session above when a customer sits down.',size=12,color=MUTED).pack(anchor='w',padx=20,pady=(4,16))
            return
        cur=self._pc_cur()
        for row in rows:
            line=ctk.CTkFrame(frame,fg_color='#121A29',corner_radius=10,border_width=1,border_color=BORDER)
            line.pack(fill='x',padx=20,pady=(0,8))
            left=ctk.CTkFrame(line,fg_color='transparent'); left.pack(side='left',fill='x',expand=True,padx=14,pady=8)
            if row['expired']:
                state=f"TIME UP — {cur}{row['amount_so_far']} so far • charge and end the session"
                color=RED
            elif row['remaining_minutes'] is None:
                state=f"Running open-ended • {cur}{row['amount_so_far']} so far"
                color=LIME
            else:
                state=f"{row['remaining_minutes']} min left • {cur}{row['amount_so_far']} so far"
                color=LIME if row['remaining_minutes']>5 else RED
            title=f"{row['pc']}  •  started {row['started_at'][11:16]}"
            if row['note']: title+=f"  •  {row['note']}"
            label(left,title,size=13,bold=True).pack(anchor='w')
            label(left,state,size=12,color=color).pack(anchor='w',pady=(2,0))
            right=ctk.CTkFrame(line,fg_color='transparent'); right.pack(side='right',padx=10,pady=8)
            if row['planned_minutes'] is not None:
                button(right,'+15 min',lambda sid=row['id']:self._pc_extend(sid),ghost=True,width=86).pack(side='left',padx=(0,6))
            button(right,'End & charge',lambda sid=row['id']:self._pc_end(sid),width=118).pack(side='left')

    def _pc_start(self,pc_entry,note_entry,minutes_entry,open_var,prepaid_entry):
        if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
        cfg=session_billing.billing_config()
        if not cfg.get('enabled',True):
            return messagebox.showerror('PC time is switched off','Turn on “Charge hourly PC time” in Billing settings below first.',parent=self)
        try:
            session_billing.guard_station(pc_entry.get(),cfg)
        except session_billing.BillingError as exc:
            return messagebox.showerror('Cannot start here',str(exc),parent=self)
        if not self._pc_reload():
            return messagebox.showerror('Session timer unavailable',self._pc_book_warn or 'Enter the staff PIN first.',parent=self)
        try:
            planned=None
            if not open_var.get():
                text=minutes_entry.get().strip()
                if not text:
                    raise session_billing.BillingError('Enter minutes, tick "Open-ended", or enter a prepaid amount.')
                planned=int(text)
            prepaid=prepaid_entry.get().strip()
            if prepaid:
                planned=session_billing.minutes_from_prepaid(prepaid,cfg['rate_per_hour'])
            session_billing.start_session(self._pc_book,pc_entry.get(),note=note_entry.get(),
                planned_minutes=planned,rate=cfg['rate_per_hour'],rounding=cfg['rounding'],
                grace_minutes=cfg['grace_minutes'])
            session_billing.save_book(self._pc_book)
            self.status.set(f"Timer started on {pc_entry.get().strip()} • it will warn when time is up")
            self.pc_time_screen()
        except (session_billing.BillingError,ValueError) as exc:
            messagebox.showerror('Could not start session',str(exc),parent=self)

    def _pc_extend(self,session_id):
        if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
        if not self._pc_reload():
            return messagebox.showerror('Session timer unavailable',self._pc_book_warn or 'Enter the staff PIN first.',parent=self)
        try:
            session_billing.extend_session(self._pc_book,session_id,15)
            session_billing.save_book(self._pc_book)
            self.status.set('Session extended by 15 minutes')
            if self.current=='PC time': self._pc_refresh_active()
        except session_billing.BillingError as exc:
            messagebox.showerror('Could not extend',str(exc),parent=self)

    def _pc_end(self,session_id):
        if self.busy: return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
        if not self._pc_reload():
            return messagebox.showerror('Session timer unavailable',self._pc_book_warn or 'Enter the staff PIN first.',parent=self)
        try:
            session=session_billing.get_session(self._pc_book,session_id)
        except session_billing.BillingError as exc:
            messagebox.showerror('Session gone',str(exc),parent=self); return
        data=settings_store.load_settings()
        business=self.business_name.get(); currency=str(data.get('currency','R'))
        def work():
            return session_billing.settle_and_submit(self._pc_book,session_id,
                business=business,currency=currency,station=str(data.get('station_name','')))
        def done(result):
            session,bill=result
            session_billing.save_book(self._pc_book)
            self.status.set(f"PC time charged: {currency}{bill['amount']} for {session['pc']} • recorded as sale {session['id']}")
            if self.current=='PC time': self.pc_time_screen()
            self._pc_close_overlay()
        def failed(error):
            try: session_billing.save_book(self._pc_book)
            except Exception: pass
            messagebox.showerror('Charge not recorded',
                f'The timer for {session["pc"]} is still running and the charge was NOT recorded.\n\n{error}\n\nFix the problem and press End & charge again.',parent=self)
            if self.current=='PC time': self._pc_refresh_active()
        self.job(f"Charging PC time for {session['pc']}…",work,done,error_cb=failed)

    def _pc_close_overlay(self):
        overlay=getattr(self,'_pc_overlay',None)
        if overlay is not None and overlay.winfo_exists(): overlay.destroy()
        self._pc_overlay=None

    def _pc_refresh_overlay(self,rows):
        overlay=getattr(self,'_pc_overlay',None)
        if overlay is None or not overlay.winfo_exists(): return
        body=getattr(self,'_pc_overlay_body',None)
        if body is None or not body.winfo_exists(): return
        for child in list(body.winfo_children()): child.destroy()
        if not rows:
            self._pc_close_overlay(); return
        cur=self._pc_cur()
        for row in rows:
            line=ctk.CTkFrame(body,fg_color='#121A29',corner_radius=10,border_width=1,border_color=RED)
            line.pack(fill='x',padx=18,pady=(0,8))
            label(line,f"{row['pc']} — time expired • {cur}{row['amount_so_far']} so far",size=13,bold=True,color=RED).pack(anchor='w',padx=14,pady=(8,8))
            button(line,'End & charge',lambda sid=row['id']:self._pc_end(sid),width=130).pack(anchor='w',padx=14,pady=(0,10))

    def _pc_show_expiry_overlay(self,rows):
        self._pc_close_overlay()
        overlay=ctk.CTkToplevel(self)
        overlay.title('Time expired — Café Desk')
        overlay.geometry('480x420')
        overlay.attributes('-topmost',True)
        try: overlay.grab_set()
        except tk.TclError: pass
        self._pc_overlay=overlay
        label(overlay,'⏰ Time expired',size=22,bold=True,color=RED).pack(anchor='w',padx=18,pady=(16,4))
        label(overlay,'The customer on these PCs has used their paid time. End & charge each session, then dismiss with the staff PIN.',size=12,color=MUTED,wraplength=440,justify='left').pack(anchor='w',padx=18,pady=(0,10))
        body=ctk.CTkFrame(overlay,fg_color='transparent'); body.pack(fill='x',padx=0,pady=(0,6))
        self._pc_overlay_body=body
        self._pc_refresh_overlay(rows)
        pin_row=ctk.CTkFrame(overlay,fg_color='transparent'); pin_row.pack(fill='x',padx=18,pady=(6,14))
        pin_entry=entry(pin_row,'Staff PIN to dismiss',show='*'); pin_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        def dismiss():
            if not settings_store.pin_is_set():
                messagebox.showinfo('Set a staff PIN first','No staff PIN is set yet. Create one from Business settings, Price settings or AI settings, then come back to dismiss this alert.',parent=self); return
            if settings_store.verify_pin(pin_entry.get().strip()):
                try: local_crypto.note_unlocked(pin_entry.get().strip())
                except Exception: pass
                self._pc_close_overlay()
            else:
                messagebox.showerror('Wrong PIN','That PIN does not match. The alert stays until staff dismiss it.',parent=self)
        button(pin_row,'Dismiss',dismiss,width=110).pack(side='left')
        overlay.protocol('WM_DELETE_WINDOW',lambda:None)  # No X-button escape: staff PIN only.

    def _os_account_check(self):
        """One-shot startup warning when Café Desk runs as a Windows Administrator (P0 #3)."""
        try:
            if os_account.admin_account_detected():
                messagebox.showwarning('Running as Administrator',os_account.warning_message(),parent=self)
        except Exception: self._log_exception('os_account_check')

    def pc_time_screen(self):
        self.heading(self.body,'PC time','Charge hourly PC use. Start a timer when a customer sits down — Café Desk warns at expiry and records the charge as a sale.')
        cfg=session_billing.billing_config()
        if not cfg.get('enabled',True):
            box=card(self.body); box.pack(fill='x')
            label(box,'PC time is switched off',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
            label(box,'Turn it on below to charge hourly PC use. While it is off, new timers cannot be started — sessions already running stay visible so you can still end and charge them.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        if self._pc_book_warn and self._pc_book_locked:
            box=card(self.body); box.pack(fill='x',pady=(0,12))
            label(box,'Session timer is locked',size=16,bold=True,color=RED).pack(anchor='w',padx=20,pady=(18,5))
            label(box,self._pc_book_warn,size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,16))
        elif self._pc_book_warn:
            box=card(self.body); box.pack(fill='x',pady=(0,12))
            label(box,'Session timer history was reset',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
            label(box,self._pc_book_warn+'\nNew timers save normally from now on.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,12))
        stations_box=card(self.body); stations_box.pack(fill='x',pady=(0,12))
        label(stations_box,'Stations & main computer',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        label(stations_box,'List every desk in the shop. Owner PCs are never timed and do not appear in the start list. Tick the box below only on the owner’s main computer — the one that runs all day without timing.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,10))
        main_var=ctk.BooleanVar(value=bool(cfg.get('owner_main_pc')))
        ctk.CTkCheckBox(stations_box,text='This is the owner’s main computer — turn timing off on this PC',variable=main_var).pack(anchor='w',padx=20,pady=(0,10))
        stations=[dict(s) for s in (cfg.get('stations') or [])]
        rows_frame=ctk.CTkFrame(stations_box,fg_color='transparent'); rows_frame.pack(fill='x',padx=20,pady=(0,4))
        def render_stations():
            for child in list(rows_frame.winfo_children()): child.destroy()
            if not stations:
                label(rows_frame,'No stations saved yet — the start list stays free-text until you add some.',size=12,color=MUTED).pack(anchor='w',pady=(0,4))
            for i,s in enumerate(stations):
                row=ctk.CTkFrame(rows_frame,fg_color='transparent'); row.pack(fill='x',pady=2)
                label(row,s['name'],size=12).pack(side='left')
                def remove_at(idx): stations.pop(idx); render_stations()
                button(row,'Remove',lambda idx=i: remove_at(idx),ghost=True,width=70).pack(side='right',padx=(8,0))
                var=ctk.BooleanVar(value=bool(s.get('owner')))
                ctk.CTkCheckBox(row,text='Owner — never timed',variable=var,
                                command=lambda idx=i,v=var: stations.__setitem__(idx,{**stations[idx],'owner':bool(v.get())})).pack(side='right',padx=(0,4))
        add_row=ctk.CTkFrame(stations_box,fg_color='transparent'); add_row.pack(fill='x',padx=20,pady=(6,4))
        new_station=entry(add_row,'Station name (e.g. Desk 1)'); new_station.pack(side='left',fill='x',expand=True,padx=(0,8))
        def add_station():
            name=' '.join(new_station.get().split())[:24]
            if not name: return
            if any(str(s['name']).casefold()==name.casefold() for s in stations):
                return messagebox.showinfo('Already listed',f'{name} is already a station.',parent=self)
            if len(stations)>=20:
                return messagebox.showinfo('Station limit','Up to 20 stations can be listed.',parent=self)
            stations.append({'name':name,'owner':False}); render_stations()
        button(add_row,'Add station',add_station).pack(side='left')
        def save_stations():
            try:
                settings_store.save_pc_stations(stations,main_var.get())
                messagebox.showinfo('Stations saved','Owner PCs are hidden from the start list. The main-computer flag applies to this PC only.',parent=self)
                self.pc_time_screen()
            except (ValueError,OSError) as exc: messagebox.showerror('Could not save stations',str(exc),parent=self)
        action_row(stations_box,primary=(('Save stations',save_stations),),pady=(6,16))
        render_stations()
        if cfg.get('owner_main_pc'):
            box=card(self.body); box.pack(fill='x',pady=(0,12))
            label(box,'Owner’s main computer — timing is off',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
            label(box,'This PC is flagged as the owner’s main computer, so no timers can start here. Start timers for customer stations on their own computers, or untick the box above to turn timing back on.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,16))
        elif cfg.get('enabled',True) and not self._pc_book_locked and cfg.get('stations') and not session_billing.startable_stations(cfg):
            box=card(self.body); box.pack(fill='x',pady=(0,12))
            label(box,'No timed stations',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
            label(box,'Every saved station is flagged “Owner — never timed”, so there is nothing to time. Untick Owner on a desk in Stations & main computer above.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,16))
        elif cfg.get('enabled',True) and not self._pc_book_locked:
            start_box=card(self.body); start_box.pack(fill='x',pady=(0,12))
            label(start_box,'Start a session',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
            label(start_box,f"Rate: {cfg['rate_per_hour']} per hour • rounding: {cfg['rounding']} • grace: {cfg['grace_minutes']} min. Change these below.",size=12,color=MUTED,justify='left').pack(anchor='w',padx=20,pady=(0,10))
            form=ctk.CTkFrame(start_box,fg_color='transparent'); form.pack(fill='x',padx=20,pady=(0,6))
            if cfg.get('stations'):
                pc_entry=ctk.CTkOptionMenu(form,values=session_billing.startable_stations(cfg),width=180)
                pc_entry.pack(side='left',padx=(0,8))
            else:
                pc_entry=entry(form,'PC name (e.g. PC 1)'); pc_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
            note_entry=entry(form,'Customer note (optional)'); note_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
            minutes_entry=entry(form,'Minutes'); minutes_entry.configure(width=90); minutes_entry.pack(side='left',padx=(0,8))
            prepaid_entry=entry(form,'or prepaid R'); prepaid_entry.configure(width=110); prepaid_entry.pack(side='left',padx=(0,8))
            open_var=ctk.BooleanVar(value=False)
            ctk.CTkCheckBox(form,text='Open-ended',variable=open_var).pack(side='left')
            action_row(start_box,primary=(('Start timer',lambda:self._pc_start(pc_entry,note_entry,minutes_entry,open_var,prepaid_entry)),),pady=(6,16))
        active_box=card(self.body); active_box.pack(fill='x',pady=(0,12))
        label(active_box,'Running now',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        frame=ctk.CTkFrame(active_box,fg_color='transparent'); frame.pack(fill='x',pady=(0,8))
        self._pc_active_frame=frame
        if not self._pc_book_locked: self._pc_render_active(frame)
        history_box=card(self.body); history_box.pack(fill='x',pady=(0,12))
        label(history_box,'Recently settled',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        if self._pc_book_locked:
            label(history_box,'Session timer history is unavailable right now — see the message above.',size=12,color=MUTED).pack(anchor='w',padx=20,pady=(0,16))
        else:
            settled=session_billing.history(self._pc_book,limit=10)
            if not settled:
                label(history_box,'No settled sessions yet. Ended sessions appear here with their sale reference.',size=12,color=MUTED).pack(anchor='w',padx=20,pady=(0,16))
            cur=self._pc_cur()
            for s in settled:
                ref=f" • sale {s['sale_id']}" if s.get('sale_id') else ''
                when=str(s.get('ended_at',''))[5:16].replace('T',' ')
                try:
                    amount=' • '+cur+session_billing.compute_bill(s['started_at'],s['ended_at'],s['rate'],s['rounding'],s['grace_minutes'])['amount']
                except Exception:
                    amount=''
                label(history_box,f"{s['pc']} • {when} • {s.get('ended_reason','')}{amount}{ref}",size=12,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        cfg_box=card(self.body); cfg_box.pack(fill='x',pady=(0,12))
        label(cfg_box,'Billing settings',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        enabled_var=ctk.BooleanVar(value=bool(cfg.get('enabled',True)))
        ctk.CTkCheckBox(cfg_box,text='Charge hourly PC time',variable=enabled_var).pack(anchor='w',padx=20,pady=(0,8))
        rate_entry=entry(cfg_box,'Rate per hour'); rate_entry.insert(0,str(cfg['rate_per_hour'])); rate_entry.pack(fill='x',padx=20,pady=(0,8))
        round_var=ctk.StringVar(value=str(cfg['rounding']))
        ctk.CTkOptionMenu(cfg_box,values=['minute','15min','hour'],variable=round_var,width=180).pack(anchor='w',padx=20,pady=(0,8))
        grace_entry=entry(cfg_box,'Grace minutes (free at the start)'); grace_entry.insert(0,str(cfg['grace_minutes'])); grace_entry.pack(fill='x',padx=20,pady=(0,8))
        def save_cfg():
            try:
                settings_store.save_pc_billing(enabled_var.get(),rate_entry.get(),round_var.get(),grace_entry.get())
                messagebox.showinfo('Billing settings saved','New sessions use these settings. Running sessions keep the rate they started with.',parent=self)
                self.pc_time_screen()
            except (ValueError,OSError) as exc: messagebox.showerror('Could not save settings',str(exc),parent=self)
        action_row(cfg_box,primary=(('Save billing settings',save_cfg),),pady=(4,16))

    def ocr_screen_part(self):
        show_ocr(self,self.body,card,label,button)
    def create_shell(self):
        self.grid_columnconfigure(1,weight=1); self.grid_rowconfigure(0,weight=1)
        side=ctk.CTkFrame(self,width=220,corner_radius=0,fg_color='#141B2A'); side.grid(row=0,column=0,sticky='nsew'); side.grid_propagate(False)
        brand=ctk.CTkFrame(side,fg_color='transparent'); brand.pack(fill='x',padx=23,pady=(29,35))
        self.brand_icon=ctk.CTkLabel(brand,text='',image=self.icon_images[self.business_icon]); self.brand_icon.pack(side='left',padx=(0,10))
        column=ctk.CTkFrame(brand,fg_color='transparent'); column.pack(side='left'); self.brand_label=ctk.CTkLabel(column,textvariable=self.business_name,text_color='white',font=ctk.CTkFont(family=FONT,size=17,weight='bold'),wraplength=150,justify='left'); self.brand_label.pack(anchor='w'); label(column,f'DOCUMENT STUDIO • v{APP_BUILD}',size=10,bold=True,color='#99A9C3').pack(anchor='w')
        label(side,'WORKSPACE',size=10,bold=True,color='#8FA1BF').pack(anchor='w',padx=25,pady=(0,9))
        info=ctk.CTkFrame(side,fg_color='#273248',corner_radius=12); info.pack(side='bottom',fill='x',padx=15,pady=12)
        label(info,'PRIVATE BY DEFAULT',size=10,bold=True,color='#B9FF70').pack(anchor='w',padx=13,pady=(12,3)); label(info,'Files stay on this computer\nunless you choose AI.\nUsage stats are opt-in.',size=11,color='#B9C7DC',justify='left').pack(anchor='w',padx=13,pady=(0,12))
        nav=ctk.CTkScrollableFrame(side,fg_color='transparent',corner_radius=0);nav.pack(side='top',fill='both',expand=True,padx=(6,0))
        for name,icon in [('Home','⌂'),('Price list','≡'),('PDF tools','▤'),('Bluetooth files',None),('Print station','⎙'),('Scan & images','▧'),('A4 picture sheets','▦'),('Career documents','✎'),('Cards & invitations','▭'),('Forms creator','⊞'),('Receipts','▣'),('PC time','◔'),('Sales reports','▧'),('Price settings','≡'),('Business settings','⚙'),('AI settings','✦'),('Projects & recovery','▣'),('About & contact','ⓘ'),('Help & privacy','?')]:
            btn_kw={'image':self.icon_images['bluetooth_nav_muted'],'compound':'left','text':f' {name}'} if icon is None else {'text':f'{icon}   {name}'}
            b=ctk.CTkButton(nav,height=38,anchor='w',corner_radius=10,fg_color='transparent',hover_color='#303C55',text_color='#C4D0E5',font=ctk.CTkFont(family=FONT,size=13,weight='bold'),command=lambda n=name:self.show(n),**btn_kw); b.pack(fill='x',padx=(5,4),pady=2); self.nav_buttons[name]=b
        main=ctk.CTkFrame(self,fg_color='transparent'); main.grid(row=0,column=1,sticky='nsew'); main.grid_rowconfigure(1,weight=1); main.grid_columnconfigure(0,weight=1)
        bar=ctk.CTkFrame(main,fg_color=BG,height=67); bar.grid(row=0,column=0,sticky='ew',padx=28); bar.grid_propagate(False)
        self.header_title=label(bar,'Home',size=20,bold=True); self.header_title.pack(side='left')
        button(bar,'Next customer',self.clear_customer,secondary=True,width=130,height=34).pack(side='right',pady=15)
        self.lock_staff_btn=button(bar,'',self.lock_staff,secondary=True,image=self.icon_images['lock_staff'],width=38,height=34)
        self.lock_staff_btn.pack(side='right',padx=(0,8),pady=15)
        self.lock_staff_btn.bind('<Enter>',lambda _e:self.status.set('Click to lock staff access & clear AI key' if self.staff_unlocked else 'Staff access is locked'))
        button(bar,'? Help',self.quick_help,secondary=True,width=80,height=34).pack(side='right',padx=(0,8),pady=15)
        button(bar,'Online Templates',self.open_online_templates,secondary=True,width=138,height=34).pack(side='right',padx=(0,8),pady=15)
        self.topbar_update_btn=button(bar,'↑ Update now',self.start_in_app_update,fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=144,height=34)
        ctk.CTkLabel(bar,textvariable=self.clock,text_color='#C4D0E5',font=ctk.CTkFont(family=FONT,size=12,weight='bold')).pack(side='right',padx=(0,20))
        self.container=ctk.CTkFrame(main,fg_color='transparent'); self.container.grid(row=1,column=0,sticky='nsew',padx=28,pady=(0,8))
        self.update_progress_panel=ctk.CTkFrame(main,fg_color=WHITE,corner_radius=10,border_width=1,border_color=BORDER)
        progress_row=ctk.CTkFrame(self.update_progress_panel,fg_color='transparent')
        progress_row.pack(fill='x',padx=14,pady=(9,4))
        self.update_progress_text=ctk.StringVar(value='Preparing update…')
        self.update_progress_percent=ctk.StringVar(value='Starting…')
        ctk.CTkLabel(progress_row,textvariable=self.update_progress_text,text_color=INK,font=ctk.CTkFont(family=FONT,size=11,weight='bold')).pack(side='left')
        ctk.CTkLabel(progress_row,textvariable=self.update_progress_percent,text_color=LIME,font=ctk.CTkFont(family=FONT,size=11,weight='bold')).pack(side='right')
        self.update_progress_bar=ctk.CTkProgressBar(self.update_progress_panel,height=8,corner_radius=4,fg_color=SOFT,progress_color=LIME,mode='determinate')
        self.update_progress_bar.pack(fill='x',padx=14,pady=(0,10))
        self.update_progress_panel.grid(row=2,column=0,sticky='ew',padx=30,pady=(0,6))
        self.update_progress_panel.grid_remove()
        self._update_progress_mode='determinate'
        footer=ctk.CTkFrame(main,fg_color='transparent',height=25); footer.grid(row=3,column=0,sticky='ew',padx=30,pady=(0,10)); label(footer,'●',size=10,color='#B9FF70').pack(side='left',padx=(0,5)); ctk.CTkLabel(footer,textvariable=self.status,text_color=MUTED,font=ctk.CTkFont(family=FONT,size=11)).pack(side='left')
    def show(self,name):
        if name in ('Business settings','Price settings','AI settings','Sales reports','PC time') and not self.require_staff(): return
        if self.current=='Scan & images' and self.ocr_editor and self.ocr_editor.winfo_exists(): self.ocr_text=self.ocr_editor.get('1.0','end-1c')
        self.ocr_editor=None
        if self.current=='Career documents':
            self.sync_career_entries()
            if self.doc_editor and self.doc_editor.winfo_exists(): self.doc_text=self.doc_editor.get('1.0','end-1c')
        if self.current=='Cards & invitations' and callable(getattr(self,'_sync_cards_hook',None)):
            try: self._sync_cards_hook()
            except Exception: pass
        if self.current=='Forms creator' and callable(getattr(self,'_sync_forms_hook',None)):
            try: self._sync_forms_hook()
            except Exception: pass
        self._sync_cards_hook=None; self._sync_forms_hook=None
        self.doc_editor=None; self.doc_preview_label=None; self.doc_preview_page_label=None; self.company_cell=None; self.role_label_widget=None; self.company_label_widget=None; self.long_fields={}; self.current=name; self.header_title.configure(text=name)
        for key,b in self.nav_buttons.items():
            active=(key==name)
            b.configure(fg_color='#344663' if active else 'transparent',text_color='white' if active else '#C4D0E5')
            if key=='Bluetooth files':
                b.configure(image=self.icon_images['bluetooth_nav' if active else 'bluetooth_nav_muted'])
        if getattr(self,'print_station',None) is not None: self.print_station.view=None
        for child in self.container.winfo_children(): safe_destroy(child)
        self.body=ctk.CTkScrollableFrame(self.container,fg_color='transparent',corner_radius=0); self.body.pack(fill='both',expand=True)
        {'Home':self.home,'Projects & recovery':self.projects_screen,'Help & privacy':self.help_screen,'About & contact':self.about_screen,'Price list':self.price_list_screen,'PDF tools':self.pdf_screen,'Bluetooth files':self.bluetooth_screen,'Print station':lambda:print_ui.show_print_station(self,self.body,card,label,button,entry),'Scan & images':self.scan_screen,'A4 picture sheets':lambda:PictureSheet(self,self.body,card,label,button),'Career documents':self.career_screen,'Cards & invitations':lambda:show_cards(self,self.body,card,label,button,entry),'Forms creator':lambda:show_forms(self,self.body,card,label,button,entry),'Receipts':self.receipt_screen,'PC time':self.pc_time_screen,'Sales reports':lambda:show_reports(self,self.body,card,label,button,entry),'Price settings':self.price_screen,'Business settings':self.business_screen,'AI settings':self.settings_screen}[name]()
        self._note_screen_visit(name)

    def _note_screen_visit(self, screen_name):
        # Privacy: usage counters are OPT-IN. Until staff explicitly enable them nothing
        # is queued or uploaded, and no counts are accumulated in memory either.
        if not self._telemetry_enabled:
            return
        if screen_name not in cloud_sync.ALLOWED_TELEMETRY_SCREENS:
            return
        total_queued=self.session_state.increment(screen_name)
        now_m=time.monotonic()
        if self._last_telemetry_flush==0.0 or total_queued>=5 or (now_m-self._last_telemetry_flush)>=60.0:
            self._flush_telemetry_async()

    def _flush_telemetry_async(self, force=False):
        if not self._telemetry_enabled:
            return
        now_m=time.monotonic()
        with self._telemetry_lock:
            # Bank whole seconds online since the last accounting point so the owner
            # dashboard can rank "PC online longest". Cap each gap so a sleeping
            # machine cannot invent multi-hour online streaks in one flush.
            if self._telemetry_online_anchor:
                gap=int(now_m-self._telemetry_online_anchor)
                if gap>0:
                    self._pending_online_seconds=min(self._pending_online_seconds+min(gap,900),86400)
            self._telemetry_online_anchor=now_m
            if self._telemetry_inflight:
                return
            # Keep snapshot + clear atomic under the shared lock. SessionState.snapshot()
            # acquires that same non-reentrant lock and would deadlock here.
            snapshot=dict(self._telemetry_counts)
            if not snapshot and not force:
                return
            self._telemetry_counts.clear()
            self._telemetry_inflight=True
            self._last_telemetry_flush=now_m
            online_secs=self._pending_online_seconds
        cur_screen=self.current or 'Home'
        def _done(res=None):
            with self._telemetry_lock:
                self._telemetry_inflight=False
                # Only drop banked online time after the server accepted it.
                if isinstance(res,dict) and res.get('ok') and online_secs:
                    self._pending_online_seconds=max(0,self._pending_online_seconds-online_secs)
        self._workers.run_telemetry_flush(snapshot,cur_screen,APP_BUILD,self._telemetry_counts,self._telemetry_lock,_done,online_secs)

    def _telemetry_tick(self):
        try: self._flush_telemetry_async(force=True)
        except Exception: self._log_exception('_telemetry_tick')
        finally: self.after(90000,self._telemetry_tick)
    def heading(self,parent,title,subtitle):
        label(parent,title,size=24,bold=True).pack(anchor='w',pady=(2,3)); label(parent,subtitle,size=13,color=MUTED,wraplength=740,justify='left').pack(anchor='w',pady=(0,18))
    def home(self):
        if self._available_update and self._available_update.get('update_available'):
            uver=str(self._available_update.get('latest_version') or '').strip()
            unotes=str(self._available_update.get('release_notes') or 'Improvements and bug fixes.').strip().splitlines()[0][:120]
            ubanner=ctk.CTkFrame(self.body,fg_color='#1C2B22',corner_radius=14,border_width=1,border_color='#3D5E44')
            ubanner.pack(fill='x',pady=(0,14))
            uleft=ctk.CTkFrame(ubanner,fg_color='transparent'); uleft.pack(side='left',fill='x',expand=True,padx=18,pady=12)
            label(uleft,f'New update ready: Café Desk v{uver}',size=14,bold=True,color=LIME).pack(anchor='w')
            label(uleft,f'{unotes}  •  Updates inside the app and reopens automatically.',size=12,color='#D4E5D8',wraplength=560,justify='left').pack(anchor='w',pady=(2,0))
            button(ubanner,f'Update & Restart (v{uver})',lambda:self.start_in_app_update(self._available_update),fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=196,height=36).pack(side='right',padx=18,pady=12)
        hero=ctk.CTkFrame(self.body,fg_color='#202B43',corner_radius=18); hero.pack(fill='x',pady=(0,20)); hero.grid_columnconfigure(0,weight=1)
        label(hero,'YOUR ALL-IN-ONE WORKSPACE',size=10,bold=True,color='#B9FF70').pack(anchor='w',padx=26,pady=(25,6))
        label(hero,'Big help for life’s little paperwork.',size=27,bold=True,color='white').pack(anchor='w',padx=26)
        label(hero,'Everything you need for documents and your next career move.',size=13,color='#C3CEE1').pack(anchor='w',padx=26,pady=(7,17))
        button(hero,'Create a career document   →',lambda:self.show('Career documents'),fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=260).pack(anchor='w',padx=26,pady=(0,25))
        hbtns=ctk.CTkFrame(self.body,fg_color='transparent'); hbtns.pack(anchor='w',pady=(0,17))
        button(hbtns,'New here? Open the quick guide  →',lambda:self.show('Help & privacy'),secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(hbtns,'ⓘ About & contact',lambda:self.show('About & contact'),ghost=True).pack(side='left')
        if self.recovery_exists(): label(self.body,'A recovery copy is available. Staff can open it from Projects & recovery.',size=11,color='#B9FF70').pack(anchor='w',pady=(0,10))
        label(self.body,'What can we help with?',size=19,bold=True).pack(anchor='w',pady=(0,11))
        grid=ctk.CTkFrame(self.body,fg_color='transparent'); grid.pack(fill='x'); grid.grid_columnconfigure((0,1),weight=1)
        for i,(title,desc,icon,dest) in enumerate([('Price list','See the café’s current services and prices.','≡','Price list'),('Merge & split PDFs','Bring files together or extract pages.','▤','PDF tools'),('Receive via Bluetooth','Open Windows Bluetooth file transfer.',None,'Bluetooth files'),('Scan & convert','Import images and create a PDF.','▧','Scan & images'),('Career documents','Make a CV, cover letter or introduction.','✎','Career documents'),('Cards & invitations','Design business cards & event invitations (13 templates).','▭','Cards & invitations'),('Forms creator','Build printable & fillable PDF forms and affidavits.','⊞','Forms creator'),('A4 picture sheets','Arrange, crop and resize pictures on A4.','▦','A4 picture sheets'),('AI writing help','Improve your draft with your own API key.','✦','AI settings')]):
            box=card(grid); box.grid(row=i//2,column=i%2,sticky='nsew',padx=(0,10) if i%2==0 else (0,0),pady=(0,10))
            if icon is None: ctk.CTkLabel(box,text='',image=self.icon_images['bluetooth_card']).pack(anchor='w',padx=18,pady=(14,4))
            else: label(box,icon,size=24,bold=True,color='#B9FF70').pack(anchor='w',padx=18,pady=(14,2))
            label(box,title,size=15,bold=True).pack(anchor='w',padx=18); label(box,desc,size=12,color=MUTED).pack(anchor='w',padx=18,pady=(4,10)); button(box,'Open  →',lambda n=dest:self.show(n),ghost=True).pack(anchor='w',padx=18,pady=(0,14))
    def saved_job(self,description,fn,success,service):
        """Customer-visible saves only. Temporary and recovery writes use job()."""
        if self.busy:return messagebox.showinfo('Please wait','Another task is still running.',parent=self)
        try:
            data=settings_store.load_settings(strict=True)
            currency,item=saved_services.linked_price(data,service)
            if item is None:
                messagebox.showinfo('Choose a saved-work rate',
                    'No automatic rate is set for this tool, so staff must choose a price for this save. '
                    'The choice applies to this save only and is not remembered — link a service in '
                    'Price settings → Automatic receipt rates to skip this prompt. '
                    'Rates are per completed save/job. Use an explicit zero-price service for free work.',parent=self)
                if not self.require_staff():return
                _,prices=price_list.read_prices(data)
                if not prices:
                    messagebox.showinfo('Set prices first','Add your services in Price settings, then retry the save.',parent=self)
                    return
                choices='\n'.join(f"{i+1}. {p['name']} — {currency} {p['price']}" for i,p in enumerate(prices))
                selected=simpledialog.askinteger('Saved-work rate (this save only)',
                    f"Choose the rate for {saved_services.SERVICES[service]} (per save/job):\n\n{choices}\n\nEnter the service number:",
                    minvalue=1,maxvalue=len(prices),parent=self)
                if selected is None:return
                # One-off rate: apply to this save only — never auto-persist to links.
                item=dict(prices[selected-1],qty=1)
            business=self.business_name.get()
            if self.receipt_items and (self.receipt_currency!=currency or self.receipt_business!=business):
                if not self.receipt_recorded:
                    messagebox.showinfo('Finish current receipt','Save or clear the current receipt before using a different business or currency.',parent=self)
                    return
                if not self.reset_receipt():return
            reference=uuid.uuid4().hex
            def work():
                return saved_services.save_and_record(fn,reference,business,currency,item,
                                                     station=data.get('station_name',''))
            def done(payload):
                result,when,error=payload
                if not self.receipt_items:
                    self.receipt_business=business;self.receipt_currency=currency;self.receipt_timestamp=when
                if self.receipt_recorded:self.receipt_token=uuid.uuid4().hex
                self.receipt_items.append(dict(item,_reference=reference,_recorded=not error,_saved_work=True,_created_at=when,_station=data.get('station_name','')))
                active=[x for x in self.receipt_items if not x.get('_excluded')]
                self.receipt_recorded=bool(active) and all(x.get('_recorded') for x in active)
                if getattr(self,'current',None)=='Receipts':self.show('Receipts')
                if error:
                    # Silent for the customer: the file is already saved. The status
                    # bar flags it for staff; the line stays in Receipts for a retry.
                    self.status.set('File saved • sales recording needs retry — check Receipts')
                else:
                    # Default confirmation; the tool's success callback may refine it
                    # with the saved file path. No modal popup interrupts the customer.
                    self.status.set('File saved • added to Receipts and sales totals')
                success(result)
            self.job(description,work,done)
        except (ValueError,OSError) as exc:
            messagebox.showerror('Could not prepare saved-work receipt',str(exc),parent=self)

    def job(self,description,fn,success,error_cb=None,timeout=180):
        """Run `fn` on a worker thread and deliver the result on the Tk main thread.

        Audit fix: a single wedged worker (a stuck WIA scanner, a hung network call) used
        to set `busy=True` forever, which blocked every later tool AND `close_app()`.
        The watchdog frees the desk after `timeout` seconds so staff can carry on; the
        abandoned thread is a daemon and its late result is ignored.
        """
        if self.busy: return messagebox.showinfo('Please wait','Another task is still running.',parent=self)
        self.busy=True; self.status.set(description)
        job_id=uuid.uuid4().hex
        self._active_job_id=job_id
        def work():
            try: self.events.put(('ok',success,fn(),job_id))
            except Exception as exc: self.events.put(('error',error_cb,str(exc),job_id))
        threading.Thread(target=work,daemon=True).start()
        def _watchdog():
            if self.busy and self._active_job_id==job_id:
                self.busy=False; self._active_job_id=None
                self._recovery_store.invalidate()
                if description.startswith('Updating Café Desk to v'):
                    self._hide_update_progress()
                self.status.set(f'“{description}” took too long and was abandoned • the tool is free again')
        try: self.after(int(max(30,timeout))*1000,_watchdog)
        except tk.TclError: pass
    def _log_exception(self, where):
        """Record an unexpected GUI exception without letting it kill a timer or the app."""
        try: self._last_gui_error=datetime.now().strftime('%H:%M:%S')+' — '+str(where)
        except Exception: pass
        logger.exception('Unhandled exception in %s', where)

    def report_callback_exception(self, exc, val, tb):
        """Tkinter callback watchdog.

        Without this, an exception inside a widget callback is printed to a stdout that
        does not exist in the shipped `--windowed` build and the UI is left half-updated
        with no record of why. `poll_events`/timers keep their own guarantees; this is
        the last line of defence for everything else (button clicks, bindings, redraws).
        """
        # Widget-lifecycle noise (a callback firing on an already-destroyed widget) is
        # expected during screen changes. Swallow it so it never reaches the user as a
        # spurious error and never blocks. This is the primary lifecycle safety net now
        # that ctk_safety no longer patches library internals.
        if isinstance(val, tk.TclError) or isinstance(exc, tk.TclError):
            logger.debug('Suppressed widget-lifecycle error in callback: %s', val)
            return
        logger.error('Unhandled exception in widget callback: %s', val, exc_info=(exc, val, tb))
        try: self._last_gui_error=datetime.now().strftime('%H:%M:%S')+' — '+str(val)
        except Exception: pass
        # An unrelated widget failure is not evidence that a tracked worker stopped.
        # Only its result/watchdog may release it, otherwise another task could
        # overlap its side effects (including recovery publication).
        if getattr(self,'_active_job_id',None) is None:
            self.busy=False

    def poll_events(self):
        """Pump worker-thread results on the Tk main thread.

        Hardening (audit fix): the reschedule lives in `finally` because a raising
        success/error callback used to kill this pump permanently — every later job
        result was then silently dropped and `self.busy` stayed True forever, which
        also blocked `close_app()` so the user could not even quit.
        """
        try:
            while True:
                event=self.events.get_nowait()
                kind,callback,result=event[0],event[1],event[2]
                job_id=event[3] if len(event)>3 else None
                if job_id is None:
                    # Out-of-band event (e.g. remote entitlement sync). It must NOT disturb
                    # the active job, otherwise that job's own result is dropped.
                    if kind=='error':
                        try: messagebox.showerror('Café Desk',result,parent=self)
                        except Exception: self._log_exception('error dialog')
                    else:
                        try: callback(result)
                        except Exception: self._log_exception('event callback')
                    continue
                if job_id!=getattr(self,'_active_job_id',None):
                    continue   # result from a job the watchdog already abandoned
                self.busy=False; self._active_job_id=None
                if kind=='error':
                    if callback is not None:
                        try: callback(result)
                        except Exception: self._log_exception('job error_cb')
                    else: self.status.set('Task could not be completed')
                    # Background failures (auto-recovery, telemetry, entitlement sync) must not
                    # open a blocking modal every tick — surface them in the status bar only.
                    if not self._quiet_job_error(result):
                        try: messagebox.showerror('Café Desk',result,parent=self)
                        except Exception: self._log_exception('error dialog')
                else:
                    try:
                        self.status.set('Ready  •  Task completed'); callback(result)
                    except Exception:
                        self._log_exception('job callback')
        except queue.Empty: pass
        finally:
            # `TclError` means the window is gone (normal shutdown): stop quietly.
            try: self.after(100,self.poll_events)
            except tk.TclError: pass

    def _quiet_job_error(self, message):
        """True for background job failures that should not interrupt staff with a modal."""
        return any(tag in str(message) for tag in _QUIET_JOB_ERROR_TAGS)
    def clear_customer(self):
        if self.busy: return messagebox.showinfo('Please wait','Please wait until the current task finishes.',parent=self)
        if not self.can_clear_receipt():return
        if not messagebox.askyesno('Next customer','Clear the current customer’s draft, project photos, picture sheet, cards, forms, OCR text/images, scanned pages, receipt, USB/this-PC print jobs, temporary merge copies, recovery copies and AI key? Staff will be locked. Saved PDFs, saved projects, Downloads and Bluetooth-received files on disk will NOT be deleted.',parent=self): return
        for var in self.values.values(): var.set('')
        if self.current=='Career documents':
            for controls in self.career_entry_controls.values():
                for heading,details in controls:
                    heading.set('')
                    details.delete('1.0','end')
        for widget in self.long_fields.values():
            if widget.winfo_exists(): widget.delete('1.0','end')
        self.recovery_enabled=False; self.delete_recovery_copies(notify=False)
        self._set_key_memory(''); self.ai_generation+=1; self.staff_unlocked=False; self.update_lock_button(); self.receipt_items=[]; self.receipt_currency=None; self.receipt_token=uuid.uuid4().hex; self.receipt_timestamp=None; self.receipt_business=None; self.receipt_recorded=False; self.ocr_text=''; self.ocr_images=[]; self.ocr_selected_index=None; self.ocr_scan_animating=True; self.cv_photo=None; self.cv_thumbnail=None; self.sheet={'items':[],'preset':'4 per page','page':0,'selected':None,'mode':'Fit whole image','brightness':100,'gray':False}; self.card_state={'kind':'Business card','template':cards_renderer.CARD_NAMES[0],'sheet':cards_renderer.SHEET_OPTIONS['Business card'][0][0],'crop_marks':True,'photo':None,'business_fields':cards_renderer.default_fields('Business card'),'invitation_fields':cards_renderer.default_fields('Invitation card')}; self.form_state=forms_renderer.default_form_spec()
        if self.ocr_editor and self.ocr_editor.winfo_exists(): self.ocr_editor.delete('1.0','end')
        station=getattr(self,'print_station',None)
        if station is not None:
            # USB / this-PC jobs belong to the customer at the desk; phone jobs carry other
            # customers' pickup codes and expire on their own after the retention time.
            for pjob in station.inbox.jobs():
                if pjob.source!='phone' and pjob.status!='printing': station.inbox.remove(pjob.id)
        self.doc_text=''; self.pdf_files=[]; self.image_files=[]; self.scanned_pages=[]; self.split_source=''; self.split_preview_fingerprint=None; self.unlock_pdf_source=''; self.remove_session_files(); self.session_temp=tempfile.TemporaryDirectory(prefix='cafedesk-')
        if self.doc_editor and self.doc_editor.winfo_exists(): self.doc_editor.delete('1.0','end')
        self.show('Home'); self.status.set('Current workspace cleared  •  Saved files on disk were not deleted')
    def bluetooth_screen(self):
        self.heading(self.body,'Bluetooth files','Receive customer files using the Windows Bluetooth transfer window.')
        box=card(self.body);box.pack(fill='x',pady=(0,12))
        label(box,'1   Pair the phone and computer',size=16,bold=True).pack(anchor='w',padx=20,pady=(17,4))
        label(box,'Turn Bluetooth on and pair the phone in Windows settings. The phone must support Bluetooth file sharing. Windows will ask you to confirm pairing.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,11))
        def launch(action):
            try:action()
            except (ValueError,OSError) as exc:messagebox.showerror('Bluetooth shortcut',str(exc),parent=self)
        button(box,'Open Windows Bluetooth settings',lambda:launch(bluetooth_access.open_settings),secondary=True,width=220).pack(anchor='w',padx=20,pady=(0,18))
        box=card(self.body);box.pack(fill='x',pady=(0,12))
        label(box,'2   Receive the file',size=16,bold=True).pack(anchor='w',padx=20,pady=(17,4))
        label(box,'Open Windows Bluetooth File Transfer, choose Receive files, then send the file from the paired phone. In Windows, choose where to save it and select Finish.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,11))
        button(box,'Receive via Bluetooth',lambda:launch(bluetooth_access.open_transfer),width=195).pack(anchor='w',padx=20,pady=(0,10))
        label(box,'This opens a separate Windows window. Café Desk does not receive or open files automatically. Android devices with Bluetooth file sharing may work; iPhone Bluetooth file transfer to Windows is generally unavailable.',size=11,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,18))
        box=card(self.body);box.pack(fill='x',pady=(0,12))
        label(box,'3   Choose the received file',size=16,bold=True).pack(anchor='w',padx=20,pady=(17,4))
        label(box,'After Windows has saved the file, choose it below. You can also open it from another Café Desk tool. Do not open files from senders you do not trust.',size=12,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,11))
        row=ctk.CTkFrame(box,fg_color='transparent');row.pack(fill='x',padx=20,pady=(0,12))
        def add_received(kind):
            types=[('PDF files','*.pdf')] if kind=='pdf' else [('Images','*.png *.jpg *.jpeg *.bmp *.tif *.tiff')]
            paths=filedialog.askopenfilenames(parent=self,title='Choose received '+('PDF files' if kind=='pdf' else 'images'),filetypes=types)
            if not paths: return
            valid=[]; skipped=[]
            for p in paths:
                try:
                    if kind=='pdf': services.assert_safe_user_input(p)
                    else:
                        with services.open_safe_image(p): pass
                    valid.append(p)
                except ValueError as exc:
                    skipped.append(f'{Path(p).name}: {exc}')
            if skipped: messagebox.showwarning('Some files skipped','\n'.join(skipped[:5]),parent=self)
            if valid:
                if kind=='pdf':
                    self.pdf_files.extend(valid)
                    self.show('PDF tools')
                else:
                    if kind=='ocr': self.ocr_images.extend(valid)
                    else: self.image_files.extend(valid)
                    self.show('Scan & images')
        button(row,'Add received PDF',lambda:add_received('pdf'),secondary=True,width=160).pack(side='left',padx=(0,8))
        button(row,'Add received images',lambda:add_received('image'),secondary=True,width=170).pack(side='left',padx=(0,8))
        button(row,'Add received for OCR',lambda:add_received('ocr'),secondary=True,width=175).pack(side='left')
        label(box,'Windows saves the received files on the computer. Next customer clears the app’s lists, not the saved files. Delete them separately when appropriate.',size=11,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=20,pady=(0,18))
        if sys.platform!='win32':label(self.body,'The shortcuts on this page currently work on Windows only. Use your operating system’s file-sharing tools on macOS or Linux.',size=12,color='#E8C187',wraplength=740,justify='left').pack(anchor='w',pady=(0,10))
    def filebox(self,parent,kind):
        box=card(parent); box.pack(fill='x',pady=(0,14)); files=self.pdf_files if kind=='pdf' else self.image_files
        title='Files to merge' if kind=='pdf' else 'Images to convert'; desc='Select PDFs and arrange them in the order you want.' if kind=='pdf' else 'Choose images in the order you want them in the PDF. Multi-page TIFFs are supported.'
        label(box,title,size=16,bold=True).pack(anchor='w',padx=20,pady=(17,3)); label(box,desc,size=12,color=MUTED).pack(anchor='w',padx=20)
        frame=ctk.CTkFrame(box,fg_color='#121A29',corner_radius=10,border_width=1,border_color=BORDER); frame.pack(fill='x',padx=20,pady=(13,9))
        lst=tk.Listbox(frame,height=5,font=(FONT,11),bg='#121A29',fg=INK,selectbackground='#405270',selectforeground='#FFFFFF',relief='flat',highlightthickness=0,exportselection=False); lst.pack(fill='x',padx=10,pady=10)
        def refresh(select=None):
            lst.delete(0,'end')
            for f in files: lst.insert('end',Path(f).name+'   —   '+str(Path(f).parent))
            if select is not None and 0<=select<len(files): lst.selection_set(select)
        def add():
            ft=[('PDF files','*.pdf')] if kind=='pdf' else [('Images','*.png *.jpg *.jpeg *.bmp *.tif *.tiff')]
            chosen=filedialog.askopenfilenames(parent=self,filetypes=ft)
            if not chosen: return
            skipped=[]
            for p in chosen:
                try:
                    if kind=='pdf': services.assert_safe_user_input(p)
                    else:
                        with services.open_safe_image(p): pass
                    files.append(p)
                except ValueError as exc:
                    skipped.append(f'{Path(p).name}: {exc}')
            if skipped: messagebox.showwarning('Some files skipped','\n'.join(skipped[:5]),parent=self)
            refresh()
        def remove():
            sel=lst.curselection()
            if sel: del files[sel[0]]; refresh()
        def clear_all():
            if files and messagebox.askyesno('Clear list','Remove all files from this list? (Original files on disk are not deleted.)',parent=self):
                files.clear(); refresh()
        def move(d):
            sel=lst.curselection()
            if sel:
                i=sel[0]; j=i+d
                if 0<=j<len(files): files[i],files[j]=files[j],files[i]; refresh(j)
        actions=button_row(box,pady=(0,18))
        button(actions,'Merge & save' if kind=='pdf' else 'Convert to PDF',lambda:self.save_files(kind),width=150).pack(side='left',padx=(0,BTN_PADX))
        if kind=='image':
            button(box,'Unlock more pages',lambda:license_ui.open_addon_modal(self,feature=license_guard.FEATURE_SCAN_PAGES,feature_title='More scan pages'),secondary=True,width=160).pack(anchor='w',padx=20,pady=(0,12))
        button(actions,'＋ Add files',add,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(actions,'Remove',remove,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(actions,'Clear all',clear_all,ghost=True).pack(side='left',padx=(0,BTN_PADX))
        button(actions,'↑',lambda:move(-1),ghost=True,width=38).pack(side='left',padx=(0,4))
        button(actions,'↓',lambda:move(1),ghost=True,width=38).pack(side='left')
        refresh()
    def save_files(self,kind):
        paths=list(self.pdf_files if kind=='pdf' else self.image_files)
        if not paths: return messagebox.showinfo('Add files first','Please add files before continuing.',parent=self)
        out=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],initialfile='merged.pdf' if kind=='pdf' else 'images.pdf')
        if not out: return
        task=services.merge_pdf if kind=='pdf' else services.images_to_pdf
        self.saved_job('Working on your PDF…',lambda:task(paths,out),lambda _:self.status.set(f'All done • PDF saved: {out}'),'merge' if kind=='pdf' else 'images')
    def pdf_screen(self):
        self.heading(self.body,'PDF tools','Simple, reliable tools for the documents you use every day.')
        self.filebox(self.body,'pdf')
        box=card(self.body); box.pack(fill='x',pady=(0,14)); label(box,'Split or extract pages',size=16,bold=True).pack(anchor='w',padx=20,pady=(17,3)); label(box,'Choose a PDF, preview its pages and select the ones to extract, or enter page numbers manually.',size=12,color=MUTED,wraplength=700,justify='left').pack(anchor='w',padx=20)
        row=ctk.CTkFrame(box,fg_color='transparent'); row.pack(fill='x',padx=20,pady=(12,8))
        file_label=label(row,Path(self.split_source).name if self.split_source else 'No PDF selected',size=12,color=MUTED); file_label.pack(side='left',fill='x',expand=True,anchor='w')
        def choose():
            path=filedialog.askopenfilename(parent=self,filetypes=[('PDF document','*.pdf')])
            if path:
                try: services.assert_safe_user_input(path)
                except ValueError as exc: return messagebox.showerror('Cannot open PDF',str(exc),parent=self)
                self.split_source=path;self.split_preview_fingerprint=None;pages.delete(0,'end');file_label.configure(text=Path(path).name)
        button(row,'Choose PDF',choose,secondary=True,width=120).pack(side='right')
        controls=ctk.CTkFrame(box,fg_color='transparent'); controls.pack(fill='x',padx=20,pady=(0,9)); pages=entry(controls,'Pages, e.g. 1-3, 5'); pages.pack(side='left',fill='x',expand=True,padx=(0,8))
        def preview():
            if not self.split_source:return messagebox.showinfo('Select a PDF','Choose a PDF first.',parent=self)
            if self.busy:return messagebox.showinfo('Please wait','Wait for the current task to finish.',parent=self)
            from pdf_picker_ui import PDFPagePicker
            source=self.split_source
            def apply(spec,fp):
                if self.split_source!=source or not pages.winfo_exists():return
                pages.delete(0,'end');pages.insert(0,spec);self.split_preview_fingerprint=fp
            PDFPagePicker(self,source,apply)
        button(controls,'Preview & select pages',preview,secondary=True,width=185).pack(side='left',padx=(0,8));button(controls,'Extract pages',lambda:self.extract(pages.get()),width=130).pack(side='left')
        button(box,'Split every page',self.split_all,secondary=True,width=140).pack(anchor='w',padx=20,pady=(0,19))

        # Paid Add-on: Remove PDF password (Machine-ID owner approval required)
        addon_st=license_guard.current_addon_status(license_guard.FEATURE_PDF_UNLOCK)
        mid_now=addon_st.get('machine_id') or license_guard.get_machine_id()
        ubox=card(self.body); ubox.pack(fill='x',pady=(0,14))
        uhead=ctk.CTkFrame(ubox,fg_color='transparent'); uhead.pack(fill='x',padx=20,pady=(17,3))
        label(uhead,'Remove PDF password',size=16,bold=True).pack(side='left')
        if addon_st.get('valid'):
            label(uhead,f"PAID ADD-ON ACTIVE  •  Expires {addon_st['expires_at']} ({addon_st['days_remaining']}d left)",size=11,bold=True,color=LIME).pack(side='right')
            label(ubox,'Choose a password-protected PDF, enter its current password if required to open it, and save a clean unlocked PDF copy (ready for printing, merging or splitting).',size=12,color=MUTED,wraplength=730,justify='left').pack(anchor='w',padx=20,pady=(0,10))
            urow1=ctk.CTkFrame(ubox,fg_color='transparent'); urow1.pack(fill='x',padx=20,pady=(0,8))
            ufile_lbl=label(urow1,Path(self.unlock_pdf_source).name if self.unlock_pdf_source else 'No protected PDF selected',size=12,color=MUTED)
            ufile_lbl.pack(side='left',fill='x',expand=True,anchor='w')
            def choose_locked_pdf():
                p=filedialog.askopenfilename(parent=self,filetypes=[('PDF document','*.pdf')])
                if p:
                    try: services.assert_safe_user_input(p)
                    except ValueError as exc: return messagebox.showerror('Cannot open PDF',str(exc),parent=self)
                    self.unlock_pdf_source=p; ufile_lbl.configure(text=Path(p).name)
            button(urow1,'Choose protected PDF',choose_locked_pdf,secondary=True,width=170).pack(side='right')

            urow2=ctk.CTkFrame(ubox,fg_color='transparent'); urow2.pack(fill='x',padx=20,pady=(0,18))
            pwd_var=ctk.StringVar(); show_pwd=ctk.BooleanVar(value=False)
            pwd_ent=entry(urow2,'PDF password (leave blank if only print/edit restrictions)',textvariable=pwd_var,show='•')
            pwd_ent.pack(side='left',fill='x',expand=True,padx=(0,8))
            def toggle_pwd(): pwd_ent.configure(show='' if show_pwd.get() else '•')
            ctk.CTkCheckBox(urow2,text='Show',variable=show_pwd,command=toggle_pwd,width=64,fg_color=LIME,checkmark_color='#102006',text_color=MUTED).pack(side='left',padx=(0,8))

            def run_unlock(add_merge=False):
                src=self.unlock_pdf_source
                if not src: return messagebox.showinfo('Select a PDF','Choose a password-protected PDF first.',parent=self)
                pwd_val=pwd_var.get()
                if add_merge:
                    dest=str(Path(self.session_temp.name)/(Path(src).stem+'-unlocked-'+uuid.uuid4().hex[:6]+'.pdf'))
                else:
                    stem=Path(src).stem
                    dest=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],initialfile=f'{stem}-unlocked.pdf')
                    if not dest: return
                def done(res):
                    pages_n,was_enc=res
                    pwd_var.set('')
                    if add_merge:
                        self.pdf_files.append(dest)
                        self.show('PDF tools')
                        self.status.set(f'Unlocked • {pages_n} page(s) added to Files to merge')
                    else:
                        note='Password removed' if was_enc else 'No password was set; saved a clean copy'
                        self.status.set(f'PDF unlocked • {pages_n} page(s) saved: {dest}')
                if add_merge:self.job('Removing PDF password…',lambda:services.remove_pdf_password(src,dest,pwd_val),done)
                else:self.saved_job('Removing PDF password…',lambda:services.remove_pdf_password(src,dest,pwd_val),done,'unlock')

            button(urow2,'Unlock & save PDF',lambda:run_unlock(False),fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(side='left',padx=(0,BTN_PADX))
            button(urow2,'＋ Unlock to merge',lambda:run_unlock(True),secondary=True).pack(side='left')
        else:
            label(uhead,'PAID ADD-ON  •  ADMIN APPROVAL REQUIRED',size=11,bold=True,color='#FFDBA2').pack(side='right')
            label(ubox,'Disable and strip passwords from customer PDFs (bank statements, payslips, e-statements & restricted PDFs) so they print and merge cleanly.\nThis is a paid add-on locked per computer — send this PC’s Machine ID to the Café Desk team for approval and paste your Paid Add-on Key (CDADD1...).',size=12,color=MUTED,wraplength=730,justify='left').pack(anchor='w',padx=20,pady=(0,12))
            lock_row=ctk.CTkFrame(ubox,fg_color='#131B2A',corner_radius=10,border_width=1,border_color=BORDER); lock_row.pack(fill='x',padx=20,pady=(0,18))
            label(lock_row,f'Machine ID:  {mid_now}',size=13,bold=True,color=LIME).pack(side='left',padx=14,pady=12)
            button(lock_row,'Activate Paid Add-on Key',lambda:license_ui.open_addon_modal(self,on_updated=lambda _i:self.show('PDF tools')),fg_color=LIME,hover_color='#A9EB65',text_color='#142018').pack(side='right',padx=12,pady=10)
            def ask_owner_wa():
                try:
                    services.open_external_url(services.whatsapp_chat_url(f'Hi, I would like to pay for and activate the PDF Password Remover add-on for Machine ID: {mid_now}'))
                except ValueError as exc:
                    messagebox.showerror('Could not open WhatsApp',str(exc),parent=self)
            button(lock_row,'Request Admin Approval',ask_owner_wa,secondary=True,width=210).pack(side='right',padx=(0,BTN_PADX),pady=10)
    def extract(self,spec):
        src=self.split_source
        if not src: return messagebox.showinfo('Select a PDF','Choose a PDF first.',parent=self)
        if not spec.strip(): return messagebox.showinfo('Page selection','Enter page numbers such as 1-3, 5.',parent=self)
        if self.split_preview_fingerprint is not None:
            try:
                import pdf_preview
                if pdf_preview.fingerprint(src)!=self.split_preview_fingerprint: return messagebox.showerror('PDF changed','The PDF changed since it was previewed. Choose it again and reselect the pages.',parent=self)
            except (OSError,ValueError) as exc:return messagebox.showerror('Cannot read PDF',str(exc),parent=self)
        out=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],initialfile='extracted-pages.pdf')
        if out: self.saved_job('Extracting pages…',lambda:services.extract_pdf(src,spec,out),lambda count:self.status.set(f'All done • {count} page(s) saved: {out}'),'extract')
    def split_all(self):
        src=self.split_source
        if not src: return messagebox.showinfo('Select a PDF','Choose a PDF first.',parent=self)
        folder=filedialog.askdirectory(parent=self,title='Choose output folder (existing files will not be overwritten)')
        if folder: self.saved_job('Splitting pages…',lambda:services.split_each_page(src,folder),lambda count:self.status.set(f'All done • {count} PDF file(s) saved in: {folder}'),'split')
    def scan_screen(self):
        self.heading(self.body,'Scan & convert','Bring paper documents and images into your digital workspace.')
        show_scanner(self,self.body,card,label,button)
        box=card(self.body); box.pack(fill='x',pady=(0,14)); label(box,'Scan a document',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,4)); label(box,'Open your computer’s scanner app, scan and save. Then import the saved images below.\nIf you saved a PDF, use PDF tools instead.',size=12,color=MUTED,justify='left').pack(anchor='w',padx=20); button(box,'Open scanner app   ↗',self.open_scanner,secondary=True,width=175).pack(anchor='w',padx=20,pady=(14,18))
        self.filebox(self.body,'image'); self.ocr_screen_part()
    def open_scanner(self):
        try:
            if sys.platform.startswith('win'): os.startfile('ms-windows-scan:')
            elif sys.platform=='darwin': subprocess.Popen(['open','-a','Image Capture'])
            else: subprocess.Popen(['simple-scan'])
        except Exception: messagebox.showinfo('Scanner app','Could not launch the scanner app. Install/open Windows Scan, Image Capture, or Linux Document Scanner (simple-scan). Install your scanner drivers too. You can use any scanner app and import the result.',parent=self)
    def career_screen(self):
        self.heading(self.body,'Career documents','Add your details, edit your draft, and switch document types & all 13 designs right beside the live A4 preview.')

        form=card(self.body); form.pack(fill='x',pady=(0,12)); label(form,'1   Add your details',size=16,bold=True).pack(anchor='w',padx=20,pady=(16,0))
        self.career_hint=label(form,'',size=12,color=MUTED,wraplength=760,justify='left'); self.career_hint.pack(anchor='w',padx=20,pady=(3,5))
        self.details_grid=ctk.CTkFrame(form,fg_color='transparent'); self.details_grid.pack(fill='x',padx=20,pady=(0,9)); self.details_grid.grid_columnconfigure((0,1),weight=1)
        self.field_cells={}; self.field_labels={}
        self.career_entry_hosts={}; self.career_entry_controls={}
        for key in LABELS:
            cell=ctk.CTkFrame(self.details_grid,fg_color='transparent')
            lbl=label(cell,LABELS[key],size=11,bold=True,color=MUTED); lbl.pack(anchor='w',pady=(0,4))
            self.field_cells[key]=cell; self.field_labels[key]=lbl
            if key in CAREER_ENTRY_FIELDS:
                host=ctk.CTkFrame(cell,fg_color='transparent')
                host.pack(fill='x')
                self.career_entry_hosts[key]=host
                self.render_career_entries(key,parse_career_entries(self.values[key].get()))
            else:
                ph={
                    'name':'e.g. Nandi Mkhize',
                    'contact':'Phone • email • city',
                    'gender':'Leave blank if you do not want it shown',
                    'id_number':'Only enter if required for this application',
                    'role':'Leave blank for a general CV, or e.g. Cashier / Admin',
                    'company':'Only for a specific employer — optional',
                }.get(key,'')
                ctk.CTkEntry(cell,textvariable=self.values[key],placeholder_text=ph,height=37,corner_radius=9,border_color=BORDER,fg_color='#121A29',text_color=INK).pack(fill='x')
        self.layout_career_fields()

        photo_row=ctk.CTkFrame(form,fg_color='transparent'); photo_row.pack(fill='x',padx=20,pady=(8,0))
        self.cv_photo_label=label(photo_row,'CV photo: '+(Path(self.cv_photo).name if self.cv_photo else 'none'),size=11,color=MUTED); self.cv_photo_label.pack(side='left',padx=(0,8))
        button(photo_row,'＋ Choose CV photo',self.choose_cv_photo,secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(photo_row,'Remove photo',self.remove_cv_photo,ghost=True).pack(side='left')
        label(form,'Optional CV photo appears in the A4 preview and exported CV PDF.',size=11,color=MUTED,wraplength=700,justify='left').pack(anchor='w',padx=20,pady=(5,6))
        button(form,'Create draft   →',self.generate,fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=165).pack(anchor='w',padx=20,pady=(2,18))

        editor=card(self.body); editor.pack(fill='both',expand=True,pady=(0,14))
        label(editor,'2   Review, choose template & preview',size=16,bold=True).pack(anchor='w',padx=20,pady=(17,2))
        label(editor,'Edit your text on the left, and choose the Document type & Template right above the live A4 preview.',size=12,color=MUTED).pack(anchor='w',padx=20,pady=(0,10))

        split=ctk.CTkFrame(editor,fg_color='transparent'); split.pack(fill='both',expand=True,padx=20,pady=(0,12))
        split.grid_columnconfigure(0,weight=1)

        left_pane=ctk.CTkFrame(split,fg_color='transparent')
        left_pane.grid(row=0,column=0,sticky='nsew',padx=(0,16))
        self.doc_editor=ctk.CTkTextbox(left_pane,height=470,corner_radius=10,fg_color='#121A29',border_color=BORDER,border_width=1,text_color=INK,font=ctk.CTkFont(family=FONT,size=13),wrap='word')
        self.doc_editor.pack(fill='both',expand=True,pady=(0,10))
        self.doc_editor.insert('1.0',self.doc_text)

        row=ctk.CTkFrame(left_pane,fg_color='transparent'); row.pack(fill='x',pady=(0,8))
        button(row,'Save PDF',self.export_pdf,width=115).pack(side='left',padx=(0,8))
        button(row,'＋ Add to PDF merge',self.add_document_to_merge,secondary=True,width=155).pack(side='left',padx=(0,8))
        button(row,'Save text',self.export_txt,secondary=True,width=110).pack(side='left',padx=(0,8))
        button(row,'✦ Improve with AI',self.improve,secondary=True,width=150).pack(side='left')
        project_row=ctk.CTkFrame(left_pane,fg_color='transparent');project_row.pack(fill='x',pady=(0,4))
        button(project_row,'Save project',lambda:self.save_project('career'),secondary=True,width=135).pack(side='left',padx=(0,8))
        button(project_row,'Open project',self.open_project,secondary=True,width=135).pack(side='left')
        label(left_pane,'Merge copies are temporary until you save the merged PDF. Next customer removes them.',size=11,color=MUTED,wraplength=520,justify='left').pack(anchor='w',pady=(4,0))

        right_pane=ctk.CTkFrame(split,fg_color='#232E44',corner_radius=12,border_width=1,border_color=BORDER)
        right_pane.grid(row=0,column=1,sticky='n')

        # Document type & Template placed right around the preview
        picker_box=ctk.CTkFrame(right_pane,fg_color='transparent')
        picker_box.pack(fill='x',padx=12,pady=(12,8))
        label(picker_box,'Document type',size=11,bold=True,color=MUTED).pack(anchor='w',pady=(0,3))
        ctk.CTkOptionMenu(picker_box,values=CATEGORIES,variable=self.doc_type,command=self.change_doc_type,fg_color=GREEN,button_color=GREEN_HOVER,button_hover_color='#374F77',height=33,width=290).pack(fill='x',pady=(0,7))
        self.template_caption=label(picker_box,'Template • 13 CV designs' if self.doc_type.get()==CATEGORIES[0] else 'Template • 10 options',size=11,bold=True,color=MUTED)
        self.template_caption.pack(anchor='w',pady=(0,3))
        self.template_menu=ctk.CTkOptionMenu(picker_box,values=CV_NAMES if self.doc_type.get()==CATEGORIES[0] else NAMES,variable=self.template,command=self.on_template_change,fg_color=GREEN,button_color=GREEN_HOVER,button_hover_color='#374F77',height=33,width=290)
        self.template_menu.pack(fill='x',pady=(0,6))
        button(picker_box,'↗ Compare all 13 CV designs',self.open_cv_gallery,secondary=True,width=290,height=28).pack(fill='x')

        phead=ctk.CTkFrame(right_pane,fg_color='transparent'); phead.pack(fill='x',padx=12,pady=(6,6))
        label(phead,'A4 PDF preview',size=13,bold=True).pack(side='left')
        pbtns=ctk.CTkFrame(phead,fg_color='transparent'); pbtns.pack(side='right')
        button(pbtns,'↻',lambda:self.refresh_doc_preview(),secondary=True,width=34,height=28).pack(side='left',padx=(0,6))
        ctk.CTkButton(pbtns,text='',image=self.icon_images['enlarge'],command=self.enlarge_doc_preview,width=34,height=28,corner_radius=8,fg_color=SOFT,hover_color='#40506D').pack(side='left')
        self.doc_preview_label=ctk.CTkLabel(right_pane,text='Click "Create draft →"\nor type in the editor,\nthen click "↻"\nto preview the A4 PDF.',width=290,height=390,fg_color='#121A29',corner_radius=8,text_color=MUTED,justify='center')
        self.doc_preview_label.pack(padx=12,pady=(0,8))
        pnav=ctk.CTkFrame(right_pane,fg_color='transparent'); pnav.pack(fill='x',padx=12,pady=(0,10))
        button(pnav,'‹',lambda:self.turn_doc_preview(-1),secondary=True,width=38,height=28).pack(side='left')
        self.doc_preview_page_label=label(pnav,'Page 1 / 1',size=11,bold=True,color=MUTED)
        self.doc_preview_page_label.pack(side='left',expand=True)
        button(pnav,'›',lambda:self.turn_doc_preview(1),secondary=True,width=38,height=28).pack(side='right')

        if self.doc_text.strip():
            self.after(80,self.refresh_doc_preview)

    def layout_career_fields(self):
        if not hasattr(self,'details_grid') or not self.details_grid.winfo_exists(): return
        kind=self.doc_type.get()
        labels=field_labels_for(kind)
        show_company=uses_company_field(kind)
        if kind==CATEGORIES[0]:
            self.career_hint.configure(text='Building a general CV? Leave Desired role blank. Add each skill, job and qualification with its own heading and details; use + to add more. Gender and ID number are optional.')
        elif kind==CATEGORIES[2]:
            self.career_hint.configure(text='Building a professional summary? Leave Desired role blank. Add each skill, job and qualification with its own heading and details; use + to add more.')
        else:
            self.career_hint.configure(text='Add each skill, job and qualification with its own heading and details; use + to add more. Role and company are optional.')
        for cell in self.field_cells.values():
            cell.grid_forget()
        visible=[
            k for k in LABELS
            if (k!='company' or show_company)
            and (k not in ('gender','id_number') or kind==CATEGORIES[0])
        ]
        row_idx=0; col_idx=0
        for key in visible:
            self.field_labels[key].configure(text=labels[key])
            cell=self.field_cells[key]
            if key in CAREER_ENTRY_FIELDS:
                if col_idx==1: row_idx+=1; col_idx=0
                cell.grid(row=row_idx,column=0,columnspan=2,sticky='nsew',padx=0,pady=(8,0))
                row_idx+=1; col_idx=0
                continue
            # If company is hidden, let role span full width neatly so long-text fields start aligned on the next row
            if key=='role' and not show_company:
                if col_idx==1: row_idx+=1; col_idx=0
                cell.grid(row=row_idx,column=0,columnspan=2,sticky='nsew',padx=0,pady=(8,0))
                row_idx+=1; col_idx=0
            else:
                cell.grid(row=row_idx,column=col_idx,sticky='nsew',padx=(0,10) if col_idx==0 else (0,0),pady=(8,0))
                if col_idx==1: row_idx+=1; col_idx=0
                else: col_idx=1

    def render_career_entries(self,key,entries):
        host=self.career_entry_hosts[key]
        for child in host.winfo_children(): safe_destroy(child)
        if not entries: entries=[{'heading':'','details':''}]
        controls:list[tuple[ctk.StringVar,ctk.CTkTextbox]]=[]
        singular={'skills':'Skill','experience':'Experience','education':'Education'}[key]
        placeholders={
            'skills':'Skill name, e.g. Customer service',
            'experience':'Job title, employer and dates',
            'education':'Qualification, school and dates',
        }
        for index,item in enumerate(entries):
            block=ctk.CTkFrame(host,fg_color='#151E2E',corner_radius=9)
            block.pack(fill='x',pady=(0,8))
            title_row=ctk.CTkFrame(block,fg_color='transparent')
            title_row.pack(fill='x',padx=10,pady=(8,5))
            label(title_row,f'{singular} {index+1}',size=11,bold=True,color=MUTED).pack(side='left')
            if len(entries)>1:
                button(title_row,'Remove',lambda k=key,i=index:self.remove_career_entry(k,i),ghost=True).pack(side='right')
            heading=ctk.StringVar(value=item['heading'])
            ctk.CTkEntry(
                block,textvariable=heading,placeholder_text=placeholders[key],height=36,
                corner_radius=8,border_color=BORDER,fg_color='#121A29',text_color=INK,
            ).pack(fill='x',padx=10,pady=(0,6))
            label(block,'Details',size=10,bold=True,color=MUTED).pack(anchor='w',padx=10,pady=(0,3))
            details=ctk.CTkTextbox(
                block,height=96,corner_radius=8,border_color=BORDER,border_width=1,
                fg_color='#121A29',text_color=INK,wrap='word',
                font=ctk.CTkFont(family=FONT,size=12),
            )
            details.pack(fill='x',padx=10,pady=(0,10))
            details.insert('1.0',item['details'])
            controls.append((heading,details))
        self.career_entry_controls[key]=controls
        add_names={'skills':'skill','experience':'experience','education':'education'}
        button(
            host,f'＋ Add another {add_names[key]}',
            lambda k=key:self.add_career_entry(k),secondary=True,
        ).pack(anchor='w',pady=(0,4))

    def add_career_entry(self,key):
        self.sync_career_entries()
        entries=parse_career_entries(self.values[key].get())
        entries.append({'heading':'','details':''})
        self.render_career_entries(key,entries)

    def remove_career_entry(self,key,index):
        self.sync_career_entries()
        entries=parse_career_entries(self.values[key].get())
        if 0<=index<len(entries): entries.pop(index)
        self.render_career_entries(key,entries)

    def on_template_change(self,_choice=None):
        self.doc_preview_page=1
        if self.current_text(): self.refresh_doc_preview()

    def turn_doc_preview(self,delta):
        if not self.current_text(): return
        nxt=max(1,min(self.doc_preview_total,self.doc_preview_page+delta))
        if nxt!=self.doc_preview_page:
            self.doc_preview_page=nxt
            self.refresh_doc_preview()

    def refresh_doc_preview(self):
        if not self.doc_preview_label or not self.doc_preview_label.winfo_exists(): return
        text=self.current_text()
        if not text:
            self.doc_preview_image=None
            self.doc_preview_label.configure(image=None,text='Click "Create draft →"\nor type in the editor,\nthen click "↻ Refresh"\nto preview the A4 PDF.')
            if self.doc_preview_page_label and self.doc_preview_page_label.winfo_exists():
                self.doc_preview_page_label.configure(text='Page 1 / 1')
            return
        if self.busy: return
        category=self.doc_type.get(); index=self.selected_template_index(); photo=self.cv_photo if category==CATEGORIES[0] else None; page=self.doc_preview_page
        def done(res):
            pil_img,clamped_page,total=res
            self.doc_preview_page=clamped_page; self.doc_preview_total=total
            if self.doc_preview_label and self.doc_preview_label.winfo_exists():
                ctk_img=ctk.CTkImage(light_image=pil_img,dark_image=pil_img,size=pil_img.size)
                self.doc_preview_image=ctk_img
                self.doc_preview_label.configure(text='',image=ctk_img)
            if self.doc_preview_page_label and self.doc_preview_page_label.winfo_exists():
                self.doc_preview_page_label.configure(text=f'Page {clamped_page} / {total}')
        self.job('Rendering A4 preview…',lambda:services.render_document_preview(text,category,index,photo,page,max_size=(290,390)),done)

    def enlarge_doc_preview(self):
        text=self.current_text()
        if not text: return messagebox.showinfo('Preview','Create a draft or type in the editor first to enlarge the A4 preview.',parent=self)
        if self.busy: return
        category=self.doc_type.get(); index=self.selected_template_index(); photo=self.cv_photo if category==CATEGORIES[0] else None
        modal_state={'page':self.doc_preview_page,'total':1,'img':None}
        try:
            pil_img,clamped,total=services.render_document_preview(text,category,index,photo,modal_state['page'],max_size=(560,780))
        except Exception as exc:
            return messagebox.showerror('Preview unavailable',str(exc),parent=self)
        modal_state['page']=clamped; modal_state['total']=total
        win=ctk.CTkToplevel(self)
        win.title(f'{category}  •  {self.template.get()} (Large A4 preview)')
        win.configure(fg_color=BG)
        win_w=max(620,pil_img.width+80); win_h=min(880,max(640,pil_img.height+130))
        win.geometry(f'{win_w}x{win_h}')
        win.transient(self)
        head=ctk.CTkFrame(win,fg_color='transparent'); head.pack(fill='x',padx=22,pady=(14,6))
        label(head,f'{category}  •  {self.template.get()}',size=15,bold=True).pack(side='left')
        page_lbl=label(head,f'Page {clamped} / {total}',size=12,bold=True,color=LIME); page_lbl.pack(side='right')
        scroll=ctk.CTkScrollableFrame(win,fg_color='#151D2C',corner_radius=12)
        scroll.pack(fill='both',expand=True,padx=20,pady=6)
        modal_state['img']=ctk.CTkImage(light_image=pil_img,dark_image=pil_img,size=pil_img.size)
        big_lbl=ctk.CTkLabel(scroll,text='',image=modal_state['img'])
        big_lbl.pack(pady=10)
        foot=ctk.CTkFrame(win,fg_color='transparent'); foot.pack(fill='x',padx=22,pady=(6,14))
        def turn_big(delta):
            nxt=max(1,min(modal_state['total'],modal_state['page']+delta))
            if nxt==modal_state['page']: return
            im2,cl2,tot2=services.render_document_preview(text,category,index,photo,nxt,max_size=(560,780))
            modal_state['page']=cl2; modal_state['total']=tot2
            modal_state['img']=ctk.CTkImage(light_image=im2,dark_image=im2,size=im2.size)
            big_lbl.configure(image=modal_state['img']); page_lbl.configure(text=f'Page {cl2} / {tot2}')
        button(foot,'‹ Previous page',lambda:turn_big(-1),secondary=True).pack(side='left',padx=(0,BTN_PADX))
        button(foot,'Next page ›',lambda:turn_big(1),secondary=True).pack(side='left')
        button(foot,'Close',win.destroy,ghost=True).pack(side='right')
        win.grab_set(); win.focus_set()

    def change_doc_type(self,kind):
        choices=CV_NAMES if kind==CATEGORIES[0] else NAMES
        if self.template.get() not in choices: self.template.set(choices[0])
        self.template_menu.configure(values=choices)
        self.template_caption.configure(text='Template • 13 CV designs' if kind==CATEGORIES[0] else 'Template • 10 options')
        self.doc_preview_page=1
        self.layout_career_fields()
        if self.current_text(): self.refresh_doc_preview()
    def selected_template_index(self):
        choices=CV_NAMES if self.doc_type.get()==CATEGORIES[0] else NAMES
        val=self.template.get()
        return choices.index(val) if val in choices else 0
    def open_cv_gallery(self):
        root=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent)); path=root/'cv-design-gallery.html'
        try:
            if not path.exists(): raise FileNotFoundError('The CV design gallery is missing from this installation.')
            if not webbrowser.open(path.as_uri()): raise RuntimeError('Could not open your browser.')
        except Exception as exc: messagebox.showerror('Could not open CV gallery',str(exc),parent=self)
    def choose_cv_photo(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[('Image files','*.png *.jpg *.jpeg *.bmp *.tif *.tiff')])
        if not path: return
        try:
            with services.open_safe_image(path) as image: image.verify()
            self.cv_photo=path; self.cv_photo_label.configure(text='CV photo: '+Path(path).name); self.status.set('CV photo selected • shown in CV preview and PDF')
            if self.current_text() and self.doc_type.get()==CATEGORIES[0]: self.refresh_doc_preview()
        except Exception as exc: messagebox.showerror('Could not open photo',str(exc),parent=self)
    def remove_cv_photo(self):
        self.cv_photo=None; self.cv_photo_label.configure(text='CV photo: none')
        if self.current_text() and self.doc_type.get()==CATEGORIES[0]: self.refresh_doc_preview()
    def sync_career_entries(self):
        for key,controls in self.career_entry_controls.items():
            entries=[]
            for heading,details_widget in controls:
                details=details_widget.get('1.0','end-1c') if details_widget.winfo_exists() else ''
                entries.append({'heading':heading.get(),'details':details})
            self.values[key].set(serialize_career_entries(entries))
    def generate(self):
        self.sync_career_entries()
        if self.doc_editor.get('1.0','end-1c').strip() and not messagebox.askyesno('Replace draft?','This will replace your current editor text. Continue?',parent=self): return
        content=make_document(self.doc_type.get(),self.selected_template_index(),{k:v.get() for k,v in self.values.items()}); self.doc_editor.delete('1.0','end'); self.doc_editor.insert('1.0',content); self.doc_text=content; self.doc_preview_page=1; self.status.set('Draft created  •  Review and edit before saving')
        self.refresh_doc_preview()
    def current_text(self): return self.doc_editor.get('1.0','end-1c').strip() if self.doc_editor else self.doc_text.strip()
    def export_pdf(self):
        text=self.current_text()
        if not text: return messagebox.showinfo('Create a draft','Create or enter a document first.',parent=self)
        out=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',filetypes=[('PDF document','*.pdf')],initialfile='career-document.pdf')
        if out:
            category=self.doc_type.get(); index=self.selected_template_index(); photo=self.cv_photo if category==CATEGORIES[0] else None; self.saved_job('Saving document…',lambda:services.export_document_pdf(text,out,category,index,photo),lambda _:self.status.set(f'All done • PDF saved: {out}'),'career')
    def add_document_to_merge(self):
        text=self.current_text()
        if not text: return messagebox.showinfo('Create a draft','Create or enter a document first.',parent=self)
        category=self.doc_type.get(); index=self.selected_template_index(); photo=self.cv_photo if category==CATEGORIES[0] else None
        temp_path=str(Path(self.session_temp.name)/('CV-' + uuid.uuid4().hex[:10] + '.pdf'))
        def complete(_):
            self.pdf_files.append(temp_path)
            if messagebox.askyesno('Added to PDF merge','A temporary PDF copy was added. Open PDF tools to add other PDFs and merge them? The copy is removed when you clear customer data or close the app.',parent=self): self.show('PDF tools')
        self.job('Adding document to PDF merge…',lambda:services.export_document_pdf(text,temp_path,category,index,photo),complete)
    def export_txt(self):
        text=self.current_text()
        if not text: return messagebox.showinfo('Create a draft','Create or enter a document first.',parent=self)
        out=filedialog.asksaveasfilename(parent=self,defaultextension='.txt',filetypes=[('Text file','*.txt')],initialfile='career-document.txt')
        if out: self.saved_job('Saving document…',lambda:services.export_text(text,out),lambda _:self.status.set(f'All done • Text file saved: {out}'),'career')
    def settings_screen(self):
        self.heading(self.body,'AI settings','Optional writing help — supports Google Gemini (AI Studio), OpenRouter, OpenAI, Groq, DeepSeek & compatible APIs.')
        box=card(self.body); box.pack(fill='x')
        label(box,'Connect an AI provider',size=16,bold=True).pack(anchor='w',padx=20,pady=(18,5))
        label(box,'Paste a Google Gemini key (AIza... from aistudio.google.com/api-keys), OpenRouter (sk-or-v1-...), OpenAI (sk-...), Groq (gsk_...), or DeepSeek key. Auto-detect routes AIza... keys to Gemini, sk-or-... keys to OpenRouter, and gsk_... keys to Groq with a compatible default model.',size=12,color=MUTED,justify='left',wraplength=740).pack(anchor='w',padx=20,pady=(0,12))

        label(box,'Provider',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        custom_wrap=ctk.CTkFrame(box,fg_color='transparent')
        known_defaults=set(services.AI_DEFAULT_MODELS.values())|{'gpt-4o-mini','openai/gpt-4o-mini','openrouter/auto'}
        def on_provider_change(_choice=None):
            choice=self.ai_provider.get()
            if choice=='Custom OpenAI-compatible URL':
                custom_wrap.pack(fill='x',padx=20,pady=(0,12),after=prov_menu)
            else:
                custom_wrap.pack_forget()
            mapped_ep=services.AI_PROVIDERS.get(choice,'')
            if mapped_ep in services.AI_DEFAULT_MODELS:
                cur_m=self.model.get().strip()
                if not cur_m or cur_m in known_defaults:
                    self.model.set(services.AI_DEFAULT_MODELS[mapped_ep])
        prov_menu=ctk.CTkOptionMenu(box,values=list(services.AI_PROVIDERS.keys()),variable=self.ai_provider,command=on_provider_change,fg_color=GREEN,button_color=GREEN_HOVER,height=36,width=330)
        prov_menu.pack(anchor='w',padx=20,pady=(0,12))
        label(custom_wrap,'Custom Chat Completions URL (https://...)',size=11,bold=True,color=MUTED).pack(anchor='w',pady=(0,4))
        ctk.CTkEntry(custom_wrap,textvariable=self.ai_custom_url,placeholder_text='https://openrouter.ai/api/v1/chat/completions',height=38,border_color=BORDER,fg_color='#121A29').pack(fill='x')
        on_provider_change()

        label(box,'API key • hidden from screen; cleared from memory when staff lock (reloaded at unlock if saved below)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        key_row=ctk.CTkFrame(box,fg_color='transparent');key_row.pack(fill='x',padx=20,pady=(0,12))
        key_entry=ctk.CTkEntry(key_row,textvariable=self.key,show='•',height=38,border_color=BORDER,fg_color='#121A29');key_entry.pack(side='left',fill='x',expand=True,padx=(0,8))
        button(key_row,'📋 Paste key',lambda:clipboard_paste.paste_into_entry(key_entry,variable=self.key),secondary=True,width=120).pack(side='left')

        label(box,'Model (e.g. gemini-2.5-flash, openai/gpt-oss-120b for Groq, gpt-4o-mini, openrouter/auto, deepseek-chat)',size=11,bold=True,color=MUTED).pack(anchor='w',padx=20,pady=(0,4))
        ctk.CTkEntry(box,textvariable=self.model,height=38,border_color=BORDER,fg_color='#121A29').pack(fill='x',padx=20,pady=(0,12))

        def test_ai():
            key=self.key.get().strip(); model=self.model.get().strip(); prov=self.ai_provider.get(); curl=self.ai_custom_url.get().strip()
            if not key: return messagebox.showinfo('Enter API key','Paste your API key above first.',parent=self)
            logging_utils.register_secret(key)
            def run_check():
                return services.call_ai_chat(key,model,'Reply with the single word CONNECTED.',provider_choice=prov,custom_url=curl,system_prompt='Reply only with the single word CONNECTED.',max_tokens=16,timeout=30)
            def done(res):
                reply,prov_label,resolved_model=res
                self.status.set(f'AI connection verified • {prov_label} ({resolved_model})')
                messagebox.showinfo('AI connection working',f'Connected to {prov_label}!\n\nModel: {resolved_model}\nTest reply: {reply[:80]}',parent=self)
            self.job('Testing AI connection…',run_check,done)

        def clear_key():
            self._set_key_memory(''); self.ai_generation+=1
            self.status.set('Session AI key cleared' + (' • the saved copy stays on this computer (use “Forget saved key” to delete it)' if ai_key_store.saved_key_info() else ''))
        btn_row=ctk.CTkFrame(box,fg_color='transparent'); btn_row.pack(fill='x',padx=20,pady=(0,15))
        button(btn_row,'Test AI connection',test_ai,fg_color=LIME,hover_color='#A9EB65',text_color='#142018',width=195).pack(side='left',padx=(0,10))
        button(btn_row,'Clear key now',clear_key,secondary=True,width=130).pack(side='left')

        # Remember the key on this computer (encrypted; unlocks only with the staff PIN).
        saved_box=ctk.CTkFrame(box,fg_color='#1A2536',corner_radius=10); saved_box.pack(fill='x',padx=20,pady=(0,15))
        label(saved_box,'Remember key on this computer',size=13,bold=True).pack(anchor='w',padx=14,pady=(11,2))
        protect_text='encrypted with your staff PIN and locked to this Windows account' if ai_key_store.os_protection_available() else 'encrypted with your staff PIN'
        label(saved_box,f'Saves the key {protect_text}. It loads automatically when staff unlock with the PIN, so you do not need to paste it after restarting. A copied file is useless on another computer or without the PIN. Tip: use a free-tier key (e.g. Groq) or set a spending limit with your provider.',size=11,color=MUTED,justify='left',wraplength=700).pack(anchor='w',padx=14,pady=(0,6))
        saved_status=ctk.StringVar()
        def refresh_saved():
            info=ai_key_store.saved_key_info()
            if not info: saved_status.set('No key saved on this computer.')
            elif info.get('damaged'): saved_status.set('⚠ Saved key file is damaged — use “Forget saved key”.')
            else:
                prov_name=(info.get('provider') or 'Auto-detect').split(' (')[0]
                saved_status.set(f"🔒 Saved: {info.get('hint','')}  •  {prov_name}  •  {info.get('model') or 'default model'}  •  {info.get('saved_at','')}")
        label(saved_box,'',size=12,color='#CFE8D4',textvariable=saved_status,justify='left').pack(anchor='w',padx=14,pady=(0,6))
        def save_key_now():
            key=self.key.get().strip()
            if not key: return messagebox.showinfo('Paste API key','Paste your API key above first (and test the connection).',parent=self)
            logging_utils.register_secret(key)
            try:
                prov_choice=self.ai_provider.get()
                curl_to_save=self.ai_custom_url.get().strip() if prov_choice=='Custom OpenAI-compatible URL' else ''
                services.detect_ai_provider(key,prov_choice,curl_to_save)
                rem=settings_store.lockout_remaining()
                if rem>0: return messagebox.showwarning('Try again later',f'Too many incorrect PIN attempts. Wait {int(rem)+1} seconds.',parent=self)
                pin=simpledialog.askstring('Confirm staff PIN','Enter your staff PIN to encrypt and save the key on this computer:',show='*',parent=self)
                if pin is None: return
                if not settings_store.verify_pin(pin):
                    rem_after=settings_store.lockout_remaining()
                    if rem_after>0: self.lockout_until=time.monotonic()+rem_after
                    return messagebox.showerror('Staff access','Incorrect PIN. The key was not saved.',parent=self)
                if len(pin)<8 and not messagebox.askyesno('Short PIN',f'Your staff PIN has only {len(pin)} digits. The saved key is only as strong as this PIN: a short PIN can be guessed by someone who copies files from this computer.\n\nRecommended: change to a 10–12 digit PIN first (Business settings → Change staff PIN).\n\nSave the key anyway?',parent=self): return
                ai_key_store.save_key(key,pin,provider=prov_choice,model=self.model.get().strip(),custom_url=curl_to_save)
            except (ValueError,OSError,settings_store.CorruptedSettingsError) as exc:
                return messagebox.showerror('Could not save key',str(exc),parent=self)
            refresh_saved(); self.status.set('AI key saved (encrypted) on this computer')
            messagebox.showinfo('Key saved','The API key is saved, encrypted, on this computer.\n\nNext time, just unlock staff access with your PIN and AI is ready.',parent=self)
        def forget_key_now():
            if not ai_key_store.saved_key_info(): return messagebox.showinfo('Nothing saved','No AI key is saved on this computer.',parent=self)
            if not messagebox.askyesno('Forget saved key','Delete the saved AI key from this computer?\n\nThe key typed above for this session is also cleared.',parent=self): return
            try: ai_key_store.forget_key()
            except OSError as exc: return messagebox.showerror('Could not delete',str(exc),parent=self)
            self._set_key_memory(''); self.ai_generation+=1; refresh_saved(); self.status.set('Saved AI key deleted from this computer')
        saved_btns=ctk.CTkFrame(saved_box,fg_color='transparent'); saved_btns.pack(fill='x',padx=14,pady=(0,12))
        button(saved_btns,'💾 Save key on this computer',save_key_now,width=230).pack(side='left',padx=(0,10))
        button(saved_btns,'Forget saved key',forget_key_now,secondary=True,width=150).pack(side='left')
        refresh_saved()

        note=ctk.CTkFrame(box,fg_color='#382F27',corner_radius=10); note.pack(fill='x',padx=20,pady=(0,20)); label(note,'Privacy & data minimization',size=12,bold=True,color='#FFDBA2').pack(anchor='w',padx=14,pady=(11,3)); label(note,'Before sending, Café Desk keeps the name/contact lines on this computer and replaces names, e-mails, phone numbers, ID numbers, links and account numbers with placeholders; the real values are put back locally. The rest of the wording is sent to your AI provider, so get the customer’s consent first. Formatting symbols (*, #) in the reply are removed automatically. The API key is cleared from memory when staff lock; if you saved it, it is stored encrypted and only reloads with the staff PIN.',size=12,color='#F1D1A5',justify='left',wraplength=700).pack(anchor='w',padx=14,pady=(0,12))
    def improve(self):
        if not self.require_staff(): return
        text=self.current_text(); key=self.key.get().strip(); model=self.model.get().strip(); prov=self.ai_provider.get(); curl=self.ai_custom_url.get().strip()
        if not text: return messagebox.showinfo('Create a draft','Create or enter a document first.',parent=self)
        if not key or not model: return messagebox.showinfo('Set up AI','Add an API key and model in AI settings first.',parent=self)
        logging_utils.register_secret(key)
        try:
            resolved_ep,prov_label=services.detect_ai_provider(key,prov,curl)
        except ValueError as exc:
            return messagebox.showerror('AI settings',str(exc),parent=self)
        if len(text)>ai_safety.MAX_AI_INPUT_CHARS:
            return messagebox.showerror('Draft too long',f'This draft has {len(text):,} characters. The AI limit is {ai_safety.MAX_AI_INPUT_CHARS:,}. Improve it in smaller parts.',parent=self)
        hidden=ai_safety.protect_personal_details(text).summary()
        training_note='\n• Free AI tiers (e.g. Google Gemini free, OpenRouter free models) may use the text to improve their models.' if prov_label in ('Google Gemini','OpenRouter') else ''
        consent_dest=f'{prov_label} — {ai_safety.endpoint_hostname(resolved_ep)}' if prov_label=='Custom endpoint' else prov_label
        if not messagebox.askyesno('Customer consent & privacy',f'Send this draft to {consent_dest} ({model}) for proof-reading?\n\n🔒 Kept on this computer (replaced with placeholders, never sent):\n{hidden}.\n\n• Get the customer’s explicit permission first.\n• Other wording in the draft (job history, schools, skills) IS sent.{training_note}\n• Standard API charges may apply.\n\nSend draft now?',parent=self): return
        req_gen=self.ai_generation
        def request():
            return services.improve_document_with_ai(key,model,text,provider_choice=prov,custom_url=curl,timeout=60)
        def complete(res):
            if self.ai_generation!=req_gen:
                self.status.set('Discarded AI reply from a locked or cleared session')
                return
            result,used_prov,used_model,missing=res['text'],res['provider'],res['model'],res['missing']
            current=self.current_text()
            if current!=text and not messagebox.askyesno('Draft changed','The draft changed while the request was running. Replace it with the AI result?',parent=self): return
            if missing and not messagebox.askyesno('Check personal details',f'The AI left out {len(missing)} protected detail(s) (for example a phone number, e-mail or name). They may be missing from the improved draft.\n\nUse the AI result anyway? (Choose No to keep the original draft.)',parent=self): return
            self.doc_text=result
            if self.doc_editor and self.doc_editor.winfo_exists(): self.doc_editor.delete('1.0','end'); self.doc_editor.insert('1.0',result)
            self.refresh_doc_preview()
            self.status.set(f'Draft improved via {used_prov} ({used_model}) • personal details kept private')
            messagebox.showinfo('Draft improved',f'Improved via {used_prov} ({used_model}).\nPersonal details were kept on this computer and formatting symbols (*, #) were removed.\nReview the result and check all facts before saving.',parent=self)
        self.job(f'Improving draft with {prov_label}…',request,complete)

if __name__=='__main__':
    if license_ui.ensure_computer_licensed() is not None:
        CafeDesk().mainloop()

