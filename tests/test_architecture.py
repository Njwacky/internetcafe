"""Architecture review regression tests.

Covers the five review recommendations without requiring tkinter/customtkinter:

1. Screen controllers — dispatch still covers all 17 screens (bodies staged).
2. Background workers — WorkerPool / BackgroundTasks run off-thread, handle errors.
3. State manager — SessionState is the single source for telemetry + queue.
4. Library internals — ctk_safety no longer patches CustomTkinter private methods.
5. Logging — central logger, record_last_error, no stdout traceback printing.
"""

import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


class WorkerPoolTests(unittest.TestCase):
    def test_run_delivers_result_off_thread(self):
        from workers import WorkerPool

        results = []
        done = threading.Event()

        def _cb(res):
            results.append(res)
            done.set()

        WorkerPool().run(lambda: 42, on_result=_cb)
        self.assertTrue(done.wait(5))
        self.assertEqual(results, [42])

    def test_run_surfaces_exception_as_error_dict(self):
        from workers import WorkerPool

        results = []
        done = threading.Event()

        def _boom():
            raise RuntimeError("kaboom")

        WorkerPool().run(_boom, on_result=lambda r: (results.append(r), done.set()))
        self.assertTrue(done.wait(5))
        self.assertFalse(results[0]["ok"])
        self.assertIn("kaboom", results[0]["error"])

    def test_merge_failed_telemetry_caps_at_5000(self):
        from workers import BackgroundTasks

        counts = {"Home": 4999}
        lock = threading.Lock()
        BackgroundTasks().merge_failed_telemetry({"Home": 10, "PDF tools": 3}, counts, lock)
        self.assertEqual(counts["Home"], 5000)
        self.assertEqual(counts["PDF tools"], 3)

    def test_run_telemetry_flush_calls_on_done(self):
        from unittest import mock

        import workers

        counts = {}
        lock = threading.Lock()
        done = threading.Event()
        # cloud_sync / settings_store are imported lazily inside run_telemetry_flush,
        # so patch them at their source modules.
        with mock.patch(
            "cloud_sync.send_workspace_telemetry", return_value={"ok": True}
        ), mock.patch("settings_store.load_settings", return_value={}):
            workers.BackgroundTasks().run_telemetry_flush(
                {"Home": 1}, "Home", "0.0.0", counts, lock, done.set
            )
            self.assertTrue(done.wait(5))


class SessionStateTests(unittest.TestCase):
    def test_cafe_desk_does_not_shadow_tk_window_state_method(self):
        import ast

        app_src = (REPO / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(app_src)
        cafe_desk = next(node for node in tree.body
                         if isinstance(node, ast.ClassDef) and node.name == "CafeDesk")
        state_writes = [
            node for node in ast.walk(cafe_desk)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr == "state"
            and isinstance(node.ctx, ast.Store)
        ]
        self.assertEqual(state_writes, [], "CafeDesk must not shadow tkinter's state() method")

    def test_increment_snapshot_and_total(self):
        from app_state import SessionState

        state = SessionState()
        self.assertEqual(state.increment("Home"), 1)
        self.assertEqual(state.increment("Home"), 2)
        self.assertEqual(state.increment("PDF tools"), 3)
        self.assertEqual(state.snapshot(), {"Home": 2, "PDF tools": 1})
        self.assertEqual(state.total_queued(), 3)

    def test_shared_objects_stay_in_sync(self):
        import queue

        from app_state import SessionState

        events = queue.Queue()
        counts = {}
        lock = threading.Lock()
        state = SessionState(events, counts, lock)
        state.increment("Home")
        self.assertEqual(counts, {"Home": 1})
        self.assertIs(state.events, events)


class LoggingTests(unittest.TestCase):
    def test_record_last_error_supports_dict_and_object(self):
        from logging_utils import record_last_error

        store = {}
        record_last_error(store, "test", "boom")
        self.assertIn("test: boom", store["_last_gui_error"])

        class Obj:
            pass

        obj = Obj()
        record_last_error(obj, "test", "bang")
        self.assertIn("test: bang", obj._last_gui_error)

    def test_log_exception_never_raises(self):
        from logging_utils import log_exception

        log_exception("test", ValueError("x"))
        log_exception("test")

    def test_app_uses_logger_not_stdout_tracebacks(self):
        app_src = (REPO / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("traceback.print_exc", app_src)
        self.assertNotIn("traceback.print_exception", app_src)
        self.assertIn("logger.exception", app_src)


class CtkSafetyTests(unittest.TestCase):
    def test_install_is_noop_and_returns_false(self):
        from ctk_safety import install_ctk_entry_guard

        self.assertFalse(install_ctk_entry_guard())

    def test_no_library_patch_remains(self):
        src = (REPO / "ctk_safety.py").read_text(encoding="utf-8")
        self.assertNotIn("CTkEntry._textvariable_callback =", src)
        self.assertNotIn("CTkEntry._activate_placeholder =", src)

    def test_safe_destroy_never_raises(self):
        from ctk_safety import safe_destroy

        safe_destroy(None)

        class Fake:
            def winfo_exists(self):
                return True

            def destroy(self):
                raise RuntimeError("already gone")

        safe_destroy(Fake())


class WiringTests(unittest.TestCase):
    def test_telemetry_flush_goes_through_workers(self):
        app_src = (REPO / "app.py").read_text(encoding="utf-8")
        self.assertIn("run_telemetry_flush", app_src)
        self.assertNotIn("threading.Thread(target=_bg", app_src)
        workers_src = (REPO / "workers.py").read_text(encoding="utf-8")
        self.assertIn("cloud_sync.send_workspace_telemetry", workers_src)

    def test_online_templates_uses_worker_pool(self):
        src = (REPO / "online_templates_ui.py").read_text(encoding="utf-8")
        self.assertIn("WorkerPool", src)
        self.assertNotIn("threading.Thread", src)

    def test_screen_dispatch_covers_all_18(self):
        shell_src = (REPO / "ui_shell.py").read_text(encoding="utf-8")
        for name in (
            "Home",
            "Price list",
            "PDF tools",
            "Bluetooth files",
            "Print station",
            "Scan & images",
            "A4 picture sheets",
            "Career documents",
            "Cards & invitations",
            "Forms creator",
            "Receipts",
            "PC time",
            "Sales reports",
            "Price settings",
            "Business settings",
            "AI settings",
            "Projects & recovery",
            "About & contact",
            "Help & privacy",
        ):
            self.assertIn(f"'{name}'", shell_src)

    def test_cafe_desk_composes_the_shell_and_pc_time_mixins(self):
        app_src = (REPO / "app.py").read_text(encoding="utf-8")
        self.assertIn("from app_pctime import PCTimeMixin", app_src)
        self.assertIn("from ui_shell import UIShellMixin", app_src)
        self.assertIn("class CafeDesk(PCTimeMixin, UIShellMixin, ctk.CTk)", app_src)


class UIAuditRegressionTests(unittest.TestCase):
    def test_clear_customer_clears_card_and_form_hooks_before_show(self):
        import ast
        from types import SimpleNamespace
        from unittest.mock import Mock

        src = (REPO / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CafeDesk")
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "clear_customer")
        events_order = []
        ns = dict(
            messagebox=SimpleNamespace(askyesno=lambda *a, **k: True),
            uuid=SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="abc")),
            tempfile=SimpleNamespace(TemporaryDirectory=lambda **k: Mock()),
            cards_renderer=SimpleNamespace(
                CARD_NAMES=["Classic"],
                SHEET_OPTIONS={"Business card": [("10 per page", 10)]},
                default_fields=lambda _k: {"name": ""},
            ),
            forms_renderer=SimpleNamespace(default_form_spec=lambda: {"title": "Form"}),
        )
        exec(compile(ast.Module(body=[method], type_ignores=[]), "app.py", "exec"), ns)

        app = SimpleNamespace(
            busy=False,
            can_clear_receipt=lambda: True,
            values={},
            current="Cards & invitations",
            career_entry_controls={},
            long_fields={},
            delete_recovery_copies=Mock(),
            _set_key_memory=Mock(),
            ai_generation=0,
            staff_unlocked=True,
            update_lock_button=Mock(),
            ocr_editor=None,
            print_station=None,
            remove_session_files=Mock(),
            doc_editor=None,
            status=SimpleNamespace(set=Mock()),
            _sync_cards_hook=lambda: events_order.append("sync_cards"),
            _sync_forms_hook=lambda: events_order.append("sync_forms"),
        )

        def fake_show(name):
            # ui_shell.show() invokes _sync_cards_hook / _sync_forms_hook if still set
            if callable(app._sync_cards_hook):
                app._sync_cards_hook()
            if callable(app._sync_forms_hook):
                app._sync_forms_hook()
            events_order.append(("show", name))

        app.show = fake_show
        ns["clear_customer"](app)
        self.assertIsNone(app._sync_cards_hook)
        self.assertIsNone(app._sync_forms_hook)
        self.assertEqual(events_order, [("show", "Home")])

    def test_pc_time_screen_clears_previous_body_children(self):
        src = (REPO / "app_pctime.py").read_text(encoding="utf-8")
        self.assertIn("safe_destroy(child)", src)

    def test_receipt_screen_destroys_row_widget_not_tuple(self):
        src = (REPO / "app.py").read_text(encoding="utf-8")
        self.assertIn("for lrow,_bill in line_widgets:", src)
        self.assertIn("lrow.destroy()", src)

    def test_clear_label_image_clears_inner_tk_label(self):
        from unittest.mock import Mock
        from app_ui import clear_label_image

        lbl = Mock()
        clear_label_image(lbl, "Empty")
        lbl.configure.assert_called_once_with(image=None, text="Empty")
        lbl._label.configure.assert_called_once_with(image="")

    def test_license_ui_runs_cloud_calls_via_worker_pool(self):
        src = (REPO / "license_ui.py").read_text(encoding="utf-8")
        self.assertIn("WorkerPool", src)
        self.assertIn("_run_ui_async", src)


if __name__ == "__main__":
    unittest.main()
