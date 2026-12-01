# Café Desk — Review Collection (2026-12-01)

Two independent reviews of Café Desk v0.8.6, reviewed 1 December 2026, kept together for future reference:

1. **Detailed Technical & Production Readiness Review** — a structured, qualitative assessment of the app's strengths, critical security issues, operational gaps, testing programme and recommended roadmap.
2. **Full No-Holds-Barred Audit** (`docs/full-audit-2026-12-01.md`) — a file-by-file read of the whole repository, web benchmarking against internet-café software conventions, green flags, red flags and scores.

> Both are qualitative assessments, not formal security certification or independent production testing.

---

# Review 1 — Café Desk: Detailed Technical & Production Readiness Review

**Repository:** https://github.com/Njwacky/internetcafe
**Project version reviewed:** 0.8.6
**Review date:** 1 December 2026

## 1. Executive summary

Café Desk has developed into a substantial desktop application with a clear opportunity in the document-service market.

Its strongest direction is serving businesses such as:

- Internet cafés offering document services.
- Printing and photocopy shops.
- Typing and CV-service centres.
- Small business service centres.
- Shops offering scanning, document preparation and printing.

The application already provides useful functionality, including document creation, PDF tools, scanning, OCR, phone-to-print, USB-to-print and sales tracking.

However, there is an important distinction between a document-service platform and a traditional internet-café management system. Café Desk is currently much closer to the former.

**Overall assessment:**

- Document-service platform: **7.5/10**.
- Traditional internet-café management system: **3/10**.
- Production readiness: **promising foundation, but further security and operational verification is required**.

These ratings are qualitative assessments, not formal security certification or independent production testing.

## 2. Existing strengths

### A. Product functionality

The application already covers several useful customer-service workflows:

- CV and cover-letter creation.
- PDF merging, splitting, extracting and unlocking.
- Document scanning and OCR.
- Business cards and invitation cards.
- Forms and A4 picture sheets.
- Phone-to-print functionality.
- USB-to-print functionality.
- Price lists and receipts.
- Basic sales reporting.

These features address real tasks performed by small document-service businesses.

The opportunity is to make these workflows faster, easier and more reliable than using several separate applications.

### B. Security and licensing architecture

The project has implemented several meaningful security mechanisms:

- Ed25519-based licensing.
- Hardware-trait Machine ID.
- Clock rollback protection.
- PBKDF2-HMAC-SHA256 staff PIN hashing.
- Salted PIN storage and lockout mechanisms.
- Fail-closed handling of corrupted settings.
- Signed application updates.
- SHA-256 integrity verification.

These are positive architectural decisions. They show that security has been considered as part of the application rather than added as an afterthought.

However, licensing and PIN protection should not be confused with complete protection of customer data.

### C. Update and installation system

The update architecture includes:

- Signed updates.
- Immutable GitHub releases.
- ZIP extraction protections.
- Symlink and path-traversal protections.
- Preservation of user data during updates.
- Windows portable and installer build workflows.

This is important because customers need a reliable way to receive updates without losing their business information.

### D. Data handling and recovery

The project includes useful reliability mechanisms:

- Atomic file writes.
- Cross-process file locking.
- Recovery mechanisms.
- Durable sales outbox.
- Currency-separated sales totals.
- Formula-safe CSV exports.
- Integer-based money handling.

These mechanisms provide a good starting point for a commercial desktop application.

### E. Supabase integration

According to the audit, the cloud implementation includes:

- Row Level Security on 13 tables.
- Owner MFA enforcement at AAL2.
- Append-only audit logging.
- Rate-limited database RPCs.

These controls are encouraging, but the deployed Supabase environment still needs direct verification. Passing local or simulated database tests does not automatically establish that production policies are correct.

## 3. Critical issues requiring attention

These are the areas I would prioritise before a wider commercial rollout.

### Priority 0 — Security and customer-data protection

**1. Encryption at rest**

The audit identifies plaintext storage in areas including project files, recovery data, sales SQLite, settings and the outbox.

This creates a risk if a computer is stolen, shared with unauthorised users or accessed directly through its filesystem.

Recommended improvements:

- Identify every location containing customer or business information.
- Classify sensitive data.
- Introduce encryption for sensitive stored information.
- Protect encryption keys separately from the encrypted data.
- Consider Windows DPAPI or another appropriate key-protection mechanism.
- Define how backups and exported files are protected.
- Test migration from existing installations without losing customer data.

**Acceptance criteria:** Sensitive customer information is protected at rest, keys are not stored alongside the protected data in an easily accessible form, and recovery procedures are tested.

**2. Phone-to-print security**

Phone-to-print is a valuable feature, but document uploads can contain sensitive information, including identification documents and personal records.

The audit identifies plain HTTP transfers over café Wi-Fi and a QR-token lifetime of 60 minutes.

Recommended improvements:

- Use encrypted transport where practical.
- Shorten upload-token lifetime.
- Make tokens single-use where possible.
- Validate file types using actual file signatures.
- Restrict file sizes and upload rates.
- Prevent unauthorised access to uploaded documents.
- Automatically clean up temporary uploads.
- Test against malicious and malformed files.

**Acceptance criteria:** An unauthorised device cannot upload, retrieve or replace another customer's documents.

**3. LAN synchronisation security**

The audit identifies unauthenticated JSON synchronisation in a shared folder.

A person with write access to that folder may be able to introduce forged or modified data.

Recommended improvements:

- Authenticate synchronisation messages.
- Verify message integrity.
- Validate every incoming record.
- Prevent replay of old messages.
- Apply appropriate folder permissions.
- Log rejected or suspicious synchronisation attempts.

**Acceptance criteria:** Modified or unauthenticated synchronisation messages are rejected and recorded.

**4. Licensing protection**

The Machine ID is based on hardware traits and should not be treated as impossible to spoof. Offline licences may also delay revocation until the next online check-in.

Recommended improvements:

- Review hardware fingerprinting.
- Strengthen activation and device registration.
- Protect licence verification paths.
- Document offline activation limitations.
- Test cloning, hardware changes and licence recovery.
- Ensure legitimate customers can recover from hardware failures.

**Acceptance criteria:** Common licence-copying and tampering scenarios are tested, with clear recovery procedures for legitimate customers.

**5. Windows code signing**

Unsigned installers can generate Windows SmartScreen warnings.

Recommended improvements:

- Obtain an appropriate code-signing certificate.
- Sign the installer and relevant executable files.
- Verify signatures in the release pipeline.
- Document certificate renewal and signing-key protection.

**Acceptance criteria:** Official customer releases have verifiable publisher signatures.

### Priority 1 — Architecture and maintainability

**6. Refactor large source files**

The audit identifies several large files:

| File | Approximate size |
|---|---|
| `app.py` | 2,697 lines |
| `owner-dashboard.html` | 3,220 lines |
| `cloud_sync.py` | 1,089 lines |

Large files are not automatically bad, but these files combine enough responsibilities to make maintenance and testing more difficult.

Recommended improvements:

- Separate UI components from business logic.
- Move database operations into dedicated modules.
- Separate licensing, updates, sales and telemetry.
- Split dashboard JavaScript into smaller modules.
- Introduce clear interfaces between components.
- Avoid changing working behaviour during refactoring.

**Acceptance criteria:** Existing features continue to work, tests pass and individual components can be maintained independently.

**7. Cloud synchronisation scalability**

The audit identifies cloud synchronisation memory usage that grows with history and a protocol migration that may break older clients until they are upgraded.

Recommended improvements:

- Introduce pagination.
- Process records in bounded batches.
- Avoid loading entire histories into memory.
- Define explicit protocol versions.
- Support safe migrations.
- Test mixed-version installations.
- Provide clear recovery when synchronisation fails.

**Acceptance criteria:** Synchronisation remains stable with large datasets and predictable behaviour across supported client versions.

**8. Dashboard security**

The dashboard's Content Security Policy currently permits `unsafe-inline` and inline event handlers.

Recommended improvements:

- Move JavaScript into external files.
- Introduce stricter CSP rules.
- Remove unnecessary inline script execution.
- Review authentication and session handling.
- Validate all dashboard inputs.
- Test for common web vulnerabilities.

**Acceptance criteria:** The dashboard operates under a stricter security policy without breaking essential functionality.

## 4. Business and operational improvements

**9. Backup and restore**

A document-service business cannot afford to lose customer documents, sales information or settings.

A proper backup system should include:

- Automatic scheduled backups.
- Manual backup creation.
- Backup integrity verification.
- Restore previews.
- Restore to another computer.
- Clear recovery instructions.
- Protection for backup files.

**Acceptance criteria:** A shop can restore its essential business data after computer failure without manually reconstructing records.

**10. Staff management**

The application should eventually support more than one operator.

Potential improvements:

- Staff accounts and roles.
- Manager and administrator permissions.
- Operator activity logs.
- Shift tracking.
- Transaction attribution.
- Controlled voids and refunds.
- Staff access revocation.

This becomes increasingly important when the product is installed in shops with several employees.

**11. Sales, payments and South African business requirements**

The current sales functionality is a useful foundation, but a basic sales report is not equivalent to a complete POS or accounting system.

Consider:

- Cash and card payment recording.
- Payment-provider integration.
- Daily cash reconciliation.
- Refund and void workflows.
- VAT configuration and appropriate tax reporting.
- Proper invoice requirements.
- Financial export and audit trails.

Any claims of tax or accounting compliance should be verified against applicable South African requirements before release.

**12. Third-party dependencies**

The application relies on tools and Windows components including Tesseract, LibreOffice, SumatraPDF, WIA drivers and Bluetooth runtime support.

Recommended improvements:

- Document all dependencies.
- Detect missing dependencies during startup.
- Provide clear installation instructions.
- Test supported dependency versions.
- Handle missing tools gracefully.
- Make it clear which features are Windows-specific.

## 5. Testing and production verification

The audit reports:

- 435 passing Python tests.
- 18 skipped Python tests.
- 59 passing JavaScript tests.

These are encouraging reported results. They should not be interpreted as proof that the application is fully production-ready.

Before commercial deployment, perform a dedicated real-world test programme.

| Test | Expected result |
|---|---|
| Clean Windows installation | Installs without manual fixes |
| Licence activation | Activates and recovers correctly |
| Staff access | Unauthorised access is restricted |
| CV creation | Document generates and prints correctly |
| PDF processing | Operations work with valid and malformed files |
| Scanning and OCR | Supported devices work reliably |
| Phone-to-print | Secure upload and document cleanup |
| LAN synchronisation | Multiple computers exchange valid data |
| Offline operation | Essential local functions remain available |
| Power failure | Transactions and documents recover safely |
| Backup and restore | Business data can be restored |
| Application update | User data remains intact |
| Supabase integration | Deployed policies enforce expected permissions |
| Sales workflow | Totals, receipts, voids and reconciliation are correct |

Testing should cover clean installations, existing installations, low-spec computers and realistic shop workloads.

## 6. Recommended development roadmap

| Stage | Deliverable | Priority |
|---|---|---|
| 1 | Complete security and data-storage review | Critical |
| 2 | Encryption-at-rest implementation | Critical |
| 3 | Secure phone-to-print uploads | Critical |
| 4 | Authenticated LAN synchronisation | Critical |
| 5 | Automated backup and restore | Critical |
| 6 | Live Supabase security verification | High |
| 7 | Windows code signing | High |
| 8 | Cloud sync scalability and compatibility | High |
| 9 | Refactoring large source files | High |
| 10 | Staff roles and operator auditing | Medium |
| 11 | POS and payment integrations | Product-dependent |
| 12 | Timed PC management | Product-dependent |
| 13 | Accessibility and localisation | Medium |

Each stage should have defined acceptance criteria and tests before being considered complete.

## 7. Recommended engineering workflow

Development should follow a disciplined process:

1. Inspect the current implementation before changing anything.
2. Identify the exact files and dependencies affected.
3. Create a dedicated feature branch.
4. Implement the complete change without removing existing working features.
5. Add tests for new functionality and regression risks.
6. Run relevant Python and JavaScript tests.
7. Perform security and backward-compatibility reviews.
8. Open a pull request with a clear explanation.
9. Review the diff and resolve outstanding issues.
10. Merge only after required checks pass.
11. Bump the version when preparing a new release.
12. Test the actual installer or portable package before distribution.

Avoid large, unreviewed changes directly on the production branch.

## 8. Product direction

One important decision remains: what should Café Desk ultimately become?

**Option A: Document-service platform**

Focus on CVs, printing, scanning, document preparation, phone uploads, sales and business operations.

**Option B: Complete internet-café management system**

Add timed PC sessions, prepaid access, station monitoring, locking and unlocking, customer accounts and usage billing.

**Option C: Combined platform**

Support document services and traditional internet-café operations in one application.

**Recommendation:** establish the document-service platform as the reliable core first. Add traditional internet-café management only when the architecture and product requirements are clearly defined.

## 9. Final verdict

Café Desk has moved beyond a basic desktop project. It has a useful collection of features, a developing security architecture and a meaningful opportunity in the small-business document-service market.

Its biggest challenge now is not a lack of features. It is ensuring that the existing features are secure, maintainable, recoverable and reliable under real commercial conditions.

**I would continue development, but I would not yet market the application as fully production-ready for handling sensitive customer documents and commercial transactions.**

The next milestone should be a verified production-readiness release, not simply another feature release.

The goal should be to deliver software that a real shop can install, trust, use every day, recover after failure and update without losing customer or business data.

---

# Review 2 — Café Desk: Full No-Holds-Barred Audit

*(Originally saved as `docs/full-audit-2026-12-01.md`; included here in full so both reviews are kept together for future reference.)*

**Repo:** `Njwacky/internetcafe` · **Branch:** `arena/dd10e4fb-internetcafe` (from `904a910`) · **Version:** `0.8.6` (`version.py` single source) · **Date:** 2026-12-01 · **Auditor:** Arena Agent Mode (full file read + test run + web benchmark)

> Method: every tracked file listed and sampled; `app.py` (2,697 lines), `services.py`, `license_guard.py`, `cloud_sync.py`, `sales_store.py`, `print_engine.py`, `phone_upload.py`, `ai_safety.py`, `settings_store.py`, `recovery_store.py`, `app_updater.py`, `admin_keygen.py`, all Supabase migrations + Edge Functions, `owner-dashboard.html` (3,220 lines), CI workflow, packaging, docs (5 audit/five-whys files), and all tests. Tests were actually run: **435 Python tests pass (18 skipped), 59 JS tests pass** after `pip install -r requirements-lock.txt` + `npm ci`. Version + owner-digest checks pass. No live Supabase, no Windows hardware, no customer data touched.

---

## 1. TL;DR verdict

**Café Desk is not an internet-café manager. It is a very good local-first cyber-café *document studio* that happens to live in an internet-café repo — and it is unusually honest about that.**

If you judge it as "Antamedia / TrueCafe / HandyCafe / CyberCafePro" (timed PC rental, client-server station control, prepaid/postpaid billing, bandwidth, kiosk lockdown, remote monitoring), it **fails the core category** — it has *none* of that. If you judge it as "the thing a Durban counter actually sells all day" (CVs, cover letters, ID photos, PDF merge/split/unlock, scan-to-PDF, OCR, business/invitation cards, affidavits/forms, phone-to-print, USB-to-print, receipts), it is **better than most competitors**, because those competitors bolt document tools on as an afterthought while Café Desk makes them the product.

**Ship-readiness: 7.5/10 as a paid document-service desk for a single-PC or small multi-PC shop. 3/10 as a general internet-café / gaming-centre manager.** The engineering quality is well above typical solo-dev café software (real tests, real threat model, real five-whys). The product completeness for "internet café" in the industry sense is not there, and the README/docs — to their credit — say so in plain language instead of pretending.

The single biggest strengths: **offline-first privacy, Ed25519 licensing with a demo-key build gate, signed in-app updates, durable sales accounting (outbox + voids + currency separation), and a print station (phone QR + USB) that is genuinely well-designed.**

The single biggest risks: **no encryption at rest, app-level PIN only, spoofable Machine ID, no code signing, no VAT/POS/payment, no timed-access billing, and a 2,700-line `app.py` + 3,200-line single-file dashboard that will get harder to change safely every month.**

---

## 2. What this app actually is (file-by-file truth)

### 2.1 Desktop app — `app.py` + 30 modules (~34k lines total)

| Layer | Files | What it does |
|---|---|---|
| Shell / UI | `app.py` (2,697 lines), `ctk_safety.py`, `app_state.py`, `workers.py`, `privacy.py` (5-min `IdleLock`) | CustomTkinter dark UI, 18 sidebar tools, event-queue + watchdog job pump, staff PIN gate, "Next customer" wipe, recovery tick, telemetry tick, entitlement/update ticks |
| Document core | `services.py` (749), `templates.py`, `cv_renderer.py`, `cards_renderer.py`, `forms_renderer.py`, `collage.py`, `pdf_fonts.py` (bundled DejaVu) | PDF merge/extract/split/unlock, images→PDF, 13 CV designs × 4 doc types, business/invitation cards (10/8/2/4 per A4), AcroForm forms, A4 picture sheets, receipts |
| Input | `win32_scanner.py` (WIA), `scanner_ui.py`, `scan_editor.py`, `ocr_ui.py` (Tesseract external), `bluetooth_access.py` (Windows wizard shortcut only), `clipboard_paste.py`, `pdf_picker_ui.py`, `pdf_preview.py` (pypdfium2, 6 thumbs, 2,000 pages / 150 MB) | Scan one page at a time (BMP via WIA), English OCR only, no PDF OCR |
| Print station | `print_engine.py` (585), `print_inbox.py`, `print_ui.py` (1,209), `phone_upload.py` (520), `usb_drives.py` | Phone QR upload (LAN HTTP :8765, rotating token), USB auto-list (400 newest), SumatraPDF/GDI/CUPS printing, LibreOffice DOCX→PDF, Defender best-effort scan, per-page pricing → receipt |
| Money | `price_list.py`, `sales_store.py` (SQLite), `sales_outbox.py`, `sales_ui.py`, `saved_services.py` | Empty-by-default price list, auto-charge on successful save, manual lines, voids with reason, CSV (formula-safe), SQLite backup, LAN/cloud sync |
| Projects/recovery | `projects.py` (`.cafeproject` zip, 20 MB/image, 80 MB total, 200 pics), `recovery_store.py` (cross-process flock + generation marker) | Save/reopen, 60 s auto-recovery (opt-in, unencrypted) |
| AI (optional) | `ai_safety.py` (706), `ai_key_store.py` (DPAPI on Windows), `services.call_ai_chat` | Gemini/OpenRouter/OpenAI/Groq/DeepSeek/custom, PII placeholder swap before send, Markdown→plain-text cleanup, SSRF/secret-URL guards |
| Licensing | `license_guard.py` (700), `license_ui.py`, `admin_keygen.py` (944, owner-only, gitignored output) | Ed25519 `CDLIC1` 1-year per-PC + `CDADD1` add-ons (`pdf_unlock`, `scan_pages` permanent), hardware traits → Machine ID, clock-rollback guard |
| Cloud | `cloud_sync.py` (1,089), `app_updater.py` (858), `online_templates.py` | Supabase anon-key client, SHA-256 + Ed25519-signed updates, shop price push/pull, sales sync protocol 2, telemetry, template catalog |
| Web | `owner-dashboard.html`, `download.html`, `templates.html`, `cafe-desk-manual.html`, `PC-WONT-SAVE-*.html`, `*-preview.html` (simulations), `sw.js`, `manifest.webmanifest`, `vercel.json` (CSP/HSTS) | Owner admin PWA, public download page, template gallery, manual, phone previews (explicitly *not* the desktop app) |
| Backend | `supabase_schema.sql` (1,991 lines, 13 tables), 12 migrations, `supabase/functions/owner-admin` + `owner-resign` + `_shared/owner-auth.mjs` | RLS, RPCs, MFA AAL2 enforcement, audit log, duplicate-license guard, release signing in Edge Function vault |
| Build/release | `packaging/build-windows.bat`, `windows-installer.iss` (Inno, per-user, no UAC), `build-unix.sh`, `.github/workflows/build-usb.yml`, `tools/verify_release_key.py`, `check_version_sync.py`, `sync_owner_digest.py` | PyInstaller onedir → ZIP + Setup.exe, immutable GitHub Releases, checksums manifest |

**Sidebar tools (18):** Home, Projects & recovery, Help & privacy, About & contact, Price list, PDF tools, Bluetooth files, Print station, Scan & images, A4 picture sheets, Career documents, Cards & invitations, Forms creator, Receipts, Sales reports, Price settings, Business settings, AI settings.

### 2.2 What it is NOT (and says so)

README + in-app Help explicitly disclaim: **not a fiscal POS / VAT register, no payment collection, no cash-drawer reconciliation, no tax-invoice compliance, no separate customer accounts, no encryption, no secure erasure, no kiosk isolation, no protection from OS-level access.** That honesty is a green flag — most café software buries these limits.

---

## 3. Benchmark vs how internet cafés are documented elsewhere

### 3.1 The industry definition (web)

Across Antamedia, TrueCafe, HandyCafe, CyberCafePro, CafeSuite, SmartLaunch, SENET, ggLeap, Gizmo, iCafe Manager, Softvision Explorer, and the SA "Cyber Cafe Solution Software" (20-tool offline suite), an **internet-café manager** is defined by:

1. **Client-server station control** — server locks/unlocks client PCs, remote desktop, screen monitoring, process/app blocking, USB blocking, Deep-Freeze-style restore.
2. **Timed-access billing** — prepaid/postpaid, per-minute/hour, time packages, day passes, vouchers/tickets, member wallets, time-of-day/zone pricing, auto-checkout on expiry.
3. **Network control** — bandwidth throttling, traffic accounting, URL logs, content filtering, Wi-Fi hotspot billing, HandyCache-style caching.
4. **POS + inventory** — food/drinks/merch, stock, shifts, operator permissions, cash/card reconciliation.
5. **Reporting** — per-station/per-user/per-shift revenue, usage analytics, email reports, backups.
6. **Document services as secondary** — print quota auto-charge, scan, PVC/ID cards, PDF tools, resume/bill makers (the SA 20-tool suite is the closest peer here).

SA-specific expectations (2026 guides): B&W R1.50–R3/page, colour R5–R15, scan R5–R15, browsing R15–R30/hr, laminating/binding/ID photos; **POPIA compliance, SARS VAT, CIPC/municipal licensing, load-shedding resilience (offline + UPS), local support, Yoco/SnapScan/Zapper/EFT payments.**

### 3.2 Café Desk vs that checklist

| Industry expectation | Café Desk | Verdict |
|---|---|---|
| Timed PC rental / session billing | ❌ No session timer, no prepaid/postpaid, no vouchers, no per-PC lock/unlock | **Missing core** |
| Client-server station control / remote monitoring | ❌ Single-PC app; multi-PC only shares prices + sales, no remote control | **Missing core** |
| Bandwidth / content filtering / hotspot billing | ❌ None | **Missing** |
| Kiosk lockdown / app blocking / USB blocking | ❌ Relies on "run as standard Windows user" (documented, not enforced) | **Missing** |
| Membership / wallet / loyalty / shifts / operator roles | ❌ One shared staff PIN, no roles, no shifts | **Missing** |
| POS / inventory / VAT / payments (Yoco etc.) | ❌ Internal desk log only, explicitly not VAT/POS, no payment integration | **Missing (disclaimed)** |
| Print quota auto-charge | ✅ Phone/USB jobs priced per page → receipt; manual print via Sumatra/GDI | **Present, good** |
| Scan / PDF / ID cards / CV / bills | ✅✅ Best-in-class vs peers: 13 CVs, cards, forms, OCR, PDF unlock/split/merge, picture sheets | **Exceeds peers** |
| Offline / load-shedding resilience | ✅✅ Fully offline-first; cloud is optional; LAN/USB sync fallback | **Exceeds peers** |
| POPIA / privacy | ✅ Local-only by default, opt-in telemetry, AI PII masking, Next-customer wipe | **Strong, with gaps (§5)** |
| Multi-PC shop sync | ✅ Prices + sales via LAN folder / `.cafeshop.json` / Supabase; per-station totals | **Present, novel** |
| Remote updates without visiting shop | ✅ Signed in-app updater + owner dashboard publish | **Exceeds peers** |
| Licensing model | 1-year per-PC Ed25519 + 2 paid add-ons, WhatsApp/manual delivery | Different from lifetime/subscription peers; friction + trust tradeoff |

**Bottom line:** Café Desk competes with the *document-service* half of the SA cyber-café suite, not with the *timed-access manager* half. A shop selling PC time by the hour cannot run on this alone; a shop selling printing/CVs/scans/cards/forms can — and will find it more complete than Antamedia's bolt-ons.

---

## 4. 🟢 Green flags (genuinely good — keep these)

### 4.1 Security engineering (above solo-dev norm)
- **Ed25519 licensing done right:** `CDLIC1`/`CDADD1` tokens, hardware-trait Machine ID, clock-rollback guard (2-day grace), demo-key constant split (`DEMO_OWNER_PUBLIC_KEY_B64` vs `DEFAULT_OWNER_PUBLIC_KEY_B64`) so `check_release_key.py` + CI + `build-windows.bat` + `verify_release_key.py` all **fail closed** if the demo key would ship. Current checkout embeds a *real* key (`14W-XVzH…`, `is_customer_build_ready()=True`) — the gate passes.
- **Signed updates:** SHA-256 over HTTPS + Ed25519 release signature (`CAFE-DESK-RELEASE-V1:ver:hash`), immutable GitHub Release assets (CI refuses to replace existing assets), portable-ZIP + Inno Setup both verified, `%APPDATA%\CafeDesk` preserved across updates, zip-slip/symlink guards in `app_updater.py`.
- **Staff PIN:** PBKDF2-HMAC-SHA256 (300k iters), salted, 6–12 digits, 5-fail → 60 s persisted lockout, corrupt `settings.json` **fails closed** + quarantines to `.corrupt` + restores from `.bak`. File hardening (0600 / icacls owner-only).
- **AI key storage:** DPAPI on Windows (machine+user bound, copy-to-other-PC refused), PIN-derived AES-GCM fallback, separate file from settings/exports, never logged (secret redactor in `logging_utils.py`).
- **AI safety:** PII → `[[EMAIL_1]]` placeholders *before* network, header lines withheld, Markdown stripped (protects CV layout), SSRF allowlist (HTTPS + loopback only, blocks CGNAT/NAT64/6to4/Teredo/test-net, credential/backslash/double-encoding tricks), redirect blocking, key redaction in errors, 30k/60k char caps, explicit consent dialog listing what *is* sent.
- **Phone upload:** LAN-only (`is_lan_address`), rotating QR token (60-min TTL, 120 s rotate), magic-byte sniffing (not extension), 60 MB/file, 10 files, 12 uploads/10 min/IP, 3 parallel uploads (RAM bound), `Connection: close` on early reject (request-smuggling fix), no staff features over HTTP, self-contained pages (no CDN/cookies).
- **Print:** never `ShellExecute("print")`; SumatraPDF documented-settings only (removed invalid `collate`), GDI DEVMODE for colour/duplex/copies, LibreOffice conversion in background worker (`converting` state), Defender scan best-effort, extension sanitized to content type.
- **Supabase:** RLS on all 13 tables, `service_role`-only repair RPC, owner MFA **AAL2 server-enforced** (migration `20261126160000`, Edge `verifyOwnerMfaRequest` checks `amr` + `sub` + role), append-only audit log + license-action triggers, RPC rate limits per Machine ID, shop-secret isolation, anon direct-table reads denied (PGlite-tested).
- **Sales integrity:** durable outbox (survives restart/clear), original save date/station frozen on retry, void reconciliation on receipt export, currency-separated totals everywhere (fixed R100+USD100=R200 bug), formula-safe CSV, immutable-ID conflict detection, bigint totals (999B cents tested).
- **Recovery isolation:** cross-process flock + generation marker file (fixed the "cleared data resurrects" race across two app instances), atomic writes, staging cleanup.

### 4.2 Privacy / POPIA posture
- Local-first: documents, images, OCR, sales never leave PC unless staff opts into AI (consent) or cloud sync (prices/sales only — *never* customer documents, enforced in code + docs).
- Telemetry is **opt-in**, off by default, stops immediately when off, sends only screen-visit counts + online seconds + business/town + Machine ID (docs correctly flag this as POPIA personal info).
- "Next customer" clears workspace + temp + recovery + locks staff; session temp is a `TemporaryDirectory`; recovery is opt-in per session with privacy warning.
- AI PII masking + consent dialog is better than most café software that silently uploads CVs to a cloud "AI resume builder".

### 4.3 Reliability / testing / release discipline
- **435 Python + 59 JS tests, all passing** (verified this audit). Includes real SQLite, real PostgreSQL (PGlite + CI Postgres 16), real recovery/watchdog/controller methods with fake UI, 5,002-row LAN + 50,002-row backup fixtures, hostile-template XSS regressions, DPAPI self-test on Windows CI.
- **Five-whys docs** (`docs/deep-app-audit*.md`, `security-gates-five-whys.md`, `saved-work-five-whys.md`, `review-5whys.md`) — 5 audit rounds, each reproducing a bug with a failing test *before* fixing. This is rare and valuable.
- Single version source (`version.py`), `check_version_sync.py` + `sync_owner_digest.py` in CI, dependabot (pip + Actions), pinned `requirements-lock.txt`, Python ≥3.11 (Pillow ≥13 security), per-user Inno installer (no UAC at counter), SmartScreen-friendly wording.
- Honest docs: every limitation (no VAT, no encryption, no secure erasure, Machine ID spoofable, offline revocation delay, O(history) sync) is written down where a buyer can find it.

### 4.4 Product / UX
- 13 CV designs with flowing multi-page PDFs + live A4 preview + enlarge modal; cards with trim marks + sheet layouts; AcroForm forms; picture sheets with physical crop (no hidden-pixel extraction); PDF page-select preview (6 at a time, 2,000 pages).
- Print station: QR poster, network picker (hotspot `192.168.137.x` labelled), one-click firewall rule scoped to `localsubnet`, USB newest-400 heap (fixed walk-order bug), pickup codes, queue with per-job options.
- Owner dashboard: mobile PWA, MFA enrollment, key issue/revoke/repair, request queue, fleet analytics (currency-separated), release publish with triple-hash agreement check (manifest vs GitHub digest vs notes).
- Offline + LAN + cloud triple path for multi-PC shops; `.cafeshop.json` pack for USB sneakernet.

---

## 5. 🔴 Red flags (fix or consciously accept — in priority order)

### P0 — Will bite a real shop
1. **No timed-access billing at all.** If your revenue is "R20/hour per PC", this app cannot charge it, lock the PC at expiry, or prove usage. You will run a parallel timer (paper, phone, or another product) and reconcile by hand. *This is the #1 category gap vs every competitor in §3.*
2. **No encryption at rest.** `.cafeproject` files, recovery copies, `sales.sqlite3`, `settings.json`, outbox — all plaintext. Stolen/lost PC, shared Windows account, or backup folder = customer ID numbers, bank statements, CVs exposed. Docs say "store securely" but provide no mechanism. POPIA "appropriate safeguards" is hard to argue with plaintext + shared login.
3. **PIN is app-level only.** Anyone with file access can delete/replace `settings.json`, copy the sales DB, or read recovery files. The app *tells* you to use a standard Windows account — but does not enforce it, create it, or detect admin use. On a typical café PC where everyone shares one admin login, the PIN is theatre.
4. **Machine ID is spoofable + offline licenses are copyable.** Short `CD-XXXX-XXXX-XXXX` from hardware traits; docs admit copied IDs / offline keys cannot be reliably paused/revoked. Revocation only lands on next online check-in. A determined customer can clone a license to a second PC until they go online. Acceptable for a small shop, fatal if you sell site licenses.
5. **No code signing (Authenticode).** Setup.exe is unsigned → SmartScreen "More info → Run anyway" every install, AV heuristics, and no tamper-evidence beyond SHA-256 in Supabase/GitHub. For a paid product, this erodes trust and will generate support calls.
6. **No VAT / POS / payments.** No VAT split, no tax invoice, no cash/card split, no Yoco/SnapScan/Zapper, no drawer reconciliation. You cannot legally run a VAT-registered shop's till on this. Docs disclaim it — but buyers will discover it after purchase.

### P1 — Will bite at scale or under scrutiny
7. **`app.py` is a 2,697-line god file** (one `CafeDesk` class, ~80 methods, inline screens). `owner-dashboard.html` is 3,220 lines single-file. Every change risks unrelated breakage; the five-whys docs already show how subtle the coupling is (busy-flag vs job-token, recovery generation). Needs splitting (screens → modules, dashboard → components) before the next feature wave.
8. **Cloud sync is O(history) in memory + coordinated-breaking.** Protocol 2 downloads *full* history every run (bounded requests, unbounded memory). Fine at 1k sales, painful at 100k. Migration breaks all old clients' cloud sync until every PC upgrades — a maintenance-window problem for multi-PC shops. No change-log/cursor/tombstone protocol yet (docs list it as future work).
9. **LAN sync is unauthenticated JSON in a shared folder.** Anyone with write access to the share can forge sales. Docs say "trusted shop folder" — but café PCs are rarely trusted. No signatures, no ACL guidance beyond "don't give customers write access".
10. **Dashboard CSP still allows `unsafe-inline` + inline handlers.** Template XSS sinks were fixed (DOM `textContent`), but the dashboard still ships inline scripts/handlers and `script-src 'unsafe-inline'`. One compromised owner session or malicious template import = stored XSS in the admin console that signs licenses.
11. **Hardcoded personal + infra identifiers everywhere.** `072 227 9505`, `njwayelodlamini@gmail.com`, `https://rmtkppzqzxuuuhbeufjy.supabase.co` + anon key in `cloud_sync.py`, `owner-dashboard.html`, `templates.html`, installer `.iss`, manual, previews. Anon key is public-by-design, but the project ref + personal contacts are baked into every build — rotating Supabase projects or changing support numbers requires a new release. Single-person support = bus factor 1.
12. **Phone server is plain HTTP on LAN.** No TLS (understandable for LAN), but uploads (ID copies, bank statements) traverse café Wi-Fi in cleartext. Anyone on the same Wi-Fi with a sniffer sees them. At minimum, warn staff to use a private SSID, not guest Wi-Fi (partially done).
13. **QR token TTL is 60 minutes.** Long enough for a photo of the QR to be reused from the parking lot within the hour. Rotation every 120 s helps only if staff actually re-display it. Consider 5–10 min TTL + single-use after first upload.
14. **External runtime deps are not bundled.** Tesseract (OCR), LibreOffice (DOCX), SumatraPDF (print fallback), WIA drivers, Windows Bluetooth — all "install separately". A fresh café PC is not OCR/print-ready out of the box. The SA 20-tool suite bundles more; Café Desk pushes setup onto the buyer.
15. **Windows-only for the two money features.** WIA scanning + GDI/Sumatra printing + Bluetooth wizard are Windows-only. macOS/Linux get "use your scanner app / OS sharing". Fine for SA café reality (Windows-dominated), but the repo ships `build-unix.sh` that produces a second-class app.

### P2 — Hygiene / maintainability
16. **Repo bloat:** `cafe_desk_bluetooth_files.zip` (1.7 MB, stale Nov-15 snapshot), `cv-design-gallery.html` (1.9 MB), 6 `*-preview.html` simulations, screenshots in `assets/`, `test_groq_api.py` at root (live-key test script — check it never logs keys), `cv-*.pdf` samples. 31 MB checkout, 176 tracked files. The zip in particular will confuse buyers ("which is current?").
17. **English-only.** OCR is English-only, UI is English-only, CV templates are English. SA cafés serve isiZulu/isiXhosa/Afrikaans customers daily. No i18n, no multilingual OCR (Tesseract `eng` only).
18. **No accessibility / no keyboard-first flow.** CustomTkinter dark theme, small muted text (`#A2ACC5` on dark), no screen-reader labels, no high-contrast mode. Counter staff with low vision will struggle.
19. **No scheduled backups.** Manual SQLite backup only; no auto-backup to USB/cloud, no restore wizard (CSV is not a restore). Outbox files are excluded from DB-only backups (warned, but still a footgun).
20. **No staff roles / shifts / audit of who voided what.** One PIN, voids have a reason string but no operator identity. Multi-staff shops cannot tell who discounted/voided.
21. **Telemetry + AI consent friction.** Telemetry sends Machine ID + business/town (POPIA personal info) — opt-in is good, but the consent copy should name the exact fields. AI sends draft *wording* (job history, schools) — consent dialog lists it, but customers rarely understand "the AI provider may retain per their policy".
22. **Single-file web assets.** `owner-dashboard.html` (168 KB), `download.html` (51 KB), `cafe-desk-manual.html` (48 KB) — no build, no components, no tests for most dashboard logic beyond 10 audit tests. Vercel rewrites are clean, but the dashboard is hard to review.
23. **No threat model doc.** Security is scattered across README + five-whys + code comments. A one-page `SECURITY.md` (what's protected, what's not, how to report) would help buyers and auditors.
24. **License UX friction.** Machine ID must be read off the PC and sent via WhatsApp/email, owner issues key, customer pastes it. No self-serve activation, no trial mode, no grace period for expired shops (app locks?). For a 1-year license, expiry = hard stop.

---

## 6. Architecture deep-dive (what's solid, what's fragile)

**Solid:**
- Event-queue job pump (`poll_events` on Tk thread, workers post results, watchdog abandons wedged jobs, generation invalidation on timeout) — correct pattern for Tk.
- `SessionState` + `WorkerPool`/`BackgroundTasks` separation — new code has a home, old code still works.
- Atomic writes everywhere (`_atomic_write`, `.tmp` + `os.replace` + fsync), corrupt-file quarantine (settings + sales DB), busy/locked vs corrupt error distinction (fixed "locked DB reported as corrupt").
- Currency handling: integer cents, `Decimal` for quotes, per-currency grouping, no float money in SQL.
- Supabase RPCs are `SECURITY DEFINER`-style with explicit grants/revokes; private helpers revoked from anon/authenticated.

**Fragile:**
- `CafeDesk.__init__` does everything (settings, shell, timers, telemetry, recovery, workers) in one 60-line constructor. Startup failure modes are handled with try/except + status bar (good), but the class is untestable without Tk (tests use fake UI objects — clever, but brittle).
- Dashboard + app share *no* code (Python vs JS reimplement money, currency, pagination). The R100+USD100 bug existed in JS while Python was correct — proof of drift risk.
- Cloud client (`cloud_sync.py`) is 1,089 lines mixing licensing, updates, sales, telemetry, owner ops. A split (`licensing_client.py`, `update_client.py`, `sales_client.py`) would help.
- No structured logging schema — `logging_utils.py` redacts secrets (good) but logs are free-text; no log levels per module, no crash reporting (privacy-respecting, but support is blind).

---

## 7. Security checklist (OWASP-flavoured)

| Area | Status | Note |
|---|---|---|
| AuthN (staff PIN) | 🟡 App-only, PBKDF2 + lockout, bypassable via files | Documented; needs OS account enforcement |
| AuthN (owner) | 🟢 Supabase Auth + AAL2 MFA enforced server-side | Strong; ensure `disable_signup=true` in live project (not verifiable from repo) |
| AuthZ (Supabase RLS) | 🟢 RLS + RPC grants tested in PGlite | Live policies not certified by repo tests |
| Licensing crypto | 🟢 Ed25519, demo-key gate, clock guard | Machine ID spoofable (documented) |
| Update integrity | 🟢 SHA-256 + Ed25519, immutable releases | No Authenticode (P0 #5) |
| Injection (SQL) | 🟢 Parameterized RPCs, no string SQL in Python | Dashboard XSS partially fixed, CSP still loose |
| Injection (XSS) | 🟡 Template sinks fixed, inline handlers remain | Tighten CSP after extracting inline scripts |
| SSRF (AI custom URL) | 🟢 Allowlist + IP checks + secret-URL rejection | Excellent |
| File upload | 🟢 Magic-byte, size/count/rate limits, no shell exec | HTTP LAN cleartext (P1 #12) |
| Path traversal | 🟢 `assert_safe_user_input/output`, internal-dir blocks | Good |
| Secrets in repo | 🟢 `owner-keys/` gitignored, no private keys tracked | Anon key + project ref are public-by-design |
| Encryption at rest | 🔴 None for projects/recovery/sales | P0 #2 |
| Secure deletion | 🟡 `secure_delete` overwrites, but "not a guarantee" | Honest; backups/copies remain |
| Audit logging | 🟢 Owner audit log append-only; sales voids reasoned | No operator identity (P2 #20) |
| Backups | 🟡 Manual SQLite only | No schedule/restore (P2 #19) |

---

## 8. POPIA / SA compliance snapshot

| Requirement | Café Desk position |
|---|---|
| Lawful basis / consent | AI + telemetry consent dialogs; license-contact form "only if they agree" — good |
| Minimality | Local-only default; AI masks PII; telemetry minimal — good |
| Safeguards (s.19) | PIN + file hardening + DPAPI — **weak without encryption + OS accounts** |
| Retention / deletion | Next-customer wipe + manual delete; no retention schedule, no secure-erasure guarantee |
| Breach / access | No data-subject request tooling, no breach log |
| VAT / SARS | Explicitly out of scope — **cannot be your tax register** |
| Software licensing | Windows licensing is buyer's duty (docs say so); app itself is 1-year licensed |

**Verdict:** POPIA-aware design, not POPIA-complete. A shop handling ID copies + bank statements should add: standard Windows accounts, BitLocker, encrypted backups, retention policy, and a POPIA manual — none of which the app provides.

---

## 9. Testing & release (verified this audit)

- `python .github/run_tests.py` → **435 tests OK (18 skipped)** — includes `test_services.py` (147), `test_print_station.py` (47), `test_ai_safety.py` (40), `test_audit_fixes.py` (37), `test_ai_key_store.py` (32), plus architecture, updater, outbox, saved-services, scan/unlock, templates, release-signing, discovery.
- `npm test` → **59/59 pass** — dashboard audit (10), entitlement safety (15), sales-sync SQL (12, real PGlite Postgres), MFA enforcement (8), signer/resign/release (12), icon/sync-message (7).
- `tools/check_version_sync.py` + `tools/sync_owner_digest.py` → pass.
- CI (`.github/workflows/build-usb.yml`): Postgres 16 service, locked deps, version/digest checks, Python + Node tests, DPAPI self-test on Windows, demo-key gate (warn on PR, fail on release), PyInstaller + Inno, `verify_release_key.py` on ZIP + EXE, SHA-256 manifest, immutable release publish.
- **Not tested (docs admit):** real Tk/Windows GUI, WIA scanner, printer, Tesseract, live AI, installed artifacts, live Supabase Auth/RLS settings. Passing tests ≠ shop-PC certification. The "Shop-PC acceptance checklist" in `saved-work-five-whys.md` should be run before every release.

---

## 10. Docs & repo hygiene

**Docs are a standout:** README (364 lines, honest limits), `cafe-desk-manual.html` (18 tools, 5-min setup), 5 audit/five-whys files with reproductions + acceptance tests, print-station research plan (benchmarked pitshop-printstation, JetPrint, printfsktm, PaperCut), packaging `HOW-TO-RUN-FROM-USB.txt`. Few solo projects document this well.

**Hygiene issues:**
- Committed binaries/snapshots: `cafe_desk_bluetooth_files.zip` (1.7 MB, stale), `cv-design-gallery.html` (1.9 MB), `cv-*.pdf`, screenshots. Should be GitHub Releases / LFS / `.gitignore`, not tracked.
- `test_groq_api.py` at root — verify it never prints keys; move to `tests/` or delete.
- Preview HTMLs (`desktop-app-preview.html`, `page-selection-preview.html`, `photos-preview.html`, `workspace-preview.html`) are simulations — clearly labelled in README, but easy for a buyer to mistake for the product. Keep, but add a banner.
- No `SECURITY.md`, no `CHANGELOG.md` (releases are the changelog), no `CONTRIBUTING.md`.
- `.vercelignore` + `vercel.json` CSP are good; `sw.js` cache strategy should be reviewed (stale dashboard risk).

---

## 11. Prioritized roadmap (what to do next, in order)

**P0 — before selling to the next shop:**
1. Add **timed-access billing** *or* explicitly reposition the product as "document studio, not PC-time manager" in `download.html` + README title. Today the name/repo ("internetcafe") promises what the code doesn't do.
2. **Encrypt at rest** (at least projects + recovery + sales DB with PIN-derived key) or ship a **kiosk setup wizard** that creates a standard Windows account + BitLocker check + folder ACLs. Pick one; "use a standard account" alone won't happen.
3. **Authenticode-sign** Setup.exe (or document SmartScreen flow + publish SHA-256 prominently on `download.html`).
4. Add **VAT-ready export** (VAT split per line, tax-invoice PDF) *or* a "not for VAT" interstitial on first Sales-reports open. Buyers will assume receipts = tax invoices.
5. **Split `app.py`** — extract `career_screen`, `pdf_screen`, `receipt_screen`, etc. into modules; add a `SECURITY.md`.

**P1 — before multi-PC scale:**
6. Change-log sync protocol (cursor + tombstones + bootstrap) to replace full-history downloads; add per-peer signatures to LAN JSON.
7. Tighten dashboard CSP (remove `unsafe-inline`, extract inline scripts) + add hostile-string tests for *all* dashboard sinks.
8. Move hardcoded Supabase URL/anon key + support contacts into build-time config; add a `config.example.json`.
9. Shorten QR TTL to 5–10 min + single-use; warn on guest Wi-Fi; consider LAN TLS (mkcert) for uploads.
10. Bundle or one-click-install Tesseract/LibreOffice/Sumatra; add a "PC readiness" checklist screen.

**P2 — polish:**
11. Scheduled USB/cloud backups + restore wizard; operator identity on voids; staff roles/shifts.
12. i18n (at least isiZulu/Afrikaans UI strings + Tesseract `zul`/`afr` packs); accessibility pass (contrast, font size, keyboard nav).
13. Remove stale ZIP + large HTMLs from git; add `CHANGELOG.md`; move `test_groq_api.py`.
14. Trial mode + expiry grace + self-serve activation (reduce WhatsApp friction).

---

## 12. Final scores

| Dimension | Score | One-line reason |
|---|---|---|
| Document-service completeness | 9/10 | CVs/cards/forms/PDF/OCR/print — best in class |
| Internet-café manager completeness | 3/10 | No timed billing, no station control, no POS/VAT |
| Security engineering | 8/10 | Ed25519, signed updates, AAL2, SSRF guards — minus encryption/signing |
| Privacy / POPIA | 7/10 | Local-first + consent, minus plaintext + shared-account reality |
| Reliability / testing | 9/10 | 494 tests, five-whys, immutable releases |
| Multi-PC / cloud | 7/10 | Novel triple sync, minus O(n) + breaking migration |
| UX / polish | 7/10 | Calm, consistent, preview-rich — minus god-file debt |
| Docs / honesty | 10/10 | Limits stated where buyers can find them |
| Repo hygiene | 5/10 | Bloat, hardcoded IDs, single-file dashboard |
| **Overall (document desk)** | **7.5/10** | **Buy it for printing/CVs/scans; don't buy it for PC time** |

---

*Audit trail: file list (`find`), line counts (`wc -l`), README + all `docs/*.md`, `app.py`/`services.py`/`license_guard.py`/`cloud_sync.py`/`sales_store.py`/`print_engine.py`/`phone_upload.py`/`ai_safety.py`/`settings_store.py`/`recovery_store.py`/`app_updater.py`/`admin_keygen.py` headers + function maps, `supabase_schema.sql` tables/policies, Edge Functions, CI workflow, packaging, test run (435 + 59 pass), web benchmark (Antamedia/TrueCafe/HandyCafe/CyberCafePro/CafeSuite/SENET/SA cyber-café suite + SA POS/POPIA guides). No live data touched.*
