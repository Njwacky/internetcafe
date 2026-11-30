"""“Paste” buttons for key fields (licence, add-on, AI and Supabase keys).

Keys copied from WhatsApp, e-mail or a web page often carry invisible characters
(zero-width spaces, a byte-order mark, non-breaking spaces) or stray quotes, which
make a valid key look invalid. These helpers read the clipboard and clean that up.
No tkinter import at module level, so the cleaning logic is testable without a display.
"""
from __future__ import annotations

MAX_PASTE_CHARS = 20000
# Zero-width characters, soft hyphen, BOM and the bidi/direction marks WhatsApp and some mail apps
# insert around copied text (U+200E/F, U+202A–E, U+2066–9).
_INVISIBLE = dict.fromkeys(map(ord, '\u200b\u200c\u200d\u2060\ufeff\u00ad\u200e\u200f'
                                    '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'), None)
# Look-alike spaces and line breaks are normalised to plain ones.
_SPACES = {ord(c): ' ' for c in '\u00a0\u2007\u202f\u3000'} | {ord('\u2028'): '\n', ord('\u2029'): '\n'}
_QUOTES = '"\'“”‘’`'


def clean_key_text(text: str, single_line: bool = False) -> str:
    """Strip invisible characters, surrounding quotes and spaces from a pasted key.

    ``single_line`` (API keys, anon keys) also removes every whitespace character,
    because those keys never contain spaces or line breaks.
    """
    text = str(text or '')[:MAX_PASTE_CHARS].translate(_INVISIBLE).translate(_SPACES)
    text = text.replace('\r\n', '\n').replace('\r', '\n').strip()
    while len(text) >= 2 and text[0] in _QUOTES and text[-1] in _QUOTES:
        text = text[1:-1].strip()
    if single_line:
        text = ''.join(text.split())
    return text


def read_clipboard(widget) -> str:
    """Clipboard text, or '' when it is empty or holds something that is not text."""
    try:
        return str(widget.clipboard_get())
    except Exception:          # tkinter.TclError when the clipboard is empty / not text
        return ''


def paste_into_textbox(textbox, single_line: bool = False) -> bool:
    """Replace a CTkTextbox's content with the cleaned clipboard text."""
    text = clean_key_text(read_clipboard(textbox), single_line=single_line)
    if not text:
        _no_text(textbox)
        return False
    textbox.delete('1.0', 'end')
    textbox.insert('1.0', text)
    try:
        textbox.focus_set()
    except Exception:
        pass
    return True


def paste_into_entry(entry, variable=None, single_line: bool = True) -> bool:
    """Replace a CTkEntry's content (or its textvariable) with the cleaned clipboard text."""
    text = clean_key_text(read_clipboard(entry), single_line=single_line)
    if not text:
        _no_text(entry)
        return False
    if variable is not None:
        variable.set(text)
    else:
        entry.delete(0, 'end')
        entry.insert(0, text)
    try:
        entry.focus_set()
        entry.icursor('end')
    except Exception:
        pass
    return True


def _no_text(widget):
    try:
        from tkinter import messagebox
        messagebox.showinfo('Nothing to paste',
                            'The clipboard is empty. Copy the key first (for example press and hold it in '
                            'WhatsApp and choose Copy), then click Paste again.',
                            parent=widget.winfo_toplevel())
    except Exception:
        pass
