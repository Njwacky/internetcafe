"""OS-account enforcement detection for the staff PIN (P0 audit fix #3).

The audit's finding: the PIN is app-level only, and the docs *tell* shops to run
Café Desk under a standard (non-Administrator) Windows account but never detect
or guide that setup. This module closes the loop:

* `admin_status()` reports whether the app is running under an Administrator
  account / elevated process, using locale-independent Windows group SIDs.
* When an admin account is detected, app.py shows a dismissible-but-loud warning
  plus step-by-step guidance for creating a standard "Café Desk" account.
* Guidance also covers BitLocker, because on a shared admin login no app-level
  encryption can protect customer data from whoever sits down next.
"""
from __future__ import annotations

import os
import subprocess
import sys

ADMIN_GROUP_SID = 'S-1-5-32-544'
HIGH_INTEGRITY_SID = 'S-1-16-12288'


def _windows_elevated():
    """True when the process token is elevated (UAC high integrity)."""
    if sys.platform != 'win32':
        return None
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return None


def _windows_group_snapshot():
    """Return (admin_account, elevated_seen, detail) parsed from `whoami /groups`.

    Locale-proof: Windows group *names* localize, but SIDs never do. A standard
    account in Admin Approval Mode still lists the Administrators SID, but with
    the 'deny only' attribute — so a SID line only counts as an admin account
    when it does not say 'deny only'.
    """
    try:
        proc = subprocess.run(['whoami', '/groups'], capture_output=True, text=True,
                              timeout=10, check=False)
        text = proc.stdout or ''
    except Exception:
        return None, False, 'Could not query Windows group membership (whoami failed).'
    admin = False
    for line in text.splitlines():
        if ADMIN_GROUP_SID in line and 'deny only' not in line:
            admin = True
    elevated_seen = HIGH_INTEGRITY_SID in text
    detail = ('Windows Administrators group is present in this account token'
              if admin else
              'Windows Administrators group is not active for this account')
    return admin, elevated_seen, detail


def admin_status() -> dict:
    """Return {'platform','elevated_process','admin_account','detail'}."""
    if sys.platform == 'win32':
        admin, elevated_seen, detail = _windows_group_snapshot()
        elevated = _windows_elevated()
        if elevated is None and elevated_seen:
            elevated = True
        return {'platform': 'win32', 'elevated_process': elevated,
                'admin_account': bool(admin) if admin is not None else None,
                'detail': detail}
    if os.name == 'posix':
        try:
            euid = os.geteuid()
        except AttributeError:
            euid = None
        admin = euid == 0
        return {'platform': sys.platform, 'elevated_process': admin,
                'admin_account': admin,
                'detail': f'POSIX effective uid: {euid}'}
    return {'platform': sys.platform, 'elevated_process': None,
            'admin_account': None, 'detail': 'Platform not recognised'}


def admin_account_detected() -> bool:
    status = admin_status()
    return bool(status.get('admin_account'))


def parse_admin_group_output(text: str) -> bool:
    """Parse `whoami /groups` text; True only when Administrators is enabled."""
    for line in str(text or '').splitlines():
        if ADMIN_GROUP_SID in line and 'deny only' not in line:
            return True
    return False


def guidance_text() -> str:
    """Step-by-step standard-account setup shown in warnings and Help."""
    return (
        'Create a standard (non-Administrator) account for the counter PC:\n'
        '1. Press the Windows key, open Settings → Accounts → Other users (Family & other users).\n'
        '2. Click "Add account" → "I don\'t have this person\'s sign-in information" → "Add a user without a Microsoft account".\n'
        '3. Name it "CafeDesk", leave the password fields as you prefer, click Next.\n'
        '4. Click the new account → "Change account type" → Standard user (NOT Administrator) → OK.\n'
        '5. Sign out of the admin account and sign in as CafeDesk. Put a Café Desk shortcut on that desktop.\n'
        '6. Keep the admin account for installing updates only.\n\n'
        'Then protect the disk too: turn on BitLocker (Manage BitLocker in the Start menu) or '
        'device encryption (Settings → Privacy & security → Device encryption) so a stolen PC or '
        'disk cannot be read on another computer.'
    )


def warning_message() -> str:
    return (
        'Café Desk is running under a Windows Administrator account. On a shared admin '
        'login the staff PIN cannot protect customer documents, sales data or recovery '
        'copies — anyone can read or delete the data folder.\n\n'
        'Run Café Desk from a standard user account on this PC instead.\n\n'
        + guidance_text()
    )
