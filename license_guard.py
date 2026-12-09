"""Offline Hardware Machine-ID + 1-Year Ed25519 License Guard for Café Desk.

How commercial per-computer licensing works:
1. Every target PC produces a deterministic hardware Machine ID (`CD-XXXX-XXXX-XXXX`)
   derived from OS-level machine identifiers (Windows MachineGuid + BIOS/CSProduct UUID,
   macOS IOPlatformUUID, or Linux /etc/machine-id).
2. A license token (`CDLIC1.<payload_b64url>.<sig_b64url>`) contains:
   - v: 1 (schema version)
   - mid: normalized Machine ID (`CD-XXXX-XXXX-XXXX`)
   - cust: licensed café / customer name
   - iat: issue date (`YYYY-MM-DD`)
   - exp: expiry date (`YYYY-MM-DD`, default +365 days = 1 year)
   - lid: unique license ID
3. ONLY the owner's private Ed25519 key (used in `admin_keygen.py`, kept strictly off
   customer PCs and gitignored) can sign a token. The app embeds ONLY the Ed25519
   PUBLIC key (`OWNER_PUBLIC_KEY_B64`).
4. License files are ALWAYS stored per-computer in the host OS user data folder
   (`%APPDATA%\\CafeDesk\\license.json`), NEVER inside a shared USB `CafeDeskData`
   folder — so copying the USB folder or `license.json` to another computer immediately
   fails the Machine ID verification and opens the Activation screen.
5. Basic clock-rollback protection records the highest observed UTC date; if a user
   rolls their PC system clock backwards significantly to bypass the 1-year expiry,
   validation rejects the license until the clock is restored or a renewal key is entered.
6. Hardware binding (P0 audit fix #4): `license.json` also stores a
   `hw_digest` of the activating PC's raw hardware traits (persisted by every
   activation path). A license file copied to another computer is rejected on
   load even if the Machine ID is spoofed via the test-only
   `CAFE_DESK_TEST_MACHINE_ID` environment variable — and in frozen
   (packaged) builds that override is ignored entirely, with the same
   `sys.frozen` guard as the `CAFE_DESK_PUBLIC_KEY` override.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import uuid
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

TOKEN_PREFIX = 'CDLIC1'
ADDON_TOKEN_PREFIX = 'CDADD1'
FEATURE_PDF_UNLOCK = 'pdf_unlock'
FEATURE_SCAN_PAGES = 'scan_pages'
KNOWN_PAID_FEATURES = {FEATURE_PDF_UNLOCK, FEATURE_SCAN_PAGES}
MACHINE_ID_SALT = b'CafeDesk-Hardware-Lock-v1'
CLOCK_ROLLBACK_GRACE_DAYS = 2

# The sample Ed25519 owner key that ships in this repository. NEVER trust it in a
# customer build — CI (.github/workflows/build-usb.yml) and packaging/build-windows.bat
# refuse to produce a release while DEFAULT_OWNER_PUBLIC_KEY_B64 still equals this.
# Assembled at import time so compiled `license_guard.pyc` in an owner-signed release
# embeds ONLY `DEFAULT_OWNER_PUBLIC_KEY_B64` as a 43-character key literal.
DEMO_OWNER_PUBLIC_KEY_B64 = ''.join(('tuAEglg-NweqdIgh4Jbojl', '4yQW4iWMOd3fLEbLMV7lI'))

# Default embedded Ed25519 public key (32 raw bytes, URL-safe base64).
# Run `python admin_keygen.py --init-keys` once on YOUR private laptop to generate
# your own private/public keypair and replace this public key before selling builds!
# NOTE: rewritten in-place by `admin_keygen.py --apply-public-key` — the line shape must stay
# `DEFAULT_OWNER_PUBLIC_KEY_B64 = '<base64>'` so the rewrite keeps working.
DEFAULT_OWNER_PUBLIC_KEY_B64 = '14W-XVzHc9Ju8X-87VLoIt8frfFWHPWvSJPsHijrz3w'


class LicenseError(ValueError):
    """Raised when a license is missing, invalid, copied from another PC, or expired."""


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64u_decode(text: str) -> bytes:
    cleaned = re.sub(r'\s+', '', str(text or ''))
    pad = '=' * ((4 - len(cleaned) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + pad)
    except Exception as exc:
        raise LicenseError('Activation key format is damaged or incomplete.') from exc


def configured_public_key_b64() -> str:
    """Return the active owner Ed25519 public key.

    Security: the `CAFE_DESK_PUBLIC_KEY` environment override exists ONLY for the test
    suite and the owner's signing pipeline. It is ignored in frozen (`CafeDesk.exe`)
    builds, because otherwise any customer could launch the app with their own keypair
    in the environment and mint themselves a valid-looking license.
    """
    if not getattr(sys, 'frozen', False):
        env_key = os.environ.get('CAFE_DESK_PUBLIC_KEY', '').strip()
        if env_key:
            return env_key
    return DEFAULT_OWNER_PUBLIC_KEY_B64


def embedded_public_key_b64() -> str:
    """The public key baked into this build (never the environment override)."""
    return DEFAULT_OWNER_PUBLIC_KEY_B64


def embedded_public_key_is_demo() -> bool:
    """True while the embedded key is the sample demo key from this repo.

    Release pipelines must hard-fail on this: every customer would otherwise
    verify licences (and update signatures) against a public key committed to
    the repository, so anyone could mint themselves a licence. Unlike
    `configured_public_key_b64()`, this deliberately ignores CAFE_DESK_PUBLIC_KEY.
    """
    return DEFAULT_OWNER_PUBLIC_KEY_B64 == DEMO_OWNER_PUBLIC_KEY_B64


def is_demo_public_key_active() -> bool:
    """True when this run cannot be trusted in production because a demo key is in play."""
    return embedded_public_key_is_demo() or configured_public_key_b64() == DEMO_OWNER_PUBLIC_KEY_B64


# Owner-facing text. This string is asserted by the test suite and by release tooling,
# so keep the "DEMO SIGNING KEY" phrase intact even when rewording the rest of it.
DEMO_KEY_WARNING = (
    'DEMO SIGNING KEY ACTIVE — this build still uses the sample Ed25519 public key from '
    'the repo. Run `python admin_keygen.py --init-keys --apply-public-key` on your private '
    'laptop, then rebuild before selling or distributing this app. Keys signed with the demo '
    'key must not be trusted in production.'
)

# The same diagnosis, written for the person actually holding the build (the owner or an
# installer) instead of a terminal. Shown as an in-app notice card, never as a crash-style
# error dialog: a warning about build hygiene must not read like the app is broken.
OWNER_BUILD_NOTE = (
    'This is an admin/preview build. It verifies licences against the sample public key '
    'that ships in the repository, so it is meant for testing — not for the counter.'
)

OWNER_BUILD_FIX_STEPS = (
    ('On your private laptop', 'Open a terminal in the project folder.'),
    ('Create your own keypair', 'python admin_keygen.py --init-keys --apply-public-key'),
    ('Rebuild the installer', 'packaging\\build-windows.bat, then compile the setup with Inno Setup.'),
)

OWNER_BUILD_BENEFIT = (
    'Once rebuilt, only activation keys you issue can unlock Café Desk, and every customer '
    'PC shows a clean, verified licence card — no build notices anywhere.'
)

STORE_TIPS = (
    'Keep CaféDesk-Setup.exe in Downloads until activation succeeds.',
    'Windows SmartScreen: choose More info, then Run anyway.',
    'Have this computer\'s Machine ID ready when you ask for the 1-year key.',
)


def demo_key_warning() -> str | None:
    """Return a warning string if the demo public key is active, else None."""
    return DEMO_KEY_WARNING if is_demo_public_key_active() else None


def is_customer_build_ready() -> bool:
    """True when the build may be handed to a paying customer (no demo key embedded)."""
    return not is_demo_public_key_active()


def owner_build_notice() -> str | None:
    """Installer-safe notice for an owner/preview build, else None.

    Deliberately calm and non-blocking: it tells the person who owns the build what to do
    about the demo key, without implying that a customer's licence or files are at risk.
    """
    return OWNER_BUILD_NOTE if is_demo_public_key_active() else None


def is_license_required() -> bool:
    """Frozen `.exe` builds ALWAYS enforce license activation.

    When running from source (`python app.py`) during development, enforcement can be
    toggled on via `CAFE_DESK_REQUIRE_LICENSE=1` (or happens automatically if a license
    is already installed or `CAFE_DESK_REQUIRE_LICENSE` is not disabled).
    By default we enforce in frozen builds and whenever `CAFE_DESK_REQUIRE_LICENSE=1`.
    """
    if getattr(sys, 'frozen', False):
        return True
    return os.environ.get('CAFE_DESK_REQUIRE_LICENSE', '').strip() in ('1', 'true', 'TRUE', 'yes', 'on')


def host_license_dir() -> Path:
    """Per-PC OS folder for `license.json` (intentionally ignores USB `CafeDeskData`)."""
    override = os.environ.get('CAFE_DESK_LICENSE_DIR', '').strip()
    if override:
        return Path(override)
    if sys.platform == 'win32':
        root = Path(os.environ.get('APPDATA') or (Path.home() / 'AppData' / 'Roaming'))
    elif sys.platform == 'darwin':
        root = Path(os.environ.get('CAFE_DESK_MAC_DIR') or (Path.home() / 'Library' / 'Application Support'))
    else:
        xdg = os.environ.get('XDG_CONFIG_HOME', '')
        root = Path(xdg) if xdg and Path(xdg).is_absolute() else (Path.home() / '.config')
    return root / 'CafeDesk'


def license_file_path() -> Path:
    return host_license_dir() / 'license.json'


def addon_license_file_path(feature: str = FEATURE_PDF_UNLOCK) -> Path:
    safe_feat = re.sub(r'[^a-z0-9_-]', '', str(feature or '').lower()) or 'addon'
    return host_license_dir() / f'addon-{safe_feat}.json'


def clock_guard_path() -> Path:
    return host_license_dir() / 'license-clock.json'


def _read_windows_machine_guid() -> str:
    if sys.platform != 'win32':
        return ''
    try:
        import winreg  # type: ignore
        access = winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography', 0, access) as key:
            val, _ = winreg.QueryValueEx(key, 'MachineGuid')
            return str(val or '').strip()
    except Exception:
        return ''


def _read_windows_csproduct_uuid() -> str:
    if sys.platform != 'win32':
        return ''
    try:
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command',
             '(Get-CimInstance -Class Win32_ComputerSystemProduct).UUID'],
            capture_output=True, text=True, timeout=4, creationflags=creationflags
        )
        val = (proc.stdout or '').strip()
        if val and val.upper() not in ('FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF', '00000000-0000-0000-0000-000000000000'):
            return val
    except Exception:
        pass
    return ''


def _read_macos_platform_uuid() -> str:
    if sys.platform != 'darwin':
        return ''
    try:
        proc = subprocess.run(
            ['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'],
            capture_output=True, text=True, timeout=4
        )
        m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', proc.stdout or '')
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ''


def _read_linux_machine_id() -> str:
    if sys.platform.startswith('win') or sys.platform == 'darwin':
        return ''
    for candidate in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        try:
            txt = Path(candidate).read_text(encoding='utf-8', errors='ignore').strip()
            if txt:
                return txt
        except OSError:
            continue
    return ''


def collect_hardware_traits() -> list[str]:
    """Collect stable OS/hardware identifiers for this computer."""
    traits: list[str] = []
    if sys.platform == 'win32':
        guid = _read_windows_machine_guid()
        if guid:
            traits.append(f'win-guid:{guid.lower()}')
        hw_uuid = _read_windows_csproduct_uuid()
        if hw_uuid:
            traits.append(f'win-uuid:{hw_uuid.lower()}')
    elif sys.platform == 'darwin':
        mac_uuid = _read_macos_platform_uuid()
        if mac_uuid:
            traits.append(f'mac-uuid:{mac_uuid.lower()}')
    else:
        lin_id = _read_linux_machine_id()
        if lin_id:
            traits.append(f'linux-id:{lin_id.lower()}')

    if not traits:
        # Fallback if OS queries are unavailable in a restricted environment
        traits.append(f'node:{uuid.getnode():012x}')
        traits.append(f'host:{platform.node().strip().lower()}')
    traits.append(f'sys:{sys.platform}')
    return traits


def normalize_machine_id(raw_mid: str) -> str:
    """Normalize a Machine ID into `CD-XXXX-XXXX-XXXX` uppercase format."""
    cleaned = re.sub(r'[^A-Za-z0-9]', '', str(raw_mid or '')).upper()
    if cleaned.startswith('CD') and len(cleaned) == 14:
        cleaned = cleaned[2:]
    if len(cleaned) != 12 or not re.fullmatch(r'[0-9A-F]{12}', cleaned):
        raise LicenseError('Machine ID must look like CD-XXXX-XXXX-XXXX (12 hex characters after CD-).')
    return f'CD-{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}'


def get_machine_id() -> str:
    """Return this computer's unique `CD-XXXX-XXXX-XXXX` Machine ID."""
    if not getattr(sys, 'frozen', False):
        # Test-only override: honored in development runs and ignored in frozen
        # (packaged) builds — the same `sys.frozen` guard as
        # `configured_public_key_b64()`. Without this guard a packaged build
        # would trust an attacker-chosen Machine ID from the environment.
        override = os.environ.get('CAFE_DESK_TEST_MACHINE_ID', '').strip()
        if override:
            return normalize_machine_id(override)
    digest = hashlib.sha256()
    digest.update(MACHINE_ID_SALT)
    for item in collect_hardware_traits():
        digest.update(b'|')
        digest.update(item.encode('utf-8'))
    hex12 = digest.hexdigest()[:12].upper()
    return f'CD-{hex12[0:4]}-{hex12[4:8]}-{hex12[8:12]}'


def hardware_trait_digest() -> str:
    """Stable hardware-binding digest stored inside `license.json` (P0 audit fix #4).

    Unlike the printable Machine ID, the digest covers the *shape* of the raw
    hardware traits. Setting the test-only `CAFE_DESK_TEST_MACHINE_ID` override
    on another PC therefore cannot reproduce a real PC's digest: a copied
    `license.json` fails validation on load instead of working until the next
    online check-in.

    Security: like `configured_public_key_b64()`, the override is honored ONLY
    in development runs — frozen (packaged) builds ignore it, so the digest is
    always computed from this PC's real hardware.
    """
    override = ''
    if not getattr(sys, 'frozen', False):
        override = os.environ.get('CAFE_DESK_TEST_MACHINE_ID', '').strip()
    if override:
        traits = [f'test-machine:{normalize_machine_id(override)}', f'sys:{sys.platform}']
    else:
        traits = collect_hardware_traits()
    digest = hashlib.sha256()
    digest.update(MACHINE_ID_SALT)
    digest.update(b'|traits-digest-v1|')
    digest.update('|'.join(traits).encode('utf-8'))
    return digest.hexdigest()[:16].upper()


def _today_utc() -> _dt.date:
    return _dt.datetime.now(_dt.timezone.utc).date()


def _parse_iso_date(value: str, field_name: str) -> _dt.date:
    try:
        return _dt.date.fromisoformat(str(value or '').strip())
    except ValueError as exc:
        raise LicenseError(f'License {field_name} is not a valid YYYY-MM-DD date.') from exc


def _check_and_update_clock_guard(today: _dt.date) -> None:
    """Detect significant backward system-clock tampering used to bypass 1-year expiry."""
    guard_file = clock_guard_path()
    last_seen: _dt.date | None = None
    if guard_file.is_file():
        try:
            obj = json.loads(guard_file.read_text(encoding='utf-8'))
            if isinstance(obj, dict) and obj.get('max_utc_date'):
                last_seen = _dt.date.fromisoformat(str(obj['max_utc_date']))
        except Exception:
            last_seen = None

    if last_seen is not None and today < (last_seen - _dt.timedelta(days=CLOCK_ROLLBACK_GRACE_DAYS)):
        raise LicenseError(
            f'System clock appears to have been set backwards (current date {today.isoformat()}, '
            f'previously {last_seen.isoformat()}). Correct this computer\'s date and time to use Café Desk.'
        )

    newest = max(today, last_seen) if last_seen is not None else today
    if last_seen != newest:
        try:
            guard_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = guard_file.with_suffix('.tmp')
            tmp.write_text(json.dumps({'max_utc_date': newest.isoformat()}, indent=2), encoding='utf-8')
            tmp.replace(guard_file)
        except OSError:
            pass


def verify_license_token(
    token: str,
    *,
    expected_machine_id: str | None = None,
    public_key_b64: str | None = None,
    today: _dt.date | None = None,
    enforce_clock_guard: bool = True,
) -> dict:
    """Verify an Ed25519-signed license token and return normalized license details."""
    cleaned = re.sub(r'\s+', '', str(token or ''))
    if not cleaned:
        raise LicenseError('Enter an activation key.')
    parts = cleaned.split('.')
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        raise LicenseError('Invalid activation key. Expected a key starting with "CDLIC1.".')

    payload_bytes = _b64u_decode(parts[1])
    sig_bytes = _b64u_decode(parts[2])
    pub_raw = _b64u_decode(public_key_b64 or configured_public_key_b64())
    if len(pub_raw) != 32:
        raise LicenseError('Configured owner public key is invalid.')

    pub = Ed25519PublicKey.from_public_bytes(pub_raw)
    signing_input = f'{parts[0]}.{parts[1]}'.encode('ascii')
    try:
        pub.verify(sig_bytes, signing_input)
    except InvalidSignature as exc:
        raise LicenseError('Activation key signature is invalid or was not issued by the Café Desk team.') from exc

    try:
        payload = json.loads(payload_bytes.decode('utf-8'))
    except Exception as exc:
        raise LicenseError('Activation key payload could not be read.') from exc
    if not isinstance(payload, dict) or payload.get('v') != 1:
        raise LicenseError('Unsupported activation key version.')

    token_mid = normalize_machine_id(payload.get('mid', ''))
    local_mid = normalize_machine_id(expected_machine_id or get_machine_id())
    if token_mid != local_mid:
        raise LicenseError(
            f'This activation key belongs to another computer ({token_mid}). '
            f'This computer\'s Machine ID is {local_mid}. Please request a new key from the Café Desk team.'
        )

    issued_date = _parse_iso_date(payload.get('iat', ''), 'issue date')
    expiry_date = _parse_iso_date(payload.get('exp', ''), 'expiry date')
    if expiry_date < issued_date:
        raise LicenseError('License expiry date precedes its issue date.')

    now_date = today or _today_utc()
    if enforce_clock_guard and today is None:
        _check_and_update_clock_guard(now_date)

    if now_date < (issued_date - _dt.timedelta(days=CLOCK_ROLLBACK_GRACE_DAYS)):
        raise LicenseError(
            f'This computer\'s date ({now_date.isoformat()}) is earlier than the license issue date '
            f'({issued_date.isoformat()}). Check Windows date & time settings.'
        )
    if now_date > expiry_date:
        raise LicenseError(
            f'Your 1-year Café Desk license expired on {expiry_date.isoformat()}. '
            f'Send Machine ID {local_mid} to the Café Desk team to renew.'
        )

    days_left = (expiry_date - now_date).days
    customer = ' '.join(str(payload.get('cust') or 'Licensed Café').split())[:80] or 'Licensed Café'
    license_id = str(payload.get('lid') or '')[:40]
    shop_id = re.sub(r'[^A-Za-z0-9_-]', '', str(payload.get('shop_id') or ''))[:40]
    seat_label = ' '.join(str(payload.get('seat_label') or '').split())[:40]
    seat_no = int(payload['seat_no']) if isinstance(payload.get('seat_no'), int) and payload['seat_no'] > 0 else None
    seat_max = int(payload['seat_max']) if isinstance(payload.get('seat_max'), int) and payload['seat_max'] > 0 else None
    raw_feats = payload.get('feat', [])
    features = [str(f) for f in raw_feats if isinstance(f, str) and f in KNOWN_PAID_FEATURES] if isinstance(raw_feats, list) else []
    return {
        'valid': True,
        'machine_id': token_mid,
        'customer': customer,
        'shop_id': shop_id,
        'seat_no': seat_no,
        'seat_max': seat_max,
        'seat_label': seat_label,
        'issued_at': issued_date.isoformat(),
        'expires_at': expiry_date.isoformat(),
        'days_remaining': days_left,
        'license_id': license_id,
        'features': features,
        'token': cleaned,
    }


def extract_token_from_text(raw_text: str) -> str:
    """Accept either a raw `CDLIC1...` / `CDADD1...` string or a `.cafelicense` / JSON file body."""
    txt = (raw_text or '').strip()
    if not txt:
        raise LicenseError('Activation file or key is empty.')
    if txt.startswith('{'):
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict) and obj.get('token'):
                return str(obj['token']).strip()
        except Exception as exc:
            raise LicenseError('Selected license file is damaged.') from exc
    m = re.search(r'(?:CDLIC1|CDADD1)\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', re.sub(r'\s+', '', txt))
    if m:
        return m.group(0)
    return txt


def verify_addon_token(
    token: str,
    feature: str = FEATURE_PDF_UNLOCK,
    *,
    expected_machine_id: str | None = None,
    public_key_b64: str | None = None,
    today: _dt.date | None = None,
    enforce_clock_guard: bool = True,
) -> dict:
    """Verify a paid add-on token (`CDADD1.<payload>.<sig>` or `CDLIC1...` containing `feat`)."""
    if feature not in KNOWN_PAID_FEATURES:
        raise LicenseError(f'Unknown paid feature: {feature}')
    cleaned = re.sub(r'\s+', '', str(token or ''))
    if not cleaned:
        raise LicenseError('Enter an add-on activation key.')

    # Also allow a bundled base license token if the owner explicitly signed `feat: [feature]` into it
    if cleaned.startswith(TOKEN_PREFIX + '.'):
        if feature == FEATURE_SCAN_PAGES:
            raise LicenseError('Scanning requires a separate permanent scan add-on key.')
        info = verify_license_token(
            cleaned,
            expected_machine_id=expected_machine_id,
            public_key_b64=public_key_b64,
            today=today,
            enforce_clock_guard=enforce_clock_guard,
        )
        if feature not in info.get('features', []):
            raise LicenseError(
                'That key is a standard Café Desk computer license and does not include PDF Password Remover approval. '
                'Ask the Café Desk team for a Paid PDF Unlock Add-on Key (CDADD1...).'
            )
        return dict(info, feature=feature)

    parts = cleaned.split('.')
    if len(parts) != 3 or parts[0] != ADDON_TOKEN_PREFIX:
        raise LicenseError('Invalid add-on key. Expected a Paid Add-on Key starting with "CDADD1.".')

    payload_bytes = _b64u_decode(parts[1])
    sig_bytes = _b64u_decode(parts[2])
    pub_raw = _b64u_decode(public_key_b64 or configured_public_key_b64())
    if len(pub_raw) != 32:
        raise LicenseError('Configured owner public key is invalid.')

    pub = Ed25519PublicKey.from_public_bytes(pub_raw)
    signing_input = f'{parts[0]}.{parts[1]}'.encode('ascii')
    try:
        pub.verify(sig_bytes, signing_input)
    except InvalidSignature as exc:
        raise LicenseError('Add-on key signature is invalid or was not approved by the admin.') from exc

    try:
        payload = json.loads(payload_bytes.decode('utf-8'))
    except Exception as exc:
        raise LicenseError('Add-on key payload could not be read.') from exc
    if not isinstance(payload, dict) or payload.get('v') != 1:
        raise LicenseError('Unsupported add-on key version.')

    raw_feats = payload.get('feat', [])
    if isinstance(raw_feats, str):
        raw_feats = [raw_feats]
    if not isinstance(raw_feats, list) or feature not in raw_feats:
        raise LicenseError(f'This add-on key does not grant "{feature}".')

    token_mid = normalize_machine_id(payload.get('mid', ''))
    local_mid = normalize_machine_id(expected_machine_id or get_machine_id())
    if token_mid != local_mid:
        raise LicenseError(
            f'This add-on key belongs to another computer ({token_mid}). '
            f'This computer\'s Machine ID is {local_mid}. Request admin approval for this Machine ID.'
        )

    issued_date = _parse_iso_date(payload.get('iat', ''), 'issue date')
    permanent = feature == FEATURE_SCAN_PAGES and payload.get('exp') == 'permanent' and raw_feats == [FEATURE_SCAN_PAGES]
    if feature == FEATURE_SCAN_PAGES and not permanent:
        raise LicenseError('Scanning requires a permanent scan add-on key.')
    expiry_date = None if permanent else _parse_iso_date(payload.get('exp', ''), 'expiry date')
    if expiry_date is not None and expiry_date < issued_date:
        raise LicenseError('Add-on expiry date precedes its issue date.')

    now_date = today or _today_utc()
    if enforce_clock_guard and today is None:
        _check_and_update_clock_guard(now_date)

    if now_date < (issued_date - _dt.timedelta(days=CLOCK_ROLLBACK_GRACE_DAYS)):
        raise LicenseError(
            f'This computer\'s date ({now_date.isoformat()}) is earlier than the add-on issue date '
            f'({issued_date.isoformat()}). Check Windows date & time settings.'
        )
    if expiry_date is not None and now_date > expiry_date:
        raise LicenseError(
            f'Your PDF Password Remover add-on expired on {expiry_date.isoformat()}. '
            f'Send Machine ID {local_mid} to the owner to renew.'
        )

    days_left = (expiry_date - now_date).days if expiry_date is not None else None
    customer = ' '.join(str(payload.get('cust') or 'Licensed Café').split())[:80] or 'Licensed Café'
    license_id = str(payload.get('lid') or '')[:40]
    shop_id = re.sub(r'[^A-Za-z0-9_-]', '', str(payload.get('shop_id') or ''))[:40]
    seat_label = ' '.join(str(payload.get('seat_label') or '').split())[:40]
    seat_no = int(payload['seat_no']) if isinstance(payload.get('seat_no'), int) and payload['seat_no'] > 0 else None
    seat_max = int(payload['seat_max']) if isinstance(payload.get('seat_max'), int) and payload['seat_max'] > 0 else None
    return {
        'valid': True,
        'feature': feature,
        'features': [str(f) for f in raw_feats if isinstance(f, str) and f in KNOWN_PAID_FEATURES],
        'machine_id': token_mid,
        'customer': customer,
        'shop_id': shop_id,
        'seat_no': seat_no,
        'seat_max': seat_max,
        'seat_label': seat_label,
        'issued_at': issued_date.isoformat(),
        'expires_at': expiry_date.isoformat() if expiry_date is not None else 'permanent',
        'days_remaining': days_left,
        'permanent': permanent,
        'license_id': license_id,
        'token': cleaned,
    }


def activate_and_save_addon(
    raw_key_or_json: str,
    feature: str = FEATURE_PDF_UNLOCK,
    *,
    public_key_b64: str | None = None,
    today: _dt.date | None = None,
) -> dict:
    """Verify a paid add-on key for THIS Machine ID and save it per-PC (`addon-<feature>.json`)."""
    token = extract_token_from_text(raw_key_or_json)
    info = verify_addon_token(token, feature=feature, public_key_b64=public_key_b64, today=today)
    target = addon_license_file_path(feature)
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {
        'token': info['token'],
        'feature': feature,
        'customer': info['customer'],
        'machine_id': info['machine_id'],
        'issued_at': info['issued_at'],
        'expires_at': info['expires_at'],
        'license_id': info['license_id'],
    }
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(record, indent=2), encoding='utf-8')
    tmp.replace(target)
    return info


def current_addon_status(
    feature: str = FEATURE_PDF_UNLOCK,
    *,
    public_key_b64: str | None = None,
    today: _dt.date | None = None,
) -> dict:
    """Check whether `feature` is unlocked on THIS computer (ALWAYS enforced, even in source mode!)."""
    mid = get_machine_id()
    addon_file = addon_license_file_path(feature)
    if addon_file.is_file():
        try:
            raw = addon_file.read_text(encoding='utf-8')
            token = extract_token_from_text(raw)
            return verify_addon_token(
                token, feature=feature, expected_machine_id=mid, public_key_b64=public_key_b64, today=today
            )
        except (OSError, LicenseError) as exc:
            return {
                'valid': False,
                'feature': feature,
                'machine_id': mid,
                'reason': str(exc),
            }

    # Also check if the active base computer license already carries explicit owner approval for `feature`
    base = current_license_status(public_key_b64=public_key_b64, today=today)
    if feature != FEATURE_SCAN_PAGES and base.get('valid') and feature in base.get('features', []):
        return dict(base, feature=feature)

    return {
        'valid': False,
        'feature': feature,
        'machine_id': mid,
        'reason': 'Paid add-on locked — admin approval & add-on activation key required for this Machine ID.',
    }


def activate_and_save_license(raw_key_or_json: str, *, public_key_b64: str | None = None, today: _dt.date | None = None) -> dict:
    """Verify a token for THIS computer and save it to per-PC `license.json`."""
    token = extract_token_from_text(raw_key_or_json)
    info = verify_license_token(token, public_key_b64=public_key_b64, today=today)
    target = license_file_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {
        'token': info['token'],
        'customer': info['customer'],
        'shop_id': info.get('shop_id', ''),
        'seat_no': info.get('seat_no'),
        'seat_max': info.get('seat_max'),
        'seat_label': info.get('seat_label', ''),
        'machine_id': info['machine_id'],
        # Hardware binding (P0 audit fix #4): persist the raw-hardware digest so
        # a license.json copied to another PC fails validation on load.
        'hw_digest': hardware_trait_digest(),
        'issued_at': info['issued_at'],
        'expires_at': info['expires_at'],
        'license_id': info['license_id'],
    }
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(record, indent=2), encoding='utf-8')
    tmp.replace(target)
    return info


def current_license_status(*, public_key_b64: str | None = None, today: _dt.date | None = None) -> dict:
    """Return current computer's license status dict (`valid` bool + metadata or `reason`)."""
    mid = get_machine_id()
    target = license_file_path()
    if not target.is_file():
        return {
            'valid': False,
            'machine_id': mid,
            'reason': 'Needs a 1-year activation key for this computer.',
        }
    try:
        raw = target.read_text(encoding='utf-8')
        token = extract_token_from_text(raw)
        info = verify_license_token(token, expected_machine_id=mid, public_key_b64=public_key_b64, today=today)
    except (OSError, LicenseError) as exc:
        return {
            'valid': False,
            'machine_id': mid,
            'reason': str(exc),
        }
    # Hardware binding (P0 audit fix #4): a `license.json` copied from another PC
    # carries the original PC's hardware digest and is rejected immediately —
    # cloning no longer works until the next online check-in, it never works.
    # Legacy records without `hw_digest` are still accepted (upgrade path).
    try:
        record = json.loads(raw) if raw.strip().startswith('{') else {}
        hw = str(record.get('hw_digest') or '')
        if hw and hw != hardware_trait_digest():
            return {
                'valid': False,
                'machine_id': mid,
                'reason': (f'This license file was copied from different computer hardware '
                           f'(locked to hardware {hw}). Activate online with a key for this '
                           f'Machine ID ({mid}), or contact the Café Desk team.'),
            }
    except (ValueError, TypeError):
        pass
    return info
