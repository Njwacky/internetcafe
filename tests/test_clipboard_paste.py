"""Paste buttons for key fields: clipboard cleaning and widget wiring."""
import unittest
from pathlib import Path
from unittest import mock

import clipboard_paste

REPO = Path(__file__).resolve().parents[1]


class FakeTextbox:
    def __init__(self, clip):
        self.clip, self.text = clip, 'old'

    def clipboard_get(self):
        if isinstance(self.clip, Exception):
            raise self.clip
        return self.clip

    def delete(self, *a): self.text = ''
    def insert(self, index, text): self.text = text
    def focus_set(self): pass
    def icursor(self, *a): pass
    def winfo_toplevel(self): return None


class FakeVar:
    value = ''
    def set(self, v): self.value = v


class CleanKeyTests(unittest.TestCase):
    def test_strips_invisible_characters_quotes_and_spaces(self):
        self.assertEqual(clipboard_paste.clean_key_text('\ufeff  “CDLIC1.abc\u200b.def”  \n'), 'CDLIC1.abc.def')
        self.assertEqual(clipboard_paste.clean_key_text("'sk-or-v1-123'"), 'sk-or-v1-123')
        self.assertEqual(clipboard_paste.clean_key_text('line1\r\nline2'), 'line1\nline2')

    def test_strips_whatsapp_direction_marks_and_lookalike_spaces(self):
        raw = '\u200eCAFE-1234\u202fABCD\u2028EFGH\u2069\u200f'
        self.assertEqual(clipboard_paste.clean_key_text(raw), 'CAFE-1234 ABCD\nEFGH')
        self.assertEqual(clipboard_paste.clean_key_text('\u202a sk-abc\u3000def \u202c', single_line=True), 'sk-abcdef')

    def test_single_line_removes_all_whitespace(self):
        self.assertEqual(clipboard_paste.clean_key_text(' AIza Sy\u00a0Abc\n123 ', single_line=True), 'AIzaSyAbc123')

    def test_length_is_capped(self):
        self.assertEqual(len(clipboard_paste.clean_key_text('x' * 50000)), clipboard_paste.MAX_PASTE_CHARS)


class PasteWidgetTests(unittest.TestCase):
    def test_textbox_paste_replaces_content(self):
        box = FakeTextbox('  CDADD1.key  ')
        self.assertTrue(clipboard_paste.paste_into_textbox(box))
        self.assertEqual(box.text, 'CDADD1.key')

    def test_entry_paste_sets_variable(self):
        entry, var = FakeTextbox('sk-abc 123\n'), FakeVar()
        self.assertTrue(clipboard_paste.paste_into_entry(entry, variable=var))
        self.assertEqual(var.value, 'sk-abc123')
        self.assertEqual(entry.text, 'old')

    def test_empty_clipboard_keeps_existing_text(self):
        for clip in ('', '   ', RuntimeError('CLIPBOARD selection doesn\'t exist')):
            box = FakeTextbox(clip)
            with mock.patch.object(clipboard_paste, '_no_text') as told:
                self.assertFalse(clipboard_paste.paste_into_textbox(box))
            told.assert_called_once()
            self.assertEqual(box.text, 'old')

    def test_every_key_field_has_a_paste_button(self):
        lic = (REPO / 'license_ui.py').read_text(encoding='utf-8')
        self.assertEqual(lic.count('clipboard_paste.paste_into_textbox('), 3)   # activate, renew, add-on
        app = (REPO / 'app.py').read_text(encoding='utf-8')
        self.assertIn("clipboard_paste.paste_into_entry(key_entry,variable=self.key)", app)   # AI key
        self.assertIn("clipboard_paste.paste_into_entry(sb_key_in)", app)                     # Supabase anon key


if __name__ == '__main__':
    unittest.main()
