"""
Банк жалоб — локальный сервер.

Что делает этот файл:
  1. Хранит жалобы в базе SQLite (файл complaints.db рядом с программой).
  2. Даёт API — набор адресов, через которые сайт читает и меняет жалобы:
        GET    /api/complaints        — список всех жалоб
        POST   /api/complaints        — добавить новую
        PUT    /api/complaints/{id}   — изменить существующую
        DELETE /api/complaints/{id}   — удалить
  3. Отдаёт саму страницу сайта (static/index-mom.html) по адресу /.

Запуск при разработке:   uvicorn main-mom:app --reload
Запуск как программа:    python main-mom.py   (сам откроет браузер)
Проверка API руками:     http://localhost:8000/docs
"""

import json
import sqlite3
import sys
import threading
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Пути к файлам
# ---------------------------------------------------------------------------
# Когда программа собрана в .exe через PyInstaller, файлы лежат не там,
# где обычно. sys.frozen = True означает «мы внутри .exe».
if getattr(sys, "frozen", False):
    # База лежит в «Документы/Банк жалоб», а не внутри приложения:
    # так её легко найти и скопировать, а приложение можно пересобирать,
    # не трогая данные.
    BASE_DIR = Path.home() / "Documents" / "Банк жалоб"
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    # А index-mom.html PyInstaller распаковывает во временную папку _MEIPASS.
    STATIC_DIR = Path(sys._MEIPASS) / "static"
else:
    BASE_DIR = Path(__file__).parent
    STATIC_DIR = BASE_DIR / "static"

DB_PATH = BASE_DIR / "complaints.db"
EXPORT_DIR = BASE_DIR / "Экспорт"          # сюда сохраняются жалобы в Word
BACKUP_DIR = BASE_DIR / "Резервные копии"  # ежедневные копии всей базы
HISTORY_DAYS = 30                          # сколько дней хранить старые версии жалоб
BACKUP_KEEP = 14                           # сколько ежедневных копий базы хранить

# При первом запуске собранного приложения кладём в «Документы» стартовую базу,
# которую упаковали внутрь приложения (флаг --add-data "complaints.db:seed").
# Если база там уже есть, её не трогаем — мамины жалобы не перезапишутся.
if getattr(sys, "frozen", False) and not DB_PATH.exists():
    SEED = Path(sys._MEIPASS) / "seed" / "complaints.db"
    if SEED.exists():
        shutil.copy2(SEED, DB_PATH)

# Все поля жалобы, кроме id. Порядок важен: он совпадает с колонками в SQL.
FIELDS = ["title", "topic", "date", "client", "opp",
          "contract", "dt", "docs", "res", "notes", "text"]


# ---------------------------------------------------------------------------
# Работа с базой данных
# ---------------------------------------------------------------------------
def get_db() -> sqlite3.Connection:
    """Открывает соединение с базой.

    row_factory = sqlite3.Row делает так, что строку из базы можно
    превратить в словарь: dict(row) -> {"id": ..., "title": ..., ...}
    """
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    """Создаёт таблицу при первом запуске. Если она уже есть — ничего не делает."""
    with get_db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS complaints (
                id       TEXT PRIMARY KEY,   -- уникальный номер жалобы
                title    TEXT NOT NULL,      -- название
                topic    TEXT,               -- тема
                date     TEXT,               -- дата в виде '2026-12-12'
                client   TEXT,               -- за кого писали
                opp      TEXT,               -- против кого
                contract TEXT,               -- номер контракта
                dt       TEXT,               -- номер декларации на товары (ДТ)
                docs     TEXT,               -- список документов в виде JSON-строки
                res      TEXT,               -- 'win' / 'lose' / 'wait'
                notes    TEXT,               -- заметки
                text     TEXT                -- полный текст жалобы
            )
        """)
        # МИГРАЦИЯ: если база создана старой версией программы, в ней нет
        # колонки dt. CREATE TABLE IF NOT EXISTS её не добавит (таблица уже есть),
        # поэтому проверяем список колонок и добавляем недостающую.
        # Так уже сохранённые жалобы не теряются.
        columns = [row["name"] for row in con.execute("PRAGMA table_info(complaints)")]
        if "dt" not in columns:
            con.execute("ALTER TABLE complaints ADD COLUMN dt TEXT DEFAULT ''")
        # ИСТОРИЯ: перед каждым изменением или удалением сюда кладётся
        # прежняя версия жалобы целиком (JSON), чтобы её можно было вернуть.
        con.execute("""
            CREATE TABLE IF NOT EXISTS history (
                hid          INTEGER PRIMARY KEY AUTOINCREMENT,
                complaint_id TEXT NOT NULL,
                saved_at     TEXT NOT NULL,   -- когда сохранена копия, '2026-12-15T22:17:05'
                action       TEXT NOT NULL,   -- 'edit' / 'delete' / 'restore'
                data         TEXT NOT NULL    -- прежняя версия жалобы (JSON)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS history_cid ON history(complaint_id)")
        # Старше HISTORY_DAYS дней — удаляем, чтобы база не разрасталась.
        old = (datetime.now() - timedelta(days=HISTORY_DAYS)).isoformat(timespec="seconds")
        con.execute("DELETE FROM history WHERE saved_at < ?", (old,))
    # «with get_db() as con» сам делает commit в конце блока,
    # но соединение НЕ закрывает — закрываем вручную.
    con.close()


def row_to_dict(row: sqlite3.Row) -> dict:
    """Строка из базы -> словарь для сайта.

    В SQLite нет типа «список», поэтому docs хранится как текст
    '["Прайс-лист", "Ведомость"]'. json.loads превращает его обратно в список.
    """
    item = dict(row)
    item["docs"] = json.loads(item["docs"] or "[]")
    item["dt"] = item.get("dt") or ""
    return item


def save_history(con: sqlite3.Connection, complaint_id: str, action: str) -> bool:
    """Кладёт текущую версию жалобы в историю. False — если такой жалобы нет."""
    row = con.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone()
    if row is None:
        return False
    con.execute(
        "INSERT INTO history (complaint_id, saved_at, action, data) VALUES (?, ?, ?, ?)",
        (complaint_id, datetime.now().isoformat(timespec="seconds"), action,
         json.dumps(row_to_dict(row), ensure_ascii=False)),
    )
    return True


def backup_db() -> None:
    """Копия всей базы раз в день: «Резервные копии/complaints-2026-12-15.db».
    Хранит последние BACKUP_KEEP копий. sqlite3.backup копирует базу безопасно,
    даже если в этот момент в неё что-то записывается."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / f"complaints-{datetime.now():%Y-%m-%d}.db"
    if not target.exists():
        src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(target)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
    copies = sorted(BACKUP_DIR.glob("complaints-*.db"))
    for old in copies[:-BACKUP_KEEP]:
        old.unlink()


def backup_loop() -> None:
    """Фоновый поток: проверяет раз в час, сделана ли сегодняшняя копия."""
    while True:
        try:
            backup_db()
        except Exception as e:                      # копия не должна ронять программу
            print("Резервная копия не удалась:", e)
        time.sleep(3600)


# ---------------------------------------------------------------------------
# Модель данных
# ---------------------------------------------------------------------------
class Complaint(BaseModel):
    """Так выглядит жалоба, которую присылает сайт.

    Pydantic сам проверит типы: если сайт пришлёт, например, docs не списком,
    FastAPI ответит ошибкой 422 и не пустит кривые данные в базу.
    Значения после «=» — значения по умолчанию, если поле не прислали.
    """
    id: str
    title: str
    topic: str = ""
    date: str = ""
    client: str = ""
    opp: str = ""
    contract: str = ""
    dt: str = ""
    docs: list[str] = []
    res: str = "wait"
    notes: str = ""
    text: str = ""


def complaint_values(c: Complaint) -> list:
    """Превращает жалобу в список значений для SQL-запроса (в порядке FIELDS)."""
    data = c.model_dump()
    # ensure_ascii=False — чтобы русские буквы хранились как есть, а не Р...
    data["docs"] = json.dumps(data["docs"], ensure_ascii=False)
    return [data[f] for f in FIELDS]


# ---------------------------------------------------------------------------
# Приложение и эндпоинты
# ---------------------------------------------------------------------------
app = FastAPI(title="Банк жалоб")
init_db()
threading.Thread(target=backup_loop, daemon=True).start()


@app.get("/")
def home():
    """Главная страница — наш сайт."""
    return FileResponse(STATIC_DIR / "index-mom.html",
                    headers={"Cache-Control": "no-cache"})


@app.get("/api/complaints")
def list_complaints() -> list[dict]:
    """Все жалобы, новые сверху."""
    con = get_db()
    rows = con.execute("SELECT * FROM complaints ORDER BY date DESC").fetchall()
    con.close()
    return [row_to_dict(r) for r in rows]


@app.post("/api/complaints", status_code=201)
def create_complaint(c: Complaint) -> dict:
    """Добавить новую жалобу. 201 = «создано»."""
    con = get_db()
    try:
        with con:
            # Знаки ? — это места для значений. SQLite сам безопасно их подставит.
            # НИКОГДА не собирай SQL через f-строку из данных пользователя:
            # это SQL-инъекция — через поле формы можно выполнить свой SQL.
            con.execute(
                f"INSERT INTO complaints (id, {', '.join(FIELDS)}) "
                f"VALUES ({', '.join('?' * (len(FIELDS) + 1))})",
                [c.id, *complaint_values(c)],
            )
            # (f-строка выше безопасна: в неё попадают только названия колонок
            #  из нашего списка FIELDS, а не то, что прислал пользователь.)
    except sqlite3.IntegrityError:
        # PRIMARY KEY не даёт добавить две жалобы с одним id.
        raise HTTPException(status_code=409, detail="Жалоба с таким id уже есть")
    finally:
        con.close()
    return c.model_dump()


@app.put("/api/complaints/{complaint_id}")
def update_complaint(complaint_id: str, c: Complaint) -> dict:
    """Изменить жалобу целиком."""
    if c.id != complaint_id:
        raise HTTPException(status_code=400, detail="id в адресе и в данных не совпадают")
    con = get_db()
    with con:
        save_history(con, complaint_id, "edit")   # сначала запоминаем, как было
        cur = con.execute(
            f"UPDATE complaints SET {', '.join(f + ' = ?' for f in FIELDS)} WHERE id = ?",
            [*complaint_values(c), complaint_id],
        )
    con.close()
    # rowcount — сколько строк реально изменилось. 0 = такой жалобы нет.
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Жалоба не найдена")
    return c.model_dump()


@app.delete("/api/complaints/{complaint_id}", status_code=204)
def delete_complaint(complaint_id: str) -> None:
    """Удалить жалобу. 204 = «готово, ответ пустой»."""
    con = get_db()
    with con:
        save_history(con, complaint_id, "delete")
        cur = con.execute("DELETE FROM complaints WHERE id = ?", (complaint_id,))
    con.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Жалоба не найдена")


# ---------------------------------------------------------------------------
# История версий и корзина
# ---------------------------------------------------------------------------
def history_item(r: sqlite3.Row) -> dict:
    d = json.loads(r["data"])
    return {"hid": r["hid"], "saved_at": r["saved_at"], "action": r["action"], "version": d}


@app.get("/api/complaints/{complaint_id}/history")
def complaint_history(complaint_id: str) -> list[dict]:
    """Прежние версии жалобы, новые сверху."""
    con = get_db()
    rows = con.execute("SELECT * FROM history WHERE complaint_id = ? ORDER BY hid DESC",
                       (complaint_id,)).fetchall()
    con.close()
    return [history_item(r) for r in rows]


@app.get("/api/trash")
def trash() -> list[dict]:
    """Удалённые жалобы: последняя сохранённая версия тех, кого больше нет в базе."""
    con = get_db()
    rows = con.execute("""
        SELECT * FROM history h
        WHERE action = 'delete'
          AND hid = (SELECT MAX(hid) FROM history WHERE complaint_id = h.complaint_id)
          AND complaint_id NOT IN (SELECT id FROM complaints)
        ORDER BY hid DESC""").fetchall()
    con.close()
    return [history_item(r) for r in rows]


@app.post("/api/history/{hid}/restore")
def restore_version(hid: int) -> dict:
    """Возвращает жалобу к выбранной версии. Текущая версия перед этим тоже
    сохраняется в историю — так восстановление можно отменить."""
    con = get_db()
    row = con.execute("SELECT * FROM history WHERE hid = ?", (hid,)).fetchone()
    if row is None:
        con.close()
        raise HTTPException(status_code=404, detail="Версия не найдена")
    c = Complaint(**json.loads(row["data"]))
    with con:
        if save_history(con, c.id, "restore"):        # жалоба есть — обновляем
            con.execute(f"UPDATE complaints SET {', '.join(f + ' = ?' for f in FIELDS)} WHERE id = ?",
                        [*complaint_values(c), c.id])
        else:                                         # была удалена — создаём заново
            con.execute(f"INSERT INTO complaints (id, {', '.join(FIELDS)}) "
                        f"VALUES ({', '.join('?' * (len(FIELDS) + 1))})",
                        [c.id, *complaint_values(c)])
    con.close()
    return c.model_dump()


# ---------------------------------------------------------------------------
# Экспорт жалобы в Word
# ---------------------------------------------------------------------------
class ExportRequest(BaseModel):
    """Что присылает сайт: текст жалобы (уже с подставленными полями) и подсказки для имени файла."""
    text: str
    dt: str = ""
    title: str = ""


def safe_name(s: str) -> str:
    """Имя файла без символов, которые нельзя использовать в macOS и Windows."""
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', "-", s).strip(" .-")
    return s[:80] or "Жалоба"


def build_docx(text: str, path: Path) -> None:
    """Собирает .docx: шапка с адресатом справа, заголовок по центру, остальное по ширине."""
    from docx import Document                     # импорт здесь: библиотека нужна только для экспорта
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, Cm

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Times New Roman"
    st.font.size = Pt(12)
    st.paragraph_format.space_after = Pt(0)
    for s in doc.sections:
        s.left_margin, s.right_margin = Cm(3), Cm(1.5)
        s.top_margin = s.bottom_margin = Cm(2)

    lines = [ln.strip() for ln in text.replace("\r", "").split("\n")]
    # Шапка — всё до строки «Жалоба»/«ПРЕТЕНЗИЯ»; если такой строки нет, шапки нет.
    title_i = next((i for i, ln in enumerate(lines)
                    if re.match(r"^(жалоба|претензия)\b", ln, re.I)), None)
    prev_empty = False
    for i, ln in enumerate(lines):
        if not ln:                                 # несколько пустых строк подряд — одна
            if not prev_empty:
                doc.add_paragraph()
            prev_empty = True
            continue
        prev_empty = False
        p = doc.add_paragraph(ln)
        if title_i is not None and i < title_i:
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        elif i == title_i:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            for r in p.runs:
                r.bold = True
        else:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Cm(1.25)
    doc.save(path)


def open_file(path: Path) -> None:
    """Открывает файл программой по умолчанию (Word или Pages)."""
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif sys.platform == "win32":
        import os
        os.startfile(str(path))


@app.post("/api/export")
def export_docx(req: ExportRequest) -> dict:
    """Сохраняет жалобу в «Экспорт/ДТ ....docx» и открывает её. Старые файлы не перезаписывает."""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Пустой текст")
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    base = safe_name("ДТ " + req.dt.replace("/", "-") if req.dt else req.title)
    path = EXPORT_DIR / f"{base}.docx"
    n = 2
    while path.exists():                           # «ДТ ... (2).docx», «(3)» и т.д.
        path = EXPORT_DIR / f"{base} ({n}).docx"
        n += 1
    build_docx(req.text, path)
    open_file(path)
    return {"path": str(path), "name": path.name}


# ---------------------------------------------------------------------------
# Запуск как обычной программы:  python main-mom.py   или   БанкЖалоб.exe
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn
    import webview

    # Сервер работает в отдельном потоке: главный поток нужен окну.
    config = uvicorn.Config(app, host="127.0.0.1", port=8000, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()

    # Ждём, пока сервер поднимется, иначе окно откроет пустую страницу.
    for _ in range(200):          # не дольше 10 секунд
        if server.started:
            break
        time.sleep(0.05)

    webview.create_window("Банк жалоб", "http://127.0.0.1:8000",
                          width=1400, height=900, min_size=(900, 600))
    webview.start()               # программа ждёт, пока окно открыто

    server.should_exit = True     # окно закрыли — останавливаем сервер
