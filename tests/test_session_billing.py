"""Regression coverage for timed PC billing and the sealed session book (P0 #1).

Covers the billing math (grace, rounding, prepaid conversion), the session
lifecycle (start/extend/end/reactivate/attach), the durable charge path
(`settle_and_submit` reactivates when the outbox rejects the sale), and the
sealed-book load states — including the startup-crash regression where a
tampered/foreign `pc-sessions.json` raised out of `load_book`.
"""
from datetime import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_crypto
import session_billing
import settings_store
import sales_store


def dt(text):
    return datetime.fromisoformat(text)


class ComputeBillTests(unittest.TestCase):
    def test_minute_rounding_bills_whole_elapsed_minutes(self):
        bill = session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                            '2026-12-02T10:01:30+02:00',
                                            '20.00', 'minute', 0)
        self.assertEqual(bill['billable_minutes'], 2)  # ceil
        self.assertEqual(bill['amount'], '0.67')       # 2/60 * 20

    def test_grace_period_is_free_at_the_start(self):
        bill = session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                            '2026-12-02T10:04:00+02:00',
                                            '20.00', 'minute', 5)
        self.assertEqual(bill['billable_minutes'], 0)
        self.assertEqual(bill['amount'], '0.00')

    def test_15min_and_hour_rounding_round_up(self):
        fifteen = session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                               '2026-12-02T10:16:00+02:00',
                                               '30.00', '15min', 0)
        self.assertEqual(fifteen['billable_minutes'], 30)
        self.assertEqual(fifteen['amount'], '15.00')
        hourly = session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                              '2026-12-02T11:01:00+02:00',
                                              '20.00', 'hour', 0)
        self.assertEqual(hourly['billable_minutes'], 120)
        self.assertEqual(hourly['amount'], '40.00')

    def test_end_before_start_clamps_to_zero(self):
        bill = session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                            '2026-12-02T09:00:00+02:00',
                                            '20.00', 'minute', 0)
        self.assertEqual(bill['billable_minutes'], 0)

    def test_bad_rate_or_rounding_raises(self):
        with self.assertRaises(session_billing.BillingError):
            session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                         '2026-12-02T11:00:00+02:00',
                                         'abc', 'minute', 0)
        with self.assertRaises(session_billing.BillingError):
            session_billing.compute_bill('2026-12-02T10:00:00+02:00',
                                         '2026-12-02T11:00:00+02:00',
                                         '20.00', 'weekly', 0)


class PrepaidTests(unittest.TestCase):
    def test_prepaid_converts_to_minutes_rounding_up(self):
        # R10 at R20/hour = 30 minutes exactly.
        self.assertEqual(session_billing.minutes_from_prepaid('10', '20.00'), 30)
        # R11 at R20/hour = 33 minutes → ceil to 33.
        self.assertEqual(session_billing.minutes_from_prepaid('11', '20.00'), 33)

    def test_prepaid_rejects_nonsense(self):
        for amount, rate in (('free', '20.00'), ('10', '0'), ('10', 'abc'), ('0', '20.00')):
            with self.assertRaises(session_billing.BillingError):
                session_billing.minutes_from_prepaid(amount, rate)


class SessionLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.book = session_billing.fresh_book()

    def test_start_rejects_duplicate_running_pc(self):
        session_billing.start_session(self.book, 'PC 1', planned_minutes=30,
                                      now=dt('2026-12-02T10:00:00+02:00'))
        with self.assertRaises(session_billing.BillingError):
            session_billing.start_session(self.book, 'pc 1', planned_minutes=30,
                                          now=dt('2026-12-02T10:05:00+02:00'))

    def test_start_validates_pc_name_and_length(self):
        with self.assertRaises(session_billing.BillingError):
            session_billing.start_session(self.book, '   ', planned_minutes=30)
        with self.assertRaises(session_billing.BillingError):
            session_billing.start_session(self.book, 'x' * 25, planned_minutes=30)
        with self.assertRaises(session_billing.BillingError):
            session_billing.start_session(self.book, 'PC 1', planned_minutes=0)
        with self.assertRaises(session_billing.BillingError):
            session_billing.start_session(self.book, 'PC 1', planned_minutes=24 * 60 + 1)

    def test_extend_caps_at_24_hours_and_rejects_open_ended(self):
        session = session_billing.start_session(self.book, 'PC 1', planned_minutes=30,
                                                now=dt('2026-12-02T10:00:00+02:00'))
        session_billing.extend_session(self.book, session['id'], 15)
        self.assertEqual(session['planned_minutes'], 45)
        session['planned_minutes'] = 24 * 60
        with self.assertRaises(session_billing.BillingError):
            session_billing.extend_session(self.book, session['id'], 15)
        open_session = session_billing.start_session(self.book, 'PC 2',
                                                     now=dt('2026-12-02T10:00:00+02:00'))
        with self.assertRaises(session_billing.BillingError):
            session_billing.extend_session(self.book, open_session['id'], 15)

    def test_end_then_reactivate_then_end_again(self):
        session = session_billing.start_session(self.book, 'PC 1', planned_minutes=30,
                                                rate='30.00', rounding='15min',
                                                grace_minutes=0,
                                                now=dt('2026-12-02T10:00:00+02:00'))
        ended, bill = session_billing.end_session(
            self.book, session['id'], now=dt('2026-12-02T10:20:00+02:00'))
        self.assertEqual(ended['status'], 'ended')
        self.assertEqual(bill['billable_minutes'], 30)
        self.assertEqual(bill['amount'], '15.00')
        with self.assertRaises(session_billing.BillingError):
            session_billing.end_session(self.book, session['id'])
        session_billing.reactivate_session(self.book, session['id'])
        self.assertEqual(session['status'], 'active')
        self.assertIsNone(session['ended_at'])
        # Ending again recomputes from the original start — usage never double-counts.
        _, bill2 = session_billing.end_session(self.book, session['id'],
                                               now=dt('2026-12-02T10:20:00+02:00'))
        self.assertEqual(bill2['amount'], '15.00')

    def test_active_view_marks_expiry_and_amount(self):
        session = session_billing.start_session(self.book, 'PC 1', planned_minutes=30,
                                                rate='20.00', grace_minutes=0,
                                                now=dt('2026-12-02T10:00:00+02:00'))
        before = session_billing.active_view(
            self.book, now=dt('2026-12-02T10:10:00+02:00'))[0]
        self.assertFalse(before['expired'])
        self.assertEqual(before['remaining_minutes'], 20)
        after = session_billing.expired_sessions(
            self.book, now=dt('2026-12-02T10:31:00+02:00'))[0]
        self.assertTrue(after['expired'])
        self.assertEqual(after['id'], session['id'])
        self.assertEqual(after['amount_so_far'], '10.33')  # 31 min * 20/60


class SettleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(local_crypto.forget_pins)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('settings_store.settings_path',
              return_value=self.root / 'config' / 'settings.json').start()
        self.book = session_billing.fresh_book()

    def test_settle_records_sale_and_attaches_reference(self):
        session = session_billing.start_session(self.book, 'PC 7', planned_minutes=10,
                                                rate='30.00', grace_minutes=0,
                                                now=dt('2026-12-02T10:00:00+02:00'))
        settled, bill = session_billing.settle_and_submit(
            self.book, session['id'], business='Shop', currency='R',
            now=dt('2026-12-02T10:10:00+02:00'))
        self.assertEqual(settled['status'], 'ended')
        self.assertEqual(settled['sale_id'], session['id'])
        rows = sales_store.export_sales_records(path=self.root / 'config' / 'sales.sqlite3')
        self.assertEqual(len(rows), 1)
        names = [item['name'] for item in rows[0]['items']]
        self.assertTrue(names[0].startswith('PC time — PC 7'))
        self.assertEqual(rows[0]['total_cents'], int(bill['amount_cents']))

    def test_failed_charge_reactivates_the_timer(self):
        session = session_billing.start_session(self.book, 'PC 7', planned_minutes=10,
                                                now=dt('2026-12-02T10:00:00+02:00'))
        with patch('sales_outbox.submit', side_effect=OSError('ledger offline')):
            with self.assertRaises(OSError):
                session_billing.settle_and_submit(
                    self.book, session['id'], business='Shop', currency='R',
                    now=dt('2026-12-02T10:10:00+02:00'))
        # The customer's usage must survive the failure: still active, no sale ref.
        self.assertEqual(session['status'], 'active')
        self.assertIsNone(session['sale_id'])
        self.assertEqual(len(session_billing.active_view(self.book)), 1)


class SealedBookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(local_crypto.forget_pins)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch('settings_store.settings_path',
              return_value=self.root / 'config' / 'settings.json').start()

    def test_missing_file_is_a_fresh_unlocked_book(self):
        book, warn, locked = session_billing.load_book()
        self.assertIsNone(warn)
        self.assertFalse(locked)
        self.assertEqual(book['sessions'], [])

    def test_save_then_load_round_trip(self):
        book = session_billing.fresh_book()
        session_billing.start_session(book, 'PC 1', planned_minutes=15)
        session_billing.save_book(book)
        loaded, warn, locked = session_billing.load_book()
        self.assertIsNone(warn)
        self.assertFalse(locked)
        self.assertEqual(loaded['sessions'][0]['pc'], 'PC 1')
        # Sealed at rest — the raw file must not contain the PC name.
        raw = session_billing.book_path().read_bytes()
        self.assertTrue(local_crypto.is_sealed(raw))
        self.assertNotIn(b'PC 1', raw)

    def test_pin_locked_book_reports_locked_and_never_raises(self):
        book = session_billing.fresh_book()
        session_billing.start_session(book, 'PC 1', planned_minutes=15)
        local_crypto.note_unlocked('123456')
        session_billing.save_book(book)          # sensitive → PIN-wrapped
        local_crypto.forget_pins()               # next app launch, PIN not entered
        loaded, warn, locked = session_billing.load_book()
        self.assertTrue(locked)
        self.assertIn('PIN', warn)
        self.assertEqual(loaded['sessions'], [])  # placeholder must never be the real book

    def test_tampered_book_does_not_crash_startup(self):
        # Regression: SealedError (authentication failure) used to escape
        # load_book and crash the app during __init__.
        book = session_billing.fresh_book()
        session_billing.start_session(book, 'PC 1', planned_minutes=15)
        session_billing.save_book(book)
        path = session_billing.book_path()
        blob = bytearray(path.read_bytes())
        blob[-2] = ord('A') if blob[-2] != ord('A') else ord('B')
        path.write_bytes(bytes(blob))
        loaded, warn, locked = session_billing.load_book()  # must not raise
        self.assertFalse(locked)                 # damaged content → usable fresh book
        self.assertIsNotNone(warn)
        self.assertEqual(loaded['sessions'], [])

    def test_foreign_book_does_not_crash_startup(self):
        # Sealed on another machine (its keyfile lives elsewhere): must degrade
        # to a fresh book with a warning, not raise ForeignSealedError.
        other = self.root / 'other-machine'
        payload = json.dumps(session_billing.fresh_book()).encode('utf-8')
        with patch.object(local_crypto, '_dpapi_available', return_value=False): blob = local_crypto.seal_bytes(payload, base_dir=other, sensitive=False)
        path = session_billing.book_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        loaded, warn, locked = session_billing.load_book()  # must not raise
        self.assertFalse(locked)
        self.assertIsNotNone(warn)
        self.assertEqual(loaded['sessions'], [])

    def test_billing_config_reads_saved_settings(self):
        session_billing.billing_config()  # ensures defaults exist
        settings_store.save_pc_billing(False, '35.50', '15min', '9')
        cfg = session_billing.billing_config()
        self.assertFalse(cfg['enabled'])
        self.assertEqual(cfg['rate_per_hour'], '35.50')
        self.assertEqual(cfg['rounding'], '15min')
        self.assertEqual(cfg['grace_minutes'], 9)

    def test_default_config_includes_stations_and_main_flag(self):
        cfg = session_billing.default_config()
        self.assertEqual(cfg['stations'], [])
        self.assertFalse(cfg['owner_main_pc'])

    def test_startable_stations_skips_owner_pc(self):
        cfg = {'stations': [{'name': 'Desk 1', 'owner': False},
                            {'name': 'Owner PC', 'owner': True},
                            {'name': '   ', 'owner': False}]}
        self.assertEqual(session_billing.startable_stations(cfg), ['Desk 1'])

    def test_guard_blocks_owner_main_computer(self):
        with self.assertRaises(session_billing.BillingError):
            session_billing.guard_station('Desk 1', {'owner_main_pc': True, 'stations': []})

    def test_guard_requires_listed_station_when_stations_exist(self):
        cfg = {'owner_main_pc': False,
               'stations': [{'name': 'Desk 1', 'owner': False},
                            {'name': 'Owner PC', 'owner': True}]}
        session_billing.guard_station('Desk 1', cfg)           # listed + timed: allowed
        with self.assertRaises(session_billing.BillingError):
            session_billing.guard_station('Owner PC', cfg)     # owner flagged: refused
        with self.assertRaises(session_billing.BillingError):
            session_billing.guard_station('Typo Desk', cfg)    # not in the list: refused

    def test_guard_allows_free_text_when_no_stations_configured(self):
        session_billing.guard_station('PC 9', {'owner_main_pc': False, 'stations': []})
        with self.assertRaises(session_billing.BillingError):
            session_billing.guard_station('   ', {'owner_main_pc': False, 'stations': []})

    def test_save_pc_stations_then_billing_preserves_both(self):
        settings_store.save_pc_stations([{'name': 'Desk 1', 'owner': False},
                                         {'name': 'Owner PC', 'owner': True}], True)
        # Editing billing fields must not wipe the station list or main flag.
        settings_store.save_pc_billing(True, '25.00', 'hour', '3')
        cfg = session_billing.billing_config()
        self.assertTrue(cfg['owner_main_pc'])
        self.assertEqual(cfg['stations'], [{'name': 'Desk 1', 'owner': False},
                                           {'name': 'Owner PC', 'owner': True}])
        self.assertEqual(cfg['rate_per_hour'], '25.00')
        # Saving stations must not wipe billing fields.
        settings_store.save_pc_stations([{'name': 'Desk 2', 'owner': False}], False)
        cfg = session_billing.billing_config()
        self.assertFalse(cfg['owner_main_pc'])
        self.assertEqual(cfg['stations'], [{'name': 'Desk 2', 'owner': False}])
        self.assertEqual(cfg['rate_per_hour'], '25.00')


if __name__ == '__main__':
    unittest.main()
