"""PC Time (hourly billing) mixin for Cafe Desk.

Extracted from app.py. All methods operate on the CafeDesk instance (self) and
are mixed in via multiple inheritance.
"""

import os
import tkinter as tk
import customtkinter as ctk
from tkinter import messagebox

from app_ui import label, button, entry, card, action_row, LIME, RED, MUTED, WHITE, BORDER
from ctk_safety import safe_destroy
import session_billing
import settings_store
import local_crypto
import os_account


class PCTimeMixin:
    """Hourly PC-use billing: timers, expiry overlay, settle and charge."""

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
        if getattr(self,'body',None) is not None and self.body.winfo_exists():
            for child in list(self.body.winfo_children()):
                safe_destroy(child)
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
