# Print from phone or USB — research and build plan for Café Desk

_Research date: 30 November 2026. Nothing in the app has been changed yet; this is the plan._

## 1. The goal

A customer walks in and gets their file printed with as little help as possible, from one of these:

| Source | What the customer does |
|---|---|
| **Phone (Wi-Fi)** | Scans a QR code on the counter screen, picks the file in their browser, taps Send. |
| **Phone (native Print button)** | Taps Share → Print on their phone and picks "Café Desk Printer". |
| **USB flash drive** | Plugs it in. Café Desk opens a "Files on USB" list automatically. |
| **Bluetooth** | Already in Café Desk (`bluetooth_access.py` opens Windows' receive wizard). |
| **Before arriving (optional)** | Uploads from home and gets a pickup code. |

Every source feeds **one Print Inbox**. Staff (or the customer, if self-service is on) previews the job, picks colour or B&W, copies, duplex and pages. Café Desk counts the pages, adds the price to the receipt, prints, then deletes the file.

## 2. What other systems do (research)

| Product / project | How files arrive | How the job is released | Takeaway for Café Desk |
|---|---|---|---|
| **pitshop-printstation** (open source, Windows) | The laptop runs its own Wi-Fi hotspot and a local website. Phones scan a QR code, upload, choose options per file and get a PIN. | Staff type the PIN on the counter screen. The counter page only answers the laptop itself. | Almost exactly the model we want. Works with **no internet**. https://github.com/SIBI-thinker/pitshop-printstation |
| **JetPrint** (open source) | Phone uploads to a **cloud relay**, which pushes the job to the kiosk over a WebSocket. | 6-digit OTP after UPI payment. Files deleted after 48 h. | Good model for "send before you arrive" with Supabase. https://github.com/dharantej1/JetPrint |
| **printfsktm** (open source) | Rotating QR code (every 6 s) and a session token. Upload, then print. | Prints at once. Uses **SumatraPDF** to print and **LibreOffice** to convert Office files. | Rotating QR stops people printing from home on your account. https://github.com/hzqfarhan/printfsktm |
| **PaperCut Web Print / Mobility Print** (universities) | Web upload (PDF/images), or a native print queue on the phone. | Held in a queue and released at a release station. | "Hold, then release" is the industry norm. Web print usually means limited options. |
| **Commercial kiosks** (Printzy, Snaprint, PITH) | QR → phone browser → upload → pay → pickup code. | Code typed on the kiosk. Files deleted after printing. | No app, no account, auto-delete. Customers now expect this. |

## 3. Recommended design for Café Desk

```
 Phone browser ──(café Wi-Fi / Windows hotspot)──► Café Desk mini web server ─┐
 Phone "Print" button ──(AirPrint/Mopria, phase 2)──► IPP bridge ─────────────┤
 USB drive ──(auto-detect)──► "Files on USB" picker ──────────────────────────┼──► PRINT INBOX (held jobs)
 Bluetooth ──(existing Windows wizard)──► received folder ────────────────────┤        │
 Supabase upload (phase 3) ──► pickup code ───────────────────────────────────┘        ▼
                                                     Preview → options → price on receipt → PRINT → delete file
```

### 3.1 Print engine (needed by every source)

The app already ships **pypdfium2**, **Pillow**, **pypdf** and **pywin32**, so printing needs no new heavy dependency.

1. **PDF:** render each chosen page with pypdfium2 at the printer's DPI. Draw it on a Windows printer DC (`win32ui.CreateDC().CreatePrinterDC(name)`, `StartDoc/StartPage`, `ImageWin.Dib(img).draw(...)`), scaled to fit the printable area.
2. **Images (JPG/PNG/HEIC→JPG):** same path through Pillow.
3. **Settings:** set the printer's `DEVMODE` before printing: `Copies`, `Color` (1 = colour, 2 = mono), `Duplex` (1/2/3), `PaperSize`, `Orientation`. Use `win32print.OpenPrinter / GetPrinter(level 2) / DocumentProperties`.
4. **Fallback engine (optional):** bundle **SumatraPDF** and call
   `SumatraPDF.exe -print-to "<printer>" -print-settings "1-3,5,2x,monochrome,duplexlong,fit,paper=A4" -silent file.pdf`.
   Its exit code says what went wrong (0 OK, 2 can't open, 4 no printer, 5 driver failed). Sumatra is GPLv3, so ship it as a separate .exe with its licence file.
5. **Word / Excel / PowerPoint:** if LibreOffice is installed, run `soffice --headless --convert-to pdf --outdir <tmp> file.docx` and print the PDF. If it isn't, ask the customer for a PDF, or open the file in Word for staff.
6. **Never** use `ShellExecute(..., "print")`. It runs whatever app is registered for the file type, gives no control over settings, and can run unexpected programs.
7. **Pricing:** page count (pypdf) × chosen pages × copies × price. Use new price-list rows "Print B&W per page" and "Print colour per page", then add the line to the existing receipt and sales history.

### 3.2 Phone upload over Wi-Fi (phase 1: biggest win)

- **Server:** a small `ThreadingHTTPServer` inside Café Desk on port 8765 (or 80), bound to `0.0.0.0`. It serves one mobile-friendly HTML page.
- **QR code:** the counter screen shows `http://<PC LAN IP>:8765/u/<token>`. The token is random and **rotates** every 60 s, or after each scan, so only people physically in the shop can send. Make the QR with `segno` (pure Python, tiny).
- **The customer's page** shows: name (optional), file picker (PDF, JPG, PNG, DOCX…), colour/B&W, copies and pages. The price preview is calculated on the PC. Then **Send**, and the customer gets a **4–6 digit pickup code**.
- **The counter** shows a "📱 New phone job — code 4821" toast. Staff open it, check the preview and press **Print**. The receipt line is added automatically.
- **Networking:**
  - The phone and PC must be on the **same network**, and the router must not use "client/AP isolation" or a "guest network".
  - If the café has no router Wi-Fi, Café Desk can turn on the **Windows Mobile Hotspot** (PowerShell `NetworkOperatorTetheringManager.StartTetheringAsync()`). The PC is then usually `192.168.137.1`. This works without internet on many PCs, but not on all adapters, so give a manual "open Settings → Mobile hotspot" fallback.
  - The first run triggers a Windows Firewall prompt. Allow on **Private** networks only.
- **Don't use a captive-portal pop-up for uploads.** The iPhone captive mini-browser is restricted: limited JavaScript, no cookies, no downloads. pitshop-printstation hands over to Safari/Chrome for this reason. Show "Open in Safari/Chrome" plus the plain address under the QR.
- **Security rules:**
  - Accept connections from private IP ranges only (192.168.x, 10.x, 172.16–31.x).
  - Size limit of 25–30 MB per file. Accept only the allow-listed extensions, **and** check magic bytes (`%PDF`, JPEG/PNG headers, DOCX zip).
  - Never execute or open uploads with the shell.
  - The counter/admin pages answer **only `127.0.0.1`**, so phones can't see other people's jobs.
  - Rate-limit uploads per IP. Cap at around 10 open jobs.

### 3.3 USB flash drive (phase 1)

- **Detect:** every 2 s on a background thread, compare `GetLogicalDrives()` with `GetDriveType() == DRIVE_REMOVABLE` (ctypes or pywin32). This avoids hooking Tk's window procedure. A `WM_DEVICECHANGE` / `DBT_DEVICEARRIVAL` listener in a hidden window is the event-driven alternative.
- **On insert:** show a "USB detected (E:) — Show printable files?" banner. Never auto-open or auto-run anything.
- **Picker:** walk the drive, 3 folders deep, with a time limit. List only printable types and show thumbnails (the app already renders PDF thumbnails). Skip `.exe/.lnk/.bat/.js/.vbs`. Hidden files stay hidden.
- **Copy first:** copy the chosen file into the Print Inbox temp folder, then print from the copy. The customer can pull the USB out safely.
- **Optional virus check:** run `MpCmdRun.exe -Scan -ScanType 3 -File "<copied file>" -DisableRemediation`. Exit code 0 means clean, 2 means a threat or scan error. Show "⚠ Windows Defender flagged this file". Treat it as best-effort: it is slower, and some locked-down PCs block it.
- **Offer "Safely remove"** (or tell staff to use the tray icon) after printing.

### 3.4 Native phone "Print" button: AirPrint / Mopria (phase 2)

Phones print with the IPP Everywhere standard, called AirPrint on iPhone and Mopria/Default Print Service on Android. They find printers by mDNS/Bonjour on the same Wi-Fi.

Café Desk can **advertise itself as a printer**: a small IPP server on TCP 631 plus a `zeroconf` mDNS announcement (`_ipp._tcp` + `_universal._sub._ipp._tcp`). Received jobs are **held in the Print Inbox** instead of printed straight away, so the café still charges first. Open-source Python bridges exist (Windows-AirPrint-Bridge) to learn from. This is more complex: iOS needs strict attributes, Android needs PWG-raster, and the firewall must allow UDP 5353 and TCP 631. Do it after phase 1 works.

### 3.5 Remote "send before you arrive" (phase 3, optional)

- **Supabase Storage** (Café Desk already uses Supabase): a public upload page on the website stores the file in a private bucket under a random job ID and shows a pickup code. Café Desk downloads the job when the code is typed, then **deletes it from storage**. Use a short expiry (e.g. 24 h) plus a scheduled purge.
- **WhatsApp:** most SA customers already WhatsApp files to cafés. Two options:
  - **Simple:** a "Watch folder" setting in Café Desk pointed at the WhatsApp Desktop download folder. New PDFs/images appear in the Print Inbox.
  - **Full:** the WhatsApp Business Cloud API. Webhooks deliver document messages, and Café Desk downloads the media. This needs a Meta business account and verified number, has per-conversation costs, and needs a server endpoint (a Supabase Edge Function).
- **Email-to-print:** poll a dedicated inbox (IMAP) for attachments. Simple, but spam needs filtering.

## 4. Privacy (POPIA)

Customer prints are often ID copies, bank statements and CVs. POPIA section 14 says personal information must not be kept longer than needed.

- Delete inbox files **immediately after printing**, and purge anything unprinted after a short time (e.g. 2 h, set in Settings).
- Don't log file names or contents to telemetry. This matches the app's existing privacy promise.
- Clear the inbox on **Next customer** and on app exit.

## 5. Suggested build order

| Phase | Work | New dependencies | Effort |
|---|---|---|---|
| **1a** | Print engine: printer list, settings, PDF/image printing, page counting, price → receipt | none (pywin32, pypdfium2, Pillow, pypdf already present) | M |
| **1b** | USB detect + printable-file picker + copy-to-inbox | none | S |
| **1c** | Phone upload: local web server, rotating QR, pickup codes, Print Inbox screen | `segno` (QR) | M |
| 1d | Optional: Windows hotspot toggle, Defender scan, LibreOffice/Sumatra detection | optional bundled SumatraPDF | S |
| **2** | AirPrint/Mopria IPP bridge with held jobs | `zeroconf` | L |
| **3** | Supabase "send before you arrive", WhatsApp folder watch, email-to-print | none / Supabase Storage | M |

## 6. Sources

- pitshop-printstation (Windows hotspot + local site + PIN): https://github.com/SIBI-thinker/pitshop-printstation
- JetPrint (cloud relay + OTP + spooler): https://github.com/dharantej1/JetPrint
- printfsktm (rotating QR, SumatraPDF, LibreOffice): https://github.com/hzqfarhan/printfsktm
- SumatraPDF command-line printing: https://www.sumatrapdfreader.org/docs/Command-line-arguments
- pywin32 printer DC + DEVMODE examples: https://blog.mbedded.ninja/electronics/tools/label-printers/
- `printto` verb / ShellExecute limits: https://stackoverflow.com/questions/2878616
- USB detection (WM_DEVICECHANGE): https://abdus.dev/posts/python-monitor-usb/ · GetDriveType: https://stackoverflow.com/questions/4273252
- Windows Mobile Hotspot via PowerShell: https://superuser.com/questions/1833872
- Captive-portal mini-browser limits: https://www.purple.ai/en-gb/guides/custom-captive-portal-html-css-guide
- AirPrint/Mopria (IPP Everywhere) overview: https://printersupport.io/guides/print-from-phone · Windows AirPrint bridge: https://github.com/7gtz/Windows-AirPrint-Bridge
- LibreOffice headless conversion: https://www.converterer.com/blog/libreoffice-headless/
- Defender MpCmdRun: https://learn.microsoft.com/en-us/defender-endpoint/command-line-arguments-microsoft-defender-antivirus
- PaperCut web print / release station: https://discover.trinitydc.edu/it/papercut-personal-device/
- POPIA retention (s14): https://www.paperop.com/resources/document-retention-periods-south-africa/

---

## Implementation status (phase 1, built)

| Piece | File | Notes |
|---|---|---|
| Print engine | `print_engine.py` | Checks file content (magic bytes), page ranges, per-page quotes. Windows: SumatraPDF if installed, otherwise the built-in pypdfium2/Pillow → GDI printer DC with DEVMODE (colour, duplex, paper). Non-Windows: CUPS `lp`. LibreOffice converts Office files to PDF. Never uses `ShellExecute`. |
| Print Inbox | `print_inbox.py` | Held jobs with 4-digit pickup codes, kept in a private temp folder. Deleted after printing or removal, auto-purged after the retention time (default 2 h), and wiped on exit. "Next customer" removes USB/PC jobs; phone jobs keep their codes until printed or expired. |
| Phone upload | `phone_upload.py` | `ThreadingHTTPServer` on 0.0.0.0:8765 (or the next free port). QR code via ReportLab's encoder, with a token that rotates every 2 min and is valid for 20 min. LAN addresses only, 60 MB per upload, 30 MB per file, 10 files, rate limit, strict CSP. Phones can only upload; there are no counter or download routes. |
| USB | `usb_drives.py` | Polls removable drive letters every 2.5 s. Lists PDF/picture/Office files up to 4 folders deep and skips hidden/system files. Chosen files are copied into the inbox. Optional Microsoft Defender scan (`MpCmdRun -DisableRemediation`). |
| UI | `print_ui.py` + `app.py` | New sidebar screen **Print station**. It has the queue with pickup-code search, phone QR plus a full-screen customer poster, a USB picker, "add from this PC", print rates/defaults, and a print dialog with preview, printer, copies, colour, sides, pages, paper and a live price. The nav label shows the number of waiting jobs. |
| Pricing | `settings_store.print_price_links` | `{'bw': name, 'colour': name}` linked to price-list services. After a successful print, `add_receipt_line()` appends pages × copies at the linked rate to Receipts. |
| Telemetry | — | "Print station" is intentionally **not** in `ALLOWED_TELEMETRY_SCREENS`, so no Supabase migration is needed. |
| Build | `packaging/build-windows.bat`, `build-usb.yml` | Added `--hidden-import win32print/win32gui/win32con/print_ui`. |
| Tests | `tests/test_print_station.py` | 30 tests covering the engine, inbox, live HTTP server, QR, tokens, rate limit, USB scan, settings and receipt wiring. |

Not yet done (phase 2+): AirPrint/IPP bridge, cloud upload outside the shop Wi-Fi, WhatsApp/e-mail intake, and bundling SumatraPDF in the installer.
