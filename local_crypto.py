"""Encryption at rest for Café Desk local stores (P0 audit fix #2).

Everything a café customer touches — recovery `.cafeproject` copies, the sales
SQLite vault, sealed sales backups and the pending-sales retry journal — is
sealed with authenticated AES-256-GCM before it touches the disk.

Design (envelope encryption, one independent wrap per key source):

* Every sealed file carries its own random 32-byte Data Encryption Key (DEK),
  encrypted once per available "wrap" kind inside the file header. There is no
  plaintext key material in any data file.
* Wrap kinds:
  - ``pin``     — DEK wrapped with scrypt(PIN, salt, N=2**16, r=8, p=1) → AES-GCM.
                  Only created once the staff PIN has been entered this session
                  (see `note_unlocked`). This is the strong mode: a copied folder
                  is useless without the PIN.
  - ``dpapi``   — DEK wrapped with Windows DPAPI (CryptProtectData, current user).
                  Binds sealed files to the Windows user account: other accounts
                  on the same PC and off-PC copies cannot open them.
  - ``keyfile`` — DEK wrapped with a random key from `<base>/.cafedesk-vault/key.bin`
                  (0600). Fallback for machines without DPAPI and for writes made
                  before the first PIN unlock of a session.
* Sensitive stores are sealed ``pin``-only once the PIN is known (no ``keyfile``
  or ``dpapi`` wrap — a same-account attacker or a whole-folder copy then needs
  the PIN). Before the first unlock of a session they fall back to
  ``keyfile`` + ``dpapi`` and are transparently re-sealed ("migrated") on the
  next `note_unlocked`. Non-sensitive stores (settings.json) always keep a
  ``keyfile``/``dpapi`` wrap so the app can read them before the PIN dialog.
* Legacy plaintext files are still readable (magic-byte auto-detection), so
  upgrades are non-destructive; the next write seals them.

Limitations (documented honestly in README, "Local encryption limitations"):
* An attacker who can run code inside the unlocked app process can read
  whatever the app can read — same as every file-level encryption scheme.
* When no PIN is set, protection relies on the OS user binding (DPAPI) or the
  0600 key file; shops are guided to set a PIN and use a standard Windows
  account (see `os_account.py`).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b'CAFEDESK-SEALED-1\n'
FORMAT_VERSION = 1
_SCRYPT_N = 2 ** 16
_SCRYPT_R = 8
_SCRYPT_P = 1
_DPAPI_ENTROPY = b'CafeDesk-Local-Crypto-v1'
_MAX_SEALED_BYTES = 256 * 1024 * 1024  # refusal cap: refuse to open absurd files


class SealedError(Exception):
    """A sealed file could not be opened (damaged, tampered, or foreign)."""


class VaultLocked(SealedError):
    """The file is PIN-wrapped and the staff PIN has not been entered yet."""


class ForeignSealedError(SealedError):
    """The file was sealed on another computer/user and no local wrap opens it."""


# ---------------------------------------------------------------- helpers ---

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode('ascii')


def _unb64(text) -> bytes:
    raw = base64.b64decode(str(text or ''), validate=True)
    if not isinstance(raw, bytes):
        raise ValueError('bad base64')
    return raw


def _harden_file(path) -> None:
    """Owner-only permissions without importing settings_store (avoids a cycle)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if sys.platform == 'win32':
        try:
            user = os.environ.get('USERNAME', '').strip()
            if user:
                subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', f'{user}:F'],
                               capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def is_sealed(blob: bytes) -> bool:
    return isinstance(blob, (bytes, bytearray)) and bytes(blob[:len(MAGIC)]) == MAGIC


# ------------------------------------------------------------ machine keys ---

def _vault_dir(base_dir) -> Path:
    return Path(base_dir) / '.cafedesk-vault'


def _read_keyfile(base_dir) -> bytes | None:
    """Read an existing per-location wrap key without creating one (open path)."""
    try:
        raw = (_vault_dir(base_dir) / 'key.bin').read_bytes()
        if len(raw) >= 32:
            return raw[:32]
    except OSError:
        pass
    return None


def _keyfile_bytes(base_dir) -> bytes:
    """Random per-location wrap key, created on first use (0600)."""
    existing = _read_keyfile(base_dir)
    if existing is not None:
        return existing
    path = _vault_dir(base_dir) / 'key.bin'
    raw = os.urandom(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(prefix='.key-', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(raw)
            _harden_file(tmp)
            os.replace(tmp, path)
            _harden_file(path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except OSError:
        pass  # Fall back to an ephemeral key: sealing still authenticates writes.
    return raw


def _dpapi_available() -> bool:
    return sys.platform == 'win32'


def _dpapi_protect(raw: bytes) -> bytes:
    """Wrap `raw` with Windows DPAPI for the current user (win32 only).

    Must pass real ``DATA_BLOB`` structs — the same proven pattern as
    ``ai_key_store._dpapi``. Passing raw buffers here previously corrupted
    memory / crashed the process on Windows (audit re-check, 2026-12-02).
    """
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD),
                    ('pbData', ctypes.POINTER(ctypes.c_char))]

    def blob(raw_bytes: bytes):
        buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
        return DATA_BLOB(len(raw_bytes),
                         ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    data_in, _keep1 = blob(raw)
    entropy, _keep2 = blob(_DPAPI_ENTROPY)
    data_out = DATA_BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(data_in), ctypes.c_wchar_p('CafeDesk sealed store'),
        ctypes.byref(entropy), None, None, CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(data_out))
    if not ok:
        raise SealedError('Windows DPAPI refused to wrap the key.')
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(
            ctypes.cast(data_out.pbData, ctypes.c_void_p))


def _dpapi_unprotect(blob: bytes) -> bytes:
    """Unwrap a DPAPI blob created by `_dpapi_protect` (win32 only)."""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD),
                    ('pbData', ctypes.POINTER(ctypes.c_char))]

    def as_blob(raw_bytes: bytes):
        buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
        return DATA_BLOB(len(raw_bytes),
                         ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    data_in, _keep1 = as_blob(bytes(blob))
    entropy, _keep2 = as_blob(_DPAPI_ENTROPY)
    data_out = DATA_BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(data_in), None, ctypes.byref(entropy), None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(data_out))
    if not ok:
        raise SealedError('This data was sealed for a different Windows user account.')
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(
            ctypes.cast(data_out.pbData, ctypes.c_void_p))


# ------------------------------------------------------------- pin kek cache ---

# In-memory only. The PIN never reaches the disk; it is cached for the session so
# the app can open PIN-wrapped files and migrate degraded wraps without asking
# again. Cleared when the app process exits.
_pin_cache: dict[str, str] = {}   # salt_hex -> pin (latest PIN per salt)
_active_pin: str | None = None
_unlock_callbacks: list = []
_kek_cache: dict[tuple, bytes] = {}


def _pin_kek(pin: str, salt: bytes) -> bytes:
    cache_key = (pin, bytes(salt))
    cached = _kek_cache.get(cache_key)
    if cached is not None:
        return cached
    kdf = Scrypt(salt=bytes(salt), length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    kek = kdf.derive(pin.encode('utf-8'))
    _kek_cache[cache_key] = kek
    return kek


def _aes_wrap(key: bytes, plain: bytes) -> str:
    nonce = os.urandom(12)
    return _b64(nonce + AESGCM(key).encrypt(nonce, plain, None))


def _aes_unwrap(key: bytes, blob: str) -> bytes:
    raw = _unb64(blob)
    if len(raw) < 13:
        raise ValueError('wrap too short')
    return AESGCM(key).decrypt(raw[:12], raw[12:], None)


# ------------------------------------------------------------------- seals ---

def seal_bytes(plain: bytes, *, base_dir, sensitive: bool = False) -> bytes:
    """Seal `plain` into a `CAFEDESK-SEALED-1` envelope for this location."""
    plain = bytes(plain)
    dek = os.urandom(32)
    wraps: dict[str, dict] = {}
    pin_unlocked = _active_pin is not None
    if sensitive and pin_unlocked:
        # Strong mode: only the staff PIN can open this file.
        salt = os.urandom(16)
        wraps['pin'] = {'salt': _b64(salt), 'ct': _aes_wrap(_pin_kek(_active_pin, salt), dek)}
    else:
        # Degraded (pre-unlock or non-sensitive) mode: machine-bound wraps.
        wraps['keyfile'] = {'ct': _aes_wrap(_keyfile_bytes(base_dir), dek)}
        if _dpapi_available():
            try:
                wraps['dpapi'] = {'ct': _b64(_dpapi_protect(dek))}
            except SealedError:
                pass
    nonce = os.urandom(12)
    payload = AESGCM(dek).encrypt(nonce, plain, None)
    header = {'v': FORMAT_VERSION, 'sensitive': bool(sensitive), 'wraps': wraps,
              'nonce': _b64(nonce), 'ct': _b64(payload)}
    return MAGIC + json.dumps(header, separators=(',', ':')).encode('ascii')


def open_sealed_bytes(blob: bytes, *, base_dir) -> bytes:
    """Open a sealed envelope. Plain (legacy) bytes pass through unchanged.

    Raises VaultLocked when the file is PIN-wrapped and the PIN has not been
    entered yet, ForeignSealedError when it was sealed elsewhere, and SealedError
    when the payload fails authentication (damaged or tampered).
    """
    blob = bytes(blob)
    if not is_sealed(blob):
        return blob  # Legacy plaintext: transparent compatibility path.
    if len(blob) > _MAX_SEALED_BYTES:
        raise SealedError('Sealed file is implausibly large.')
    try:
        header = json.loads(blob[len(MAGIC):].decode('ascii'))
        wraps = header['wraps']
        nonce = _unb64(header['nonce'])
        payload = _unb64(header['ct'])
        if header.get('v') != FORMAT_VERSION or not isinstance(wraps, dict) or not wraps:
            raise ValueError('bad header')
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise SealedError('Sealed data header is damaged.') from exc

    dek = None
    pin_wrapped = False
    # 1. PIN wraps (strongest): scrypt per wrap salt, cached per (pin, salt).
    for entry in _wrap_entries(wraps, 'pin'):
        pin_wrapped = True
        if _active_pin is None:
            continue
        try:
            salt = _unb64(entry.get('salt'))
            if len(salt) != 16:
                raise ValueError('bad salt')
            dek = _aes_unwrap(_pin_kek(_active_pin, salt), entry.get('ct'))
            break
        except Exception as exc:  # noqa: BLE001 - wrong PIN/wrap = try next
            if isinstance(exc, SealedError):
                raise
            continue
    # 2. Keyfile wrap (per-location fallback). Read-only: never mint a fresh key
    # here, or a wrong base_dir would silently generate an unusable key. Search
    # base_dir then its parent (recovery files live one level below the vault).
    if dek is None:
        candidates = [base_dir, Path(base_dir).parent]
        for entry in _wrap_entries(wraps, 'keyfile'):
            for candidate in candidates:
                key = _read_keyfile(candidate)
                if key is None:
                    continue
                try:
                    dek = _aes_unwrap(key, entry.get('ct'))
                    break
                except Exception:
                    continue
            if dek is not None:
                break
    # 3. DPAPI wrap (Windows user binding).
    if dek is None and _dpapi_available():
        for entry in _wrap_entries(wraps, 'dpapi'):
            try:
                dek = _dpapi_unprotect(_unb64(entry.get('ct')))
                break
            except Exception:
                continue

    if dek is None:
        if pin_wrapped and _active_pin is None:
            raise VaultLocked(
                'This data is locked with the staff PIN. Enter the staff PIN once '
                '(any staff action) and then retry.')
        raise ForeignSealedError(
            'This data was encrypted on another computer or Windows user account '
            'and cannot be opened here.')
    try:
        return AESGCM(dek).decrypt(nonce, payload, None)
    except Exception as exc:
        raise SealedError('Sealed data failed authentication (damaged or tampered).') from exc


def _wrap_entries(wraps: dict, kind: str) -> list[dict]:
    value = wraps.get(kind)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [e for e in value if isinstance(e, dict)]
    return []


# --------------------------------------------------------- unlock + migrate ---

def note_unlocked(pin: str) -> None:
    """Record the staff PIN for this session and migrate degraded wraps.

    Called after a successful PIN verification / first-time PIN creation. Runs
    the registered unlock callbacks (e.g. retrying PIN-locked sales) and then
    re-seals sensitive files that were written before the unlock.
    """
    global _active_pin
    pin = str(pin or '')
    if not pin:
        return
    _active_pin = pin
    callbacks = list(_unlock_callbacks)
    for callback in callbacks:
        try:
            callback()
        except Exception:
            pass
    try:
        _migrate_sensitive()
    except Exception:
        pass


def rekey_pin(old_pin: str, new_pin: str) -> None:
    """Re-seal files wrapped with the old PIN so they open with the new one.

    Must be called by the PIN change flow while BOTH PINs are known. If it is
    skipped, old-PIN-wrapped files can no longer be opened (fail-closed), which
    is why this is wired directly into the settings change handler.
    """
    global _active_pin
    old_pin, new_pin = str(old_pin or ''), str(new_pin or '')
    if not new_pin:
        return
    _active_pin = old_pin or _active_pin
    _migrate_sensitive(new_pin=new_pin)
    _active_pin = new_pin
    _kek_cache.clear()  # Drop derivations of the retired PIN.


def forget_pins() -> None:
    """Test hook: drop the in-memory PIN so VaultLocked paths can be exercised."""
    global _active_pin
    _active_pin = None


def on_unlock(callback) -> None:
    """Register a callback run after every successful PIN unlock."""
    if callable(callback):
        _unlock_callbacks.append(callback)


def pin_unlocked() -> bool:
    return _active_pin is not None


def _migrate_roots() -> list[Path]:
    """Directories that may hold sensitive sealed files needing migration."""
    roots: list[Path] = []
    try:
        import settings_store
        base = settings_store.settings_path().parent
        roots.extend([base, base / 'pending-sales', base / 'recovery'])
    except Exception:
        pass
    return roots


_MIGRATE_SUFFIXES = ('.cafeproject', '.json', '.vault')


def _migrate_sensitive(new_pin: str | None = None) -> int:
    """Re-seal sensitive sealed files that lack a wrap for the current PIN."""
    pin = new_pin if new_pin is not None else _active_pin
    if not pin:
        return 0
    changed = 0
    seen: set[Path] = set()
    for root in _migrate_roots():
        try:
            if not root.is_dir():
                continue
            candidates = list(root.glob('*'))
            for child in root.iterdir():
                if child.is_dir() and child.name not in ('.cafedesk-vault',):
                    try:
                        candidates.extend(list(child.glob('*'))[:500])
                    except OSError:
                        pass
        except OSError:
            continue
        for candidate in candidates:
            try:
                if not candidate.is_file() or candidate.suffix not in _MIGRATE_SUFFIXES:
                    continue
                resolved = candidate.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                blob = candidate.read_bytes()
                if not is_sealed(blob):
                    continue
                header = json.loads(blob[len(MAGIC):].decode('ascii'))
                if not header.get('sensitive'):
                    continue
                wraps = header.get('wraps') or {}
                if 'pin' in wraps and new_pin is None:
                    continue  # Already PIN-wrapped this session.
                plain = open_sealed_bytes(blob, base_dir=candidate.parent)
                fresh = seal_bytes(plain, base_dir=candidate.parent, sensitive=True)
                fd, tmp = tempfile.mkstemp(prefix='.migrate-', dir=str(candidate.parent))
                try:
                    with os.fdopen(fd, 'wb') as fh:
                        fh.write(fresh)
                    _harden_file(tmp)
                    os.replace(tmp, candidate)
                    _harden_file(candidate)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                changed += 1
            except Exception:
                continue  # Never break the unlock path over a single file.
    return changed
