# kenak-mcp — MCP server για το 4M ΚΕΝΑΚ 24 και το 4M GCAD 24

MCP server (Python, stdio) που δίνει στον Claude (Claude Code) πρόσβαση:

* στο **ΚΕΝΑΚ 24 της 4M** (μελέτη ενεργειακής απόδοσης, ΠΕΑ, ενεργειακή επιθεώρηση — `C:\4M\KENAK24`), και
* στο **GCAD 24 της 4M** (σχεδιαστικό IntelliCAD όπου σχεδιάζεται το κτίριο: τοίχοι, ανοίγματα, στάθμες, ζώνες,
  θερμογέφυρες, σκιάσεις — `C:\4M\GCAD24`).

Μια μελέτη ΚΕΝΑΚ είναι φάκελος `<όνομα>.BLD` που περιέχει τα δεδομένα του ΚΕΝΑΚ (`*.enka_*`), τα **σχέδια GCAD**
(`*.dwg`), το **XML του ΤΕΕ-ΚΕΝΑΚ** (`SENARIO_XRHSH_*.xml`) και τους πίνακες αποτελεσμάτων (`Senaria_Apot*.xml`).

Ο server δουλεύει σε τρία επίπεδα:

1. **Αρχεία ΚΕΝΑΚ (χωρίς ανοιχτό πρόγραμμα)** — μελέτες, μοντέλο κτιρίου από το XML του ΤΕΕ-ΚΕΝΑΚ (ζώνες, κέλυφος
   με U/εμβαδά/προσανατολισμούς, θερμογέφυρες, συστήματα), αποτελέσματα (κατανάλωση ανά καύσιμο/μήνα), αναφορές RTF,
   **βιβλιοθήκες Firebird** (δομικά υλικά, δομικά στοιχεία, ανοίγματα, κλιματολογικά ΤΟΤΕΕ 20701-3), **αναζήτηση στον
   κανονισμό** που συνοδεύει το ΚΕΝΑΚ (ΤΟΤΕΕ 20701-1…5, ΦΕΚ, εγκύκλιοι, Εξοικονομώ, εγχειρίδια 4M — 4.437 σελίδες),
   backups/restore, νέα μελέτη από πρότυπο, snapshot/diff για χαρτογράφηση αρχείων.
2. **Εφαρμογή ΚΕΝΑΚ (Enka.exe)** — άνοιγμα μελέτης (με αυτόματο backup), ribbon (152 εντολές, και σε κρυφές
   καρτέλες, χωρίς ποντίκι), φόρμες-πίνακες ιδιοτήτων («Στοιχεία Κτιρίου» …), δέντρο ζωνών/χώρων, διάλογοι,
   backstage «Αρχείο» (Αποθήκευση, **Ενημέρωση από Σχέδιο**, **Έξοδος Σε → Αρχείο XML Κτηρίου** …), screenshots.
3. **GCAD** — οδηγεί το GCAD που τρέχει **μέσω της γραμμής εντολών του και LISP** (δεν χρειάζεται COM): οποιαδήποτε
   εντολή GCAD/4M με απάντηση σε prompts βήμα-βήμα, LISP, άνοιγμα/νέο/αποθήκευση/κλείσιμο σχεδίων, πληροφορίες
   σχεδίου, λίστα/ανάγνωση οντοτήτων (και των **αντικειμένων κτιρίου της 4M**: WALL, WINDOW, COLUMN, BEAM με XDATA),
   σχεδίαση, τροποποίηση, layers, σύνοψη κτιρίου ανά στάθμη.

---

## 1. Εγκατάσταση / σύνδεση με Claude Code

Ήδη εγκατεστημένο σε αυτό το PC (05/11/2026):

```powershell
cd C:\kenak-ai-work\kenak-mcp
C:\Users\georg\.local\bin\uv.exe sync
claude mcp add --scope user kenak -- "C:\Users\georg\.local\bin\uv.exe" --directory "C:\kenak-ai-work\kenak-mcp" run kenak-mcp
claude mcp list        # → kenak: ... ✔ Connected
```

Μετά από αλλαγές κώδικα: νέα συνομιλία στο Claude Code (ή `/mcp` → kenak → Reconnect).

Ρυθμίσεις: `kenak_config.json` (τοπικό, εκτός git — αντίγραφο του `kenak_config.example.json`· όλες προαιρετικές,
οι διαδρομές βρίσκονται από `KENAK.INI` / `GCAD\Autogcad.ini`):

| Κλειδί | Τι είναι | Εδώ |
|---|---|---|
| `kenak_dir` | Εγκατάσταση ΚΕΝΑΚ | `C:\4M\KENAK24` |
| `gcad_dir` | Εγκατάσταση GCAD | `C:\4M\GCAD24` |
| `work_dir` | Φάκελος εργασίας: `backups`, `snapshots`, `exports`, `libcache`, `doccache`, `gcad_bridge` | `C:\kenak-ai-work` |
| `projects_roots` | Επιπλέον φάκελοι με μελέτες `.BLD` | `C:\4M\KENAK24\PROJECTS`, `C:\kenak-ai-work\projects` |
| `allowed_roots` | Φάκελοι που επιτρέπεται να διαβάζει/γράφει (`["*"]` = όλοι) | `C:\kenak-ai-work`, `C:\4M` |

Μεταβλητές περιβάλλοντος: `KENAK_MCP_CONFIG`, `KENAK_DIR`, `GCAD_DIR`, `KENAK_WORK_DIR`, `KENAK_ALLOWED_ROOTS` (`;`-χωρισμένα).

## 2. Εργαλεία (53)

### 2.1 ΚΕΝΑΚ — αρχεία (δεν χρειάζεται ανοιχτό ΚΕΝΑΚ)

| Tool | Τι κάνει |
|---|---|
| `kenak_get_config`, `kenak_find_installation` | Διαδρομές, εκδόσεις, ενότητες ENKA/EPKA/ENCY, βιβλιοθήκες, σύνδεση GCAD↔ΚΕΝΑΚ |
| `kenak_find_projects`, `kenak_project_overview` | Μελέτες `.BLD`· τι περιέχει μία (ενότητες, σχέδια, XML ΤΕΕ, αποτελέσματα, αναφορές) |
| `kenak_read_tee_xml` | Μοντέλο κτιρίου από το XML ΤΕΕ-ΚΕΝΑΚ: `section='ZONE1/ENVELOPE/opaque'`, `'transparent'`, `'heating'`, `'BUILDING'` … |
| `kenak_read_results` | `Senaria_Apot*.xml`: π.χ. κατανάλωση ανά καύσιμο και μήνα (Month13 = έτος) |
| `kenak_read_report` | Αναφορές RTF/XLS/PDF και τα κείμενα `*.rtf_dat` (ανά ενότητα) |
| `kenak_library_list`, `kenak_library_read` | Βιβλιοθήκες: DBA1 Δομικά υλικά, DBA2 Δομικά στοιχεία, DBA3 Ανοίγματα, DBB4/5 Θερμοκρασίες, DBB8 Κλιματολογικά … |
| `kenak_docs_list`, `kenak_docs_search`, `kenak_docs_read` | Κανονισμός & εγχειρίδια: αναζήτηση (χωρίς τόνους) → σελίδα → ανάγνωση. Πάντα με παραπομπή έγγραφο + σελίδα |
| `kenak_backup_project`, `kenak_list_backups`, `kenak_restore_backup` | Backups στο `C:\kenak-ai-work\backups`· restore με `confirm=true` |
| `kenak_create_project` | Νέα μελέτη από πρότυπο (default: το κενό `KENAK.BLD`) με μετονομασία αρχείων |
| `kenak_snapshot_project`, `kenak_diff_snapshots`, `kenak_read_file` | Χαρτογράφηση δυαδικών αρχείων (Delphi ShortStrings σε cp1253) |

### 2.2 ΚΕΝΑΚ — εφαρμογή (Enka.exe)

| Tool | Τι κάνει |
|---|---|
| `kenak_open` | Ανοίγει μελέτη (ENKA) με αυτόματο backup· κλείνει ενημερωτικά «ΟΚ» (π.χ. «Δε βρέθηκε η μηχανή … ΤΕΕ») και τα αναφέρει στο `notices` |
| `kenak_app_status`, `kenak_windows`, `kenak_window_controls` | Τι τρέχει, ενεργό παράθυρο (Φύλλο Υπολογισμού, ΠΕΑ …), διάλογοι, controls |
| `kenak_ribbon`, `kenak_ribbon_click` | Όλες οι εντολές ribbon ανά ομάδα· posted click (και σε κρυφές καρτέλες, χωρίς ποντίκι) |
| `kenak_property_grid`, `kenak_property_set` | Φόρμες «ετικέτα \| τιμή» (Στοιχεία Κτιρίου: Πόλη, Κλιματική Ζώνη, Χρήση …) με OCR |
| `kenak_form_read`, `kenak_form_fill` | Κλασικές φόρμες με πεδία edit/combo/checkbox |
| `kenak_tree` | Δέντρο ζωνών/επιπέδων/χώρων του Φύλλου Υπολογισμού· επιλογή στοιχείου |
| `kenak_dialog_respond` | Απάντηση σε διάλογο (ΟΚ / Ναι / Όχι / Άκυρο, προαιρετικά κείμενο) |
| `kenak_backstage` | «Αρχείο»: λίστα, `item` (αριστερά), `sub_item` (δεξιά), `close` |
| `kenak_screenshot` | PNG του ΚΕΝΑΚ ή μιας φόρμας (και όταν καλύπτεται) |
| `kenak_close` | Κλείσιμο με απάντηση Ναι/Όχι στην αποθήκευση |

### 2.3 GCAD

| Tool | Τι κάνει |
|---|---|
| `gcad_status`, `gcad_launch` | Στιγμιότυπα GCAD (σχέδια, prompt, διάλογοι)· εκκίνηση με κλείσιμο της αρχικής σελίδας / ειδοποίησης ενημέρωσης |
| `gcad_command` | Πληκτρολόγηση στη γραμμή εντολών (`'_.ZOOM\n_E'`, `'_.LINE\n0,0\n10,0\n\n'`)· αν περιμένει απάντηση → `waiting_for_input` + prompt |
| `gcad_lisp` | Αποτίμηση LISP μέσα στο GCAD, αποτέλεσμα σε JSON |
| `gcad_open_drawing`, `gcad_new_drawing`, `gcad_save_drawing`, `gcad_close_drawing`, `gcad_activate_drawing` | Σχέδια (OPEN/NEW/QSAVE/SAVEAS/CLOSE με FILEDIA=0· διάλογοι αρχείων συμπληρώνονται) |
| `gcad_drawing_info` | Μεταβλητές, layers, blocks, XDATA apps (AUTOBUILD, FINETOTEE …), πλήθος οντοτήτων ανά τύπο/layer |
| `gcad_list_entities`, `gcad_get_entity` | Οντότητες με αναγνώσιμη γεωμετρία (μήκη, εμβαδά, κείμενα, τοίχοι 4M) ή πλήρες DXF + XDATA |
| `gcad_draw`, `gcad_modify`, `gcad_layer` | Σχεδίαση (line, polyline, rectangle, circle, arc, point, text, mtext, insert), αλλαγές, layers |
| `gcad_building_summary` | Αντικείμενα κτιρίου 4M ανά στάθμη (BUILD_FL###): τοίχοι (άξονας, μήκος, ύψος), ανοίγματα, κολώνες, δοκοί |
| `gcad_dialog_respond`, `gcad_screenshot` | Διάλογοι GCAD· PNG του παραθύρου |
| `gcad_com_setup` | Προαιρετικό: καταχώριση type library για COM (βλ. §4) |

Τυπική ροή: `kenak_find_projects` → `kenak_project_overview` → `kenak_read_tee_xml` (κέλυφος/ζώνες) →
`kenak_docs_search` (όρια ΚΕΝΑΚ για τη ζώνη) → `gcad_open_drawing` (σχέδιο της μελέτης) → `gcad_building_summary` →
`kenak_open` → `kenak_backstage(item='Ενημέρωση από Σχέδιο')` → … → `kenak_close`.

## 3. Τι επαληθεύτηκε ζωντανά (04–05/11/2026)

* ΚΕΝΑΚ: `Enka.exe "<μελέτη>.BLD"` ανοίγει τη μελέτη (κλάση `TEnkaServer`). Ribbon: posted clicks λειτουργούν (Κτιρίου →
  φόρμα «Στοιχεία Κτιρίου», Φύλλο Υπολογισμού → παράθυρο MDI). Backstage: ανοίγει **μόνο με πραγματικό κλικ** στο «Αρχείο»
  (το ΚΕΝΑΚ έρχεται μπροστά)· είναι παράθυρο `TFrameWindow`· τα στοιχεία του δέχονται posted clicks.
* GCAD: γραμμή εντολών = `Edit` (id 1104, ιστορικό· οι χαρακτήρες προωθούνται στην είσοδο) + `RICHEDIT50W` (id 1103,
  prompt «Command:»). SAVEAS ρωτά πρώτα «Έκδοση αρχείου … <A2018>:» και μετά το όνομα. NEW με FILEDIA=0 θέλει Enter
  για το πρότυπο `Gcad2K_GR.DWG`. Το «Αποθήκευση αλλαγών;» είναι διάλογος «4MCAD» (Ναι/Όχι/Άκυρο).
* Αρχεία: XML ΤΕΕ-ΚΕΝΑΚ (iso-8859-7), Senaria_Apot (cp1253 με λάθος δήλωση), `.rtf_dat` (πολλά RTF στη σειρά), Firebird 4
  (24 βιβλιοθήκες σε 1,7 s, από αντίγραφα).

## 4. Περιορισμοί / προσοχή

* **COM του GCAD (προαιρετικό):** ο installer του GCAD 24 δεν καταχωρίζει την type library του IntelliCAD
  (`IcadAuto.dll`, «IntelliCAD 11.1 Object Library»), οπότε το `Icad.Application` αποτυγχάνει με TYPE_E_LIBNOTREGISTERED.
  Τα εργαλεία `gcad_*` **δεν** το χρειάζονται. Αν το θέλεις για άλλα εργαλεία (π.χ. scripts), κάλεσε μία φορά
  `gcad_com_setup(action='register')` (μόνο για τον τρέχοντα χρήστη, HKCU, χωρίς admin· αναιρείται με `'unregister'`).
  Από διεργασία μέσα σε sandbox η καταχώριση δεν φτάνει στο GCAD (εικονικό registry) — ο MCP server τρέχει κανονικά.
* `gcad_command` / `gcad_lisp` ακυρώνουν εντολή σε εξέλιξη (Esc Esc) στο **ενεργό** σχέδιο του GCAD. Για πειράματα
  χρησιμοποίησε `gcad_new_drawing` — μην αλλάζεις σχέδια του χρήστη χωρίς να ρωτήσεις.
* Μόνο η ενότητα **ENKA** ανοίγει απευθείας· EPKA (Ενεργειακή Επιθεώρηση) / ENCY ανοίγουν από το KENAK Manager.
* Οι ετικέτες στηλών του XML ΤΕΕ δίνονται μόνο όπου επαληθεύτηκαν (`tee_labels.json`, με βαθμό βεβαιότητας)· οι
  υπόλοιπες μένουν `c<N>` — δεν μαντεύουμε.
* Η μηχανή υπολογισμών ΤΕΕ (`Nomis.exe`) δεν βρέθηκε σε αυτό το PC: το ΚΕΝΑΚ το αναφέρει κατά το άνοιγμα (`notices`).
* `kenak_property_grid` διαβάζει τις ορατές γραμμές (OCR)· γραμμές με spin-edit μπορεί να λείπουν — έλεγξε με `kenak_screenshot`.

## 5. Ανάπτυξη / δοκιμές

```powershell
cd C:\kenak-ai-work\kenak-mcp
.venv\Scripts\python -m pytest tests -q                       # unit + end-to-end (stdio) με την πραγματική εγκατάσταση ΚΕΝΑΚ
$env:KENAK_LIVE_GCAD="1"; .venv\Scripts\python -m pytest tests\test_live_gcad.py -q   # κρυφό GCAD μέσω COM, κλείνει στο τέλος
$env:KENAK_LIVE="1"; .venv\Scripts\python -m pytest tests\test_live_kenak.py -q       # ΚΕΝΑΚ σε αντίγραφο του παραδείγματος
```

Δομή: `server.py` (tools) · `config.py` · `kenak_projects.py` (κατάλογος ενοτήτων, μελέτες, backups) · `kenak_xml.py`
(XML ΤΕΕ-ΚΕΝΑΚ, ClientDataSet) · `tee_labels.json` · `fblib.py` (Firebird) · `docs.py` (PDF) · `discovery.py` ·
`kenak_app.py` (Enka.exe) · `winapp.py` (Win32) · `gcad_bridge.py` + `lisp/kmcp.lsp` (γραμμή εντολών + LISP) · `gcad.py` ·
`gcad_com.py` · από το adapt-mcp: `fsutil.py`, `rtf.py`, `exports.py`, `ocr.py`.
