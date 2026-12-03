"""Timed-access PC billing ("R20/hour per PC") for Café Desk (P0 audit fix #1.

Previously the app could not charge hourly PC use, warn at expiry, lock the PC
or prove usage — shops ran a parallel paper timer. This module is the logic
core (GUI lives in app.py's "PC time" screen):

* `compute_bill` — grace period + minute / 15-minute / hourly rounding.
* `start_session` / `extend_session` / `end_session` — session book mutations.
* Sessions are stored as absolute timestamps in a sealed (encrypted-at-rest)
  JSON book (`pc-sessions.json`), so a restart or crash never loses a timer:
  elapsed time is recomputed from the wall clock.
* Every settled session becomes a normal sale (`sales_outbox.submit`), so
  totals, receipts and CSV exports prove usage like any other service.

No tkinter here — all functions take explicit datetimes so tests can inject a
clock.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

import local_crypto
import sales_outbox
import settings_store

DEFAULT_RATE = '20.00'
ROUNDING_MODES = ('minute', '15min', 'hour')
_HISTORY_CAP = 300


class BillingError(ValueError):
    """Raised for invalid PC-time sessions or configuration."""


# --------------------------------------------------------------- config ----

def default_config() -> dict:
    return {'enabled': True, 'rate_per_hour': DEFAULT_RATE,
            'rounding': 'minute', 'grace_minutes': 5,
            'stations': [], 'owner_main_pc': False}


def billing_config() -> dict:
    """Merged, cleaned config from settings.json (settings_store validates)."""
    try:
        cfg = settings_store.load_settings().get('pc_billing') or {}
    except Exception:
        cfg = {}
    merged = default_config()
    if isinstance(cfg, dict):
        merged.update({k: v for k, v in cfg.items() if k in merged})
    return merged


def startable_stations(cfg: dict = None) -> list:
    """Station names staff may start timers on — owner PCs are never timed."""
    cfg = billing_config() if cfg is None else cfg
    return [str(s.get('name') or '').strip()
            for s in (cfg.get('stations') or [])
            if isinstance(s, dict) and str(s.get('name') or '').strip()
            and not s.get('owner')]


def guard_station(pc_name, cfg: dict = None) -> None:
    """Raise BillingError when timing is not allowed for this machine/station.

    - The owner's main computer never times (owner_main_pc).
    - When a station list exists, only listed non-owner stations may start —
      owner-flagged and unlisted names are refused. With no station list the
    name is free text (backwards compatible), but it must not be empty.
    """
    cfg = billing_config() if cfg is None else cfg
    if cfg.get('owner_main_pc'):
        raise BillingError('This computer is the owner’s main PC — timing is off here.')
    name = str(pc_name or '').strip()
    stations = cfg.get('stations') or []
    if stations:
        if name not in startable_stations(cfg):
            raise BillingError('Pick a station from the list — owner PCs are never timed.')
    elif not name:
        raise BillingError('Enter a PC name or number (e.g. PC 1).')


def minutes_from_prepaid(amount_text: str, rate_text: str) -> int:
    """Convert a prepaid amount into whole minutes at the hourly rate (ceil)."""
    try:
        amount = Decimal(str(amount_text).strip())
        rate = Decimal(str(rate_text).strip())
    except Exception as exc:
        raise BillingError('Enter a valid prepaid amount and hourly rate.') from exc
    if not amount.is_finite() or amount <= 0 or amount > 1000000:
        raise BillingError('Enter a prepaid amount between 0.01 and 1000000.')
    if not rate.is_finite() or rate <= 0 or rate > 1000000:
        raise BillingError('The hourly rate must be greater than zero.')
    minutes = int(((amount / rate) * 60).to_integral_value(rounding=ROUND_CEILING))
    return max(1, minutes)


# ----------------------------------------------------------------- bill ----

def _as_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.astimezone()
    return value


def _parse(moment, field: str) -> datetime:
    if isinstance(moment, datetime):
        return _as_aware(moment)
    try:
        return _as_aware(datetime.fromisoformat(str(moment)))
    except ValueError as exc:
        raise BillingError(f'{field} is not a valid timestamp.') from exc


def compute_bill(started_at, ended_at, rate_per_hour: str = DEFAULT_RATE,
                 rounding: str = 'minute', grace_minutes: int = 0) -> dict:
    """Chargeable minutes + amount between two timestamps."""
    start = _parse(started_at, 'Session start')
    end = _parse(ended_at, 'Session end')
    if end < start:
        end = start
    try:
        rate = Decimal(str(rate_per_hour or '0'))
    except Exception as exc:  # Decimal('abc') raises InvalidOperation, not ValueError
        raise BillingError('The hourly rate must be a number between 0 and 1000000.') from exc
    if not rate.is_finite() or rate < 0 or rate > 1000000:
        raise BillingError('The hourly rate must be a number between 0 and 1000000.')
    seconds = max(0.0, (end - start).total_seconds() - max(0, int(grace_minutes)) * 60)
    minutes = int(-(-seconds // 60))  # ceil to whole minutes
    if rounding == '15min':
        billable = ((minutes + 14) // 15) * 15 if minutes else 0
    elif rounding == 'hour':
        billable = ((minutes + 59) // 60) * 60 if minutes else 0
    elif rounding == 'minute':
        billable = minutes
    else:
        raise BillingError('Rounding must be minute, 15min or hour.')
    amount = (rate * Decimal(billable) / Decimal(60)).quantize(Decimal('0.01'))
    return {'total_minutes': int((end - start).total_seconds() // 60),
            'billable_minutes': billable,
            'amount': format(amount, '.2f'),
            'amount_cents': int(amount * 100)}


# ----------------------------------------------------------------- book ----

def book_path() -> Path:
    return settings_store.settings_path().parent / 'pc-sessions.json'


def fresh_book() -> dict:
    return {'format': 'cafedesk-pc-sessions-1', 'seq': 0, 'sessions': []}


def load_book() -> tuple[dict, str | None, bool]:
    """Load the sealed session book; returns (book, warning_or_None, pin_locked).

    `pin_locked` is True only while the book is PIN-wrapped and the staff PIN
    has not been entered — in that case the returned book is a fresh placeholder
    that must NOT be saved (it would destroy the real timers). Other warnings
    (damaged/foreign/tampered file) return a fresh but *usable* book: the first
    successful save replaces the unreadable file, so the feature self-heals.
    """
    path = book_path()
    try:
        blob = path.read_bytes()
    except FileNotFoundError:
        return fresh_book(), None, False
    except OSError as exc:
        # Unreadable (permissions/lock): block saves so a fresh placeholder can
        # never overwrite real timers we simply failed to read this time.
        return fresh_book(), f'Session timer file unreadable ({exc}).', True
    try:
        plain = local_crypto.open_sealed_bytes(blob, base_dir=path.parent)
        data = json.loads(plain.decode('utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('sessions'), list):
            raise ValueError('bad structure')
        data.setdefault('seq', len(data['sessions']))
        return data, None, False
    except local_crypto.VaultLocked as exc:
        return fresh_book(), str(exc), True
    except (local_crypto.SealedError, OSError, ValueError, UnicodeDecodeError) as exc:
        # SealedError covers tampered/foreign envelopes — never let it escape:
        # load_book runs during app startup and must not crash the launch.
        return fresh_book(), f'Session timer history was unreadable ({exc}); starting fresh.', False


def save_book(book: dict) -> None:
    path = book_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    blob = local_crypto.seal_bytes(
        json.dumps(book, ensure_ascii=False, separators=(',', ':')).encode('utf-8'),
        base_dir=path.parent, sensitive=True)
    fd, tmp = tempfile.mkstemp(prefix='.pcsessions-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(blob)
        settings_store._harden(tmp)
        os.replace(tmp, path)
        settings_store._harden(path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _clean_pc(text: str) -> str:
    label = ' '.join(str(text or '').split())
    if not label:
        raise BillingError('Enter a PC name or number (e.g. PC 1).')
    if len(label) > 24:
        raise BillingError('PC names are limited to 24 characters.')
    return label


def start_session(book: dict, pc: str, *, note: str = '', planned_minutes=None,
                  rate: str = DEFAULT_RATE, rounding: str = 'minute',
                  grace_minutes: int = 0, now=None) -> dict:
    """Start a timed session (`planned_minutes=None` = open-ended)."""
    label = _clean_pc(pc)
    if any(s['status'] == 'active' and s['pc'].casefold() == label.casefold()
           for s in book['sessions']):
        raise BillingError(f'A session is already running on {label}. End it first.')
    started = _parse(now or datetime.now().astimezone(), 'Session start')
    minutes = None
    if planned_minutes is not None:
        minutes = int(planned_minutes)
        if not 1 <= minutes <= 24 * 60:
            raise BillingError('Session length must be between 1 minute and 24 hours.')
    book['seq'] = int(book.get('seq', 0)) + 1
    session = {
        'id': f"PCT-{book['seq']:05d}-{uuid.uuid4().hex[:6]}",
        'pc': label,
        'note': ' '.join(str(note or '').split())[:80],
        'started_at': started.isoformat(timespec='seconds'),
        'planned_minutes': minutes,
        'rate': format(Decimal(str(rate)), '.2f'),
        'rounding': rounding if rounding in ROUNDING_MODES else 'minute',
        'grace_minutes': max(0, int(grace_minutes)),
        'status': 'active',
        'ended_at': None,
        'ended_reason': None,
        'sale_id': None,
    }
    book['sessions'].append(session)
    _prune(book)
    return session


def get_session(book: dict, session_id: str) -> dict:
    for session in book['sessions']:
        if session['id'] == session_id:
            return session
    raise BillingError('That PC session no longer exists (already settled or cleared).')


def extend_session(book: dict, session_id: str, minutes: int) -> dict:
    """Add minutes to a planned session. Open-ended sessions cannot be extended."""
    session = get_session(book, session_id)
    if session['status'] != 'active':
        raise BillingError('That session is already settled.')
    if session['planned_minutes'] is None:
        raise BillingError('This is an open-ended session — end it when the customer is done.')
    minutes = int(minutes)
    if not 1 <= minutes <= 24 * 60:
        raise BillingError('Extend by 1 minute to 24 hours.')
    total = int(session['planned_minutes']) + minutes
    if total > 24 * 60:
        # Refuse instead of silently clamping: the UI reports "extended by 15
        # minutes", so the session length must actually change.
        raise BillingError('A session can run at most 24 hours. End it and start a new session instead.')
    session['planned_minutes'] = total
    return session


def end_session(book: dict, session_id: str, *, now=None,
                reason: str = 'Settled by staff') -> tuple[dict, dict]:
    """End a session and return (session, bill). The sale is submitted by the caller."""
    session = get_session(book, session_id)
    if session['status'] != 'active':
        raise BillingError('That session is already settled.')
    ended = _parse(now or datetime.now().astimezone(), 'Session end')
    session['ended_at'] = ended.isoformat(timespec='seconds')
    session['ended_reason'] = ' '.join(str(reason or 'Settled by staff').split())[:80]
    session['status'] = 'ended'
    bill = compute_bill(session['started_at'], session['ended_at'], session['rate'],
                        session['rounding'], session['grace_minutes'])
    return session, bill


def reactivate_session(book: dict, session_id: str) -> dict:
    """Undo `end_session` when the charge could not be recorded (sale still pending).

    The timer keeps running so the customer's usage is never silently dropped;
    the UI surfaces the error and the durable retry copy stays in the outbox.
    """
    session = get_session(book, session_id)
    session['status'] = 'active'
    session['ended_at'] = None
    session['ended_reason'] = None
    return session


def attach_sale(book: dict, session_id: str, sale_id: str) -> None:
    try:
        get_session(book, session_id)['sale_id'] = str(sale_id)[:64]
    except BillingError:
        pass


def _prune(book: dict) -> None:
    ended = [s for s in book['sessions'] if s['status'] != 'active']
    if len(ended) > _HISTORY_CAP:
        keep = {s['id'] for s in ended[-_HISTORY_CAP:]}
        keep |= {s['id'] for s in book['sessions'] if s['status'] == 'active'}
        book['sessions'] = [s for s in book['sessions'] if s['id'] in keep]


# ---------------------------------------------------------------- views ----

def active_view(book: dict, now=None) -> list[dict]:
    """Live rows for the PC time screen (with countdown + amount so far)."""
    moment = _parse(now or datetime.now().astimezone(), 'Now')
    rows = []
    for session in book['sessions']:
        if session['status'] != 'active':
            continue
        if session['planned_minutes'] is None:
            remaining = None
            expired = False
        else:
            end = _parse(session['started_at'], 'start') + timedelta(minutes=session['planned_minutes'])
            remaining = max(0, int((end - moment).total_seconds() // 60))
            expired = moment >= end
        bill = compute_bill(session['started_at'], moment.isoformat(timespec='seconds'),
                            session['rate'], session['rounding'], session['grace_minutes'])
        rows.append({'id': session['id'], 'pc': session['pc'], 'note': session['note'],
                     'started_at': session['started_at'],
                     'planned_minutes': session['planned_minutes'],
                     'remaining_minutes': remaining, 'expired': expired,
                     'amount_so_far': bill['amount'], 'rate': session['rate']})
    rows.sort(key=lambda r: (not r['expired'], r['pc'].casefold()))
    return rows


def expired_sessions(book: dict, now=None) -> list[dict]:
    return [row for row in active_view(book, now=now) if row['expired']]


def history(book: dict, limit: int = 20) -> list[dict]:
    ended = [s for s in book['sessions'] if s['status'] == 'ended']
    ended.sort(key=lambda s: s.get('ended_at') or '', reverse=True)
    return ended[:max(1, int(limit))]


# ----------------------------------------------------------------- sales ---

def sale_line(session: dict, bill: dict) -> dict:
    """sales_store-compatible receipt line proving the usage."""
    name = f"PC time — {session['pc']} ({bill['billable_minutes']} min @ {session['rate']}/h)"
    if session.get('note'):
        name += f" • {session['note']}"
    return {'name': name[:80], 'qty': 1, 'price': bill['amount']}


def settle_and_submit(book: dict, session_id: str, *, business: str, currency: str,
                      station: str = '', now=None, path=None,
                      reason: str = 'Settled by staff') -> tuple[dict, dict]:
    """End the session, record the sale through the durable outbox, attach the ref.

    The outbox journal is written before the ledger insert, so even if the sales
    database is PIN-locked the charge survives as a pending saved sale and is
    recorded on the next successful retry.
    """
    session, bill = end_session(book, session_id, now=now, reason=reason)
    ended_at = session['ended_at']
    try:
        sales_outbox.submit(session['id'], business, currency, [sale_line(session, bill)],
                            ended_at, station=station, path=path)
    except Exception:
        reactivate_session(book, session_id)
        raise
    attach_sale(book, session_id, session['id'])
    return session, bill
