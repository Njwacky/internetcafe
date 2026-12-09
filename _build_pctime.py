import os

content = r'''"""PC Time (hourly billing) mixin for Café Desk.

Extracted from app.py. All methods operate on the CafeDesk instance (self) and
are mixed in via multiple inheritance.
"""

import tkinter as tk
import customtkinter as ctk
from tkinter import messagebox

from app_ui import label, button, entry, card, action_row, LIME, RED, MUTED, WHITE, BORDER
import session_billing
import settings_store
import local_crypto


class PCTimeMixin:
    """Hourly PC-use billing: timers, expiry overlay, settle & charge."""

    # --- Session book lifecycle ------------------------------------------------

    def _pc_reload(self):
        """Reload the sealed session book; False only while it is PIN-locked."""
        book, warn, locked = session_billing.load_book()
        self._pc_book, self._pc_book_warn, self._pc_book_locked = book, warn, locked
        return not locked

    def _pc_on_unlock(self):
        """local_crypto callback: the staff PIN was entered, so the book is readable."""
        try:
            self._pc_reload()
            if self.current == 'PC time':
                self.pc_time_screen()
        except Exception:
            self._log_exception('pc_on_unlock')

    # --- Tick / refresh -------------------------------------------------------

    def _pc_tick(self):
        """Every 5 s: refresh the live countdown and raise the expiry overlay."""
        try:
            if self._pc_book is not None and not getattr(self, '_pc_book_locked', True):
                expired = session_billing.expired_sessions(self._pc_book)
                if expired and (self._pc_overlay is None or not self._pc_overlay.winfo_exists()):
                    self._pc_show_expiry_overlay(expired)
                elif self._pc_overlay is not None and self._pc_overlay.winfo_exists():
                    self._pc_refresh_overlay(expired)
                if self.current == 'PC time':
                    self._pc_refresh_active()
        except Exception:
            self._log_exception('pc_tick')
        finally:
            try:
                self.after(5000, self._pc_tick)
            except tk.TclError:
                pass

    def _pc_refresh_active(self):
        frame = getattr(self, '_pc_active_frame', None)
        if frame is None or not frame.winfo_exists():
            return
        for child in list(frame.winfo_children()):
            child.destroy()
        self._pc_render_active(frame)

    def _pc_cur(self):
        """Currency symbol for PC time amounts (fresh each render)."""
        try:
            return str(settings_store.load_settings().get('currency') or 'R')
        except Exception:
            return 'R'

    def _pc_render_active(self, frame):
        rows = session_billing.active_view(self._pc_book)
        if not rows:
            label(frame, 'No PCs are running. Start a session above when a customer sits down.',
                  size=12, color=MUTED).pack(anchor='w', padx=20, pady=(4, 16))
            return
        cur = self._pc_cur()
        for row in rows:
            line = ctk.CTkFrame(frame, fg_color='#121A29', corner_radius=10,
                                border_width=1, border_color=BORDER)
            line.pack(fill='x', padx=20, pady=(0, 8))
            left = ctk.CTkFrame(line, fg_color='transparent')
            left.pack(side='left', fill='x', expand=True, padx=14, pady=8)
            if row['expired']:
                state = f"TIME UP — {cur}{row['amount_so_far']} so far • charge and end the session"
                color = RED
            elif row['remaining_minutes'] is None:
                state = f"Running open-ended • {cur}{row['amount_so_far']} so far"
                color = LIME
            else:
                state = f"{row['remaining_minutes']} min left • {cur}{row['amount_so_far']} so far"
                color = LIME if row['remaining_minutes'] > 5 else RED
            title = f"{row['pc']}  •  started {row['started_at'][11:16]}"
            if row['note']:
                title += f"  •  {row['note']}"
            label(left, title, size=13, bold=True).pack(anchor='w')
            label(left, state, size=12, color=color).pack(anchor='w', pady=(2, 0))
            right = ctk.CTkFrame(line, fg_color='transparent')
            right.pack(side='right', padx=10, pady=8)
            if row['planned_minutes'] is not None:
                button(right, '+15 min', lambda sid=row['id']: self._pc_extend(sid),
                       ghost=True, width=86).pack(side='left', padx=(0, 6))
            button(right, 'End & charge', lambda sid=row['id']: self._pc_end(sid),
                   width=118).pack(side='left')

'''

with open('d:\\apps\\vibese\\internetcafe\\app_pctime.py', 'w', encoding='utf-8') as f:
    f.write(content)
print('Part 1 written, chars:', len(content))