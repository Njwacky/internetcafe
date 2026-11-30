# Senior review of the print station, phone upload, USB preview and Paste buttons (5 Whys)

Scope: everything built in PRs #62–#64 plus the follow-up commits (About screen links, Paste
buttons). For each finding we kept asking "why?" until we reached a cause we could fix at the
source, instead of patching the symptom. Every fix has a test in `tests/test_print_station.py`
or `tests/test_clipboard_paste.py`.

---

## 1. The whole desk froze while a Word file was being added or a job was printing

- **Symptom:** a customer sends a `.docx` from a phone. The phone page spins for 20–60 s and the
  counter cannot use other tools.
- Why? The upload request waited for LibreOffice to finish.
- Why? `PrintInbox.add_bytes` converted Office files inline, on the caller's thread.
- Why? Conversion was treated as part of accepting the file, not as later work.
- Why? There was no job state for "accepted, but not ready to print yet".
- **Root cause:** a missing job state, `converting`.
- **Fix:** `PrintInbox(background_convert=True)` accepts the file at once with status
  `converting`. A single background worker converts it and counts the pages. The phone gets its
  pickup code straight away. The queue shows "Converting DOCX to PDF…" and shows no Print button
  until the job is ready (`Job.printable`). If staff remove the job while it is converting, the
  folder is wiped again afterwards, so no customer file is left on disk.
- **Same cause, second symptom:** printing went through `app.job`, which marks the whole desk as
  busy for as long as the print takes (up to 15 minutes). Printing now runs on its own worker
  (`PrintStation.submit_print`), one job at a time, and the result comes back through the event
  queue. If a print fails, the job stays in the queue and staff see the reason.
  `close_app` now warns before closing while a print is still being sent to the printer.

## 2. The app paused every 2.5 seconds on some PCs

- Why? `_tick` ran on the Tk thread and called `list_removable_drives()`.
- Why does that block? Asking Windows about a slow or faulty USB stick, or about a card reader with
  no card in it, can take seconds.
- **Root cause:** blocking I/O inside a UI timer.
- **Fix:** a background thread (`cafedesk-usb-watch`) watches for drives and posts only the
  changes to the UI thread. Printer lists and LAN addresses are cached for the same reason
  (enumerating network printers is slow).

## 3. Many phone uploads at once could run the PC out of memory

- Why? Each upload reads up to roughly 150 MB into memory.
- Why could that stack up? `ThreadingHTTPServer` starts a new thread for every request, with no
  limit.
- **Root cause:** no limit on concurrent uploads.
- **Fix:** `MAX_PARALLEL_UPLOADS = 3` with a semaphore. Extra phones get a friendly 503 "Counter
  is busy", and the connection is closed.
- Related: when an upload is rejected early (403/411/413/429/503), part of its body is never read.
  On a reused connection, those leftover bytes would be read as the start of the next request.
  Those responses now set `close_connection` and send `Connection: close`.

## 4. iPhone photos were rejected

- Why? Our sniffing rejects HEIC files.
- Why did iPhones send HEIC? `accept="image/*"` tells Safari that any image format is fine, so it
  sends the original file.
- **Root cause:** the file picker was too permissive.
- **Fix:** list the exact MIME types (`image/jpeg`, `image/png`, …). iOS then converts the photo
  to JPEG automatically. The "change your camera settings" tip was removed because it is no longer
  needed.

## 5. Customers did not know whether a large upload was working

- Why? A plain form post shows nothing until the server replies.
- Why did errors arrive so late? The size and count limits were only checked after the whole file
  had been uploaded over Wi-Fi.
- **Fix:** an XHR upload with a progress bar, plus checks in the browser for the number of files,
  the size of each file and the total size before anything is sent. Errors appear on the same
  page, and error pages have a "← Go back" link. The CSP allows `connect-src 'self'` only.

## 6. "The QR code doesn't work"

- Why? The QR token expired while the poster was still printed or on screen. It was valid for
  20 minutes and rotated every few minutes.
  **Fix:** tokens now last 60 minutes and still rotate.
- Why else? Windows Firewall silently blocks inbound connections the first time.
  **Fix:** a one-click "Allow through firewall" button. It adds a single rule for the
  phone-printing ports that only accepts connections from the local subnet
  (`remoteip=localsubnet`), and Windows asks for permission first.
- Why else? On a PC with Wi-Fi, a cable and a hotspot, the QR code used whichever address came
  first. **Fix:** when there is more than one network, staff can choose which one the QR code uses.
  The Mobile hotspot address (`192.168.137.x`) is labelled.

## 7. "Showing the newest files only" on a full USB stick wasn't true

- Why? The scan stopped after the first 400 files it found and only then sorted them by date.
- **Root cause:** the cap was applied in walk order, not by date.
- **Fix:** a bounded min-heap keeps the 400 newest files, with a hard limit on entries visited and
  the existing time limit. A "Browse a folder…" button handles external hard drives that Windows
  reports as fixed drives. The list is cleared when the drive being shown is unplugged.

## 8. Files stored under the customer's own extension

- Why does it matter? The stored file was named after the customer's extension (`photo.exe`),
  even though the content had been checked and found to be an image.
- **Fix:** the extension is kept only if it is valid for the detected content (LibreOffice needs
  `.docx` and similar). Otherwise the file gets `.pdf`, `.img` or `.bin`.

## 9. Sumatra print settings

- `collate` is not one of SumatraPDF's documented `-print-settings` options. Unknown words risk
  having the whole setting string ignored, which would mean wrong copies, colour or duplex.
  It was removed. A test now allows only documented settings.

## 10. Pasted keys rejected as "invalid"

- Why? Text copied from WhatsApp or e-mail can carry invisible direction marks (U+200E/F,
  U+202A–E, U+2066–9), narrow no-break spaces and Unicode line separators.
- **Fix:** `clean_key_text` now removes or normalises these as well.

---

### Verified
- `python .github/run_tests.py`: 435 OK (18 skipped). `npm test`: 53/53.
- `pyflakes` reports no new warnings in any file touched.
