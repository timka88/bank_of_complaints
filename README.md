# Complaint Bank

A small offline desktop app for storing, searching and reusing customs complaints. It was built for one person who writes appeals against customs-value decisions for logistics clients. Instead of digging through dozens of Word files, she gets a searchable archive where any old complaint can become the starting point for a new one in about a minute.

The interface is in Russian. Everything runs locally: there is no cloud, no account and no internet connection required.

## Live demo

Try the browser demo on GitHub Pages: **[timka88.github.io/bank_of_complaints](https://timka88.github.io/bank_of_complaints/)**

It opens with 5 fictional sample complaints and saves changes in your browser's `localStorage`. Search, filters, the template builder and statistics all work; Word export, version history and trash require the local desktop app.

## Features

- **Searchable archive.** Filter by declaration (ДТ) number or contract (spaces, slashes and dashes are ignored), free text, topic, client, customs post, documents analysed, result and date range. Results are paginated (5, 10, 15 or all per page).
- **Template builder.** Pick an old complaint and the app finds the parts that change from case to case: declaration number, registration date, decision date, contract number and date, applicant. Type the new values and they are replaced throughout the text. Replaced fragments are highlighted; leftovers from the old complaint are outlined. Custom find-and-replace rules can be added by selecting text.
- **Export to Word.** One click builds a `.docx`, saves it to `Documents/Банк жалоб/Экспорт` and opens it in Word or Pages. Existing files are never overwritten.
- **Outcome tracking and statistics.** Mark each complaint as won, lost or pending, and see the success rate overall, by topic and by customs post.
- **Version history and undo.** Every edit or deletion stores the previous version for 30 days. Any version can be previewed and restored, and deleted complaints can be brought back from the trash. A restore is itself undoable.
- **Daily backups.** A full copy of the database is written every day to `Documents/Банк жалоб/Резервные копии`, and the last 14 copies are kept.
- **Native window.** Packaged as a macOS `.app`: double-click to open, close the window to stop the server.

## Tech stack

| Layer | Tools |
|---|---|
| Backend | Python, FastAPI, Uvicorn, Pydantic |
| Storage | SQLite (standard library `sqlite3`) |
| Frontend | A single HTML file with vanilla JavaScript and CSS, no build step |
| Desktop window | pywebview (system WebKit) |
| Word export | python-docx |
| Packaging | PyInstaller |

## Project structure

```
main-mom.py            FastAPI server, database, history, backups, Word export, window
static/index-mom.html  The whole user interface
docs/index.html        Browser-only demo (GitHub Pages)
requirements.txt       Python dependencies
icon.icns / icon.png   App icon
Пересобрать.command    One-click build script for macOS
```

## Running from source

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pywebview
.venv/bin/python main-mom.py
```

This opens the app window. When run from source, the database is `complaints.db` next to `main-mom.py`. Interactive API docs are available at <http://127.0.0.1:8000/docs> while the app is running.

## Building the macOS app

PyInstaller builds for the CPU architecture and macOS version it runs on. To build an Intel (x86_64) app from an Apple Silicon Mac, use Rosetta:

```bash
softwareupdate --install-rosetta
arch -x86_64 /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 -m venv .venv-intel
arch -x86_64 .venv-intel/bin/pip install -r requirements.txt pywebview pyinstaller
```

Then run `Пересобрать.command`, or build directly:

```bash
arch -x86_64 .venv-intel/bin/pyinstaller --windowed --noconfirm \
  --name "Банк жалоб" --icon icon.icns \
  --add-data "static:static" --add-data "complaints.db:seed" \
  --collect-data docx main-mom.py
```

The result is `dist/Банк жалоб.app`. The app is unsigned, so on first launch open it with right-click → **Open**.

## Where data lives (packaged app)

| What | Location |
|---|---|
| Database | `~/Documents/Банк жалоб/complaints.db` |
| Daily backups | `~/Documents/Банк жалоб/Резервные копии/` |
| Word exports | `~/Documents/Банк жалоб/Экспорт/` |

On first launch the app copies a starter database bundled as `seed` into Documents. It never overwrites an existing database, so updating the app is just replacing the `.app`. Schema changes are applied by small migrations at startup.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/complaints` | List all complaints |
| POST | `/api/complaints` | Create a complaint |
| PUT | `/api/complaints/{id}` | Update (previous version goes to history) |
| DELETE | `/api/complaints/{id}` | Delete (recoverable for 30 days) |
| GET | `/api/complaints/{id}/history` | Previous versions |
| GET | `/api/trash` | Deleted complaints |
| POST | `/api/history/{hid}/restore` | Restore a version |
| POST | `/api/export` | Build a `.docx` and open it |

## Notes

- **Security.** The server listens on `127.0.0.1` only and has no authentication, so it is reachable from this computer alone. All SQL uses parameterised queries, and all user content is HTML-escaped before rendering.
- **Old macOS support.** The window uses the system WebKit, which on older Macs can be several Safari versions behind. The front end therefore avoids newer CSS and JavaScript features such as `light-dark()`, `??`, `matchAll` and flexbox `gap`, and falls back gracefully where `<dialog>` is missing. Any script error is shown in the status line under the title.
- **Private data.** Real complaints contain client names, contract and declaration numbers. Keep `*.db` files, backups and exports out of the repository (see `.gitignore`).
