import os
import sqlite3
from datetime import datetime
from typing import Optional
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from google import genai
from google.genai import types

app = FastAPI(title="Salon Schnittpunkt - Barrierefreie Sprach-Terminbuchung")

DB_PATH = os.environ.get("DB_PATH", "termine.db")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lang TEXT NOT NULL,
            user_name TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL,
            service TEXT NOT NULL,
            date TEXT NOT NULL,
            time TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'confirmed',
            created_at TEXT NOT NULL
        )
    """)
    c.execute("PRAGMA table_info(appointments)")
    columns = [row[1] for row in c.fetchall()]
    if "user_name" not in columns:
        c.execute("ALTER TABLE appointments ADD COLUMN user_name TEXT NOT NULL DEFAULT ''")
    conn.commit()
    conn.close()


init_db()


class ExplainRequest(BaseModel):
    lang: str
    step: int
    user_name: Optional[str] = None
    category: Optional[str] = None
    service: Optional[str] = None
    date: Optional[str] = None
    time: Optional[str] = None


class BookingRequest(BaseModel):
    lang: str
    user_name: Optional[str] = ""
    category: str
    service: str
    date: str
    time: str


WEEKDAYS_BY_LANG = {
    "de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
    "hr": ["ponedjeljak", "utorak", "srijeda", "četvrtak", "petak", "subota", "nedjelja"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "it": ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
}


def format_date_with_weekday(date_str: Optional[str], lang: str) -> str:
    if not date_str:
        return ""
    clean = date_str.strip()
    dt = None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(clean, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        return clean

    lang_key = lang if lang in WEEKDAYS_BY_LANG else "de"
    weekday_name = WEEKDAYS_BY_LANG[lang_key][dt.weekday()]
    formatted_date = dt.strftime("%d.%m.%Y")
    return f"{weekday_name}, {formatted_date}"


FALLBACK_TEXTS = {
    "de": {
        0: "Willkommen beim Salon Schnittpunkt. Diese App hilft Ihnen Schritt für Schritt bei der Terminbuchung und liest Ihnen alles laut vor. Tippen Sie jetzt einfach auf Ihre Sprache.",
        1: "Willkommen im Salon Schnittpunkt. Bitte wählen Sie zuerst aus, ob der Termin für Damen oder für Herren ist. Tippen Sie dazu einfach auf eine der beiden großen Tasten.",
        2: "Sie haben {category} gewählt. Bitte wählen Sie jetzt die gewünschte Leistung aus, zum Beispiel Waschen und Schneiden oder Färben.",
        3: "Sehr gut. Wählen Sie nun im Kalender Ihren Wunschtag aus. Sie können oben auch das Jahr und den Monat wechseln.",
        4: "Sie haben den {date} gewählt. Bitte tippen Sie jetzt auf Ihre Wunsch-Uhrzeit.",
        5: "Fast geschafft! Sie möchten einen Termin für {category}, {service}, am {date} um {time} Uhr buchen. Bitte geben Sie Ihren Namen ein und bestätigen Sie mit Ja oder tippen Sie auf Nein zum Abbrechen.",
        6: "Vielen Dank! Ihr Termin am {date} um {time} Uhr wurde erfolgreich eingetragen. Wir freuen uns auf Ihren Besuch!"
    },
    "hr": {
        0: "Dobrodošli u salon Schnittpunkt. Ova aplikacija vam korak po korak pomaže rezervirati termin i sve vam čita naglas.",
        1: "Molimo odaberite je li termin za žene ili za muškarce.",
        2: "Odabrali ste {category}. Sada odaberite željenu uslugu.",
        3: "Odaberite godinu, mjesec i dan u kalendaru.",
        4: "Odabrali ste {date}. Sada dodirnite željeno vrijeme.",
        5: "Skoro gotovo! Želite rezervirati termin za {category}, {service}, {date} u {time} sati. Upišite ime i potvrdite s Da.",
        6: "Hvala vam! Vaš termin {date} u {time} sati je spremljen."
    },
    "en": {
        0: "Welcome to Salon Schnittpunkt. Tap your language to start.",
        1: "Choose whether the appointment is for Women or Men.",
        2: "You selected {category}. Please choose a service.",
        3: "Select year, month, and day in the calendar.",
        4: "You selected {date}. Please choose a time slot.",
        5: "Almost done! Please enter your name and confirm with Yes.",
        6: "Thank you! Your appointment on {date} at {time} is confirmed."
    },
    "it": {
        0: "Benvenuti al Salone Schnittpunkt. Tocca la lingua per iniziare.",
        1: "Scegli se l'appuntamento è per Donna o Uomo.",
        2: "Hai scelto {category}. Scegli un servizio.",
        3: "Seleziona anno, mese e giorno nel calendario.",
        4: "Hai scelto {date}. Scegli un orario.",
        5: "Quasi fatto! Inserisci il tuo nome e conferma con Sì.",
        6: "Grazie! Il tuo appuntamento del {date} alle {time} è confermato."
    }
}

LANG_NAMES = {
    "de": "Deutsch (German)",
    "hr": "Kroatisch (Croatian)",
    "en": "Englisch (English)",
    "it": "Italienisch (Italian)"
}


def build_fallback(req: ExplainRequest, date_with_day: str) -> str:
    lang = req.lang if req.lang in FALLBACK_TEXTS else "de"
    tpl = FALLBACK_TEXTS[lang].get(req.step, FALLBACK_TEXTS[lang][1])
    return tpl.format(
        category=req.category or "",
        service=req.service or "",
        date=date_with_day,
        time=req.time or ""
    )


SALON_HTML = """<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Salon Schnittpunkt – Gebuchte Termine</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #f1f5f9; color: #0f172a; margin: 0; padding: 24px; }
    .wrap { max-width: 980px; margin: 0 auto; }
    .top { margin-bottom: 14px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
    .top a { color: #0f4c81; font-weight: 700; text-decoration: none; background: #e0f2fe; padding: 8px 14px; border-radius: 10px; }
    .card { background: #ffffff; border-radius: 18px; padding: 22px; box-shadow: 0 4px 14px rgba(15, 23, 42, 0.08); }
    .header { background: #0f172a; color: #fff; border-radius: 16px; padding: 20px 24px; display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
    .header h1 { margin: 0; font-size: 26px; }
    .btn-refresh { background: #0ea5e9; color: #fff; border: none; padding: 10px 16px; border-radius: 10px; font-weight: 700; cursor: pointer; font-size: 16px; }
    table { width: 100%; border-collapse: collapse; font-size: 17px; }
    th, td { text-align: left; padding: 14px 12px; border-bottom: 1px solid #e2e8f0; }
    th { color: #334155; font-weight: 800; }
    .badge-lang { background: #e2e8f0; color: #0f172a; font-weight: 800; padding: 4px 10px; border-radius: 999px; font-size: 14px; }
    .btn-cancel { background: #fee2e2; color: #b91c1c; border: 1.5px solid #fca5a5; padding: 8px 14px; border-radius: 10px; font-weight: 700; cursor: pointer; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <a href="/">&larr; Zurück zur Kunden-Ansicht</a>
      <span>Übersicht für das Salon-Team</span>
    </div>
    <div class="card">
      <div class="header">
        <h1>Salon Schnittpunkt – Gebuchte Termine</h1>
        <button class="btn-refresh" onclick="loadAppointments()">&#8635; Aktualisieren</button>
      </div>
      <table>
        <thead>
          <tr>
            <th>Datum</th>
            <th>Uhrzeit</th>
            <th>Kunde / Name</th>
            <th>Bereich</th>
            <th>Leistung</th>
            <th>Sprache</th>
            <th>Aktion</th>
          </tr>
        </thead>
        <tbody id="appointments-body">
          <tr><td colspan="7">Lade Termine...</td></tr>
        </tbody>
      </table>
    </div>
  </div>
  <script>
    function escapeHtml(s) {
      return String(s || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
    }
    async function loadAppointments() {
      const tbody = document.getElementById("appointments-body");
      try {
        const res = await fetch("/api/appointments");
        const data = await res.json();
        const rows = data.appointments || [];
        if (!rows.length) {
          tbody.innerHTML = "<tr><td colspan=\"7\">Keine gebuchten Termine vorhanden.</td></tr>";
          return;
        }
        tbody.innerHTML = rows.map(r => `
          <tr>
            <td><strong>${escapeHtml(r.date_with_weekday || r.date)}</strong></td>
            <td><strong>${escapeHtml(r.time)} Uhr</strong></td>
            <td><strong>${escapeHtml(r.user_name || "–")}</strong></td>
            <td>${escapeHtml(r.category)}</td>
            <td>${escapeHtml(r.service)}</td>
            <td><span class="badge-lang">${escapeHtml((r.lang || "de").toUpperCase())}</span></td>
            <td><button class="btn-cancel" onclick="cancelAppointment(${r.id})">Stornieren</button></td>
          </tr>
        `).join("");
      } catch (e) {
        tbody.innerHTML = "<tr><td colspan=\"7\">Fehler beim Laden der Termine.</td></tr>";
      }
    }
    async function cancelAppointment(id) {
      await fetch(`/api/appointments/${id}`, { method: "DELETE" });
      loadAppointments();
    }
    loadAppointments();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def get_index():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()


@app.get("/salon", response_class=HTMLResponse)
async def get_salon():
    if os.path.exists("salon.html"):
        with open("salon.html", "r", encoding="utf-8") as f:
            return f.read()
    return SALON_HTML


@app.post("/api/explain")
async def api_explain(req: ExplainRequest):
    lang = req.lang if req.lang in LANG_NAMES else "de"
    date_with_day = format_date_with_weekday(req.date, lang)
    fallback_text = build_fallback(req, date_with_day)

    if not GEMINI_API_KEY:
        return JSONResponse({"text": fallback_text, "source": "fallback"})

    step_descriptions = {
        0: "Startseite (Sprachauswahl): Erkläre kurz, wie die App funktioniert.",
        1: "Schritt 1 von 5: Auswahl ob Damen- oder Herrenfriseur.",
        2: f"Schritt 2 von 5: Auswahl der Friseur-Leistung (gewählt: {req.category}).",
        3: f"Schritt 3 von 5: Auswahl von Jahr, Monat und Tag im Kalender.",
        4: f"Schritt 4 von 5: Auswahl der Uhrzeit (Datum: {date_with_day}).",
        5: f"Schritt 5 von 5: Namenseingabe und Bestätigung für {req.category}, {req.service}, {date_with_day}, {req.time}.",
        6: f"Buchung abgeschlossen für {req.user_name or ''} am {date_with_day} um {req.time} Uhr."
    }

    prompt = f"""
Du bist ein freundlicher Sprach-Assistent für "Salon Schnittpunkt".
Antworte in {LANG_NAMES[lang]} in 2 kurzen Sätzen ohne Emojis oder Markdown.
Wenn ein Datum vorhanden ist, nutze "{date_with_day}".
Zustand: {step_descriptions.get(req.step, step_descriptions[1])}
"""

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(temperature=0.3, max_output_tokens=160),
        )
        text = (response.text or "").strip() or fallback_text
        return JSONResponse({"text": text, "source": "gemini"})
    except Exception:
        return JSONResponse({"text": fallback_text, "source": "fallback"})


@app.get("/api/booked-slots")
async def get_booked_slots(date: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT time FROM appointments WHERE date = ? AND status = 'confirmed'", (date,))
    rows = c.fetchall()
    conn.close()
    return JSONResponse({"date": date, "booked": [r[0] for r in rows]})


@app.get("/api/appointments")
async def list_appointments():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM appointments ORDER BY date ASC, time ASC, id DESC")
    rows = []
    for r in c.fetchall():
        item = dict(r)
        item["date_with_weekday"] = format_date_with_weekday(item.get("date"), item.get("lang", "de"))
        rows.append(item)
    conn.close()
    return JSONResponse({"appointments": rows})


@app.post("/api/appointments")
async def create_appointment(booking: BookingRequest):
    user_name = (booking.user_name or "").strip()
    if not user_name:
        raise HTTPException(status_code=400, detail="Bitte geben Sie Ihren Namen ein.")

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "SELECT id FROM appointments WHERE date = ? AND time = ? AND status = 'confirmed'",
        (booking.date, booking.time)
    )
    if c.fetchone():
        conn.close()
        raise HTTPException(status_code=409, detail="Dieser Termin ist bereits vergeben.")

    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        """
        INSERT INTO appointments (lang, user_name, category, service, date, time, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?)
        """,
        (booking.lang, user_name, booking.category, booking.service, booking.date, booking.time, now_iso)
    )
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    return JSONResponse({"id": new_id, "status": "confirmed"})


@app.delete("/api/appointments/{appointment_id}")
async def delete_appointment(appointment_id: int):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM appointments WHERE id = ?", (appointment_id,))
    conn.commit()
    conn.close()
    return JSONResponse({"deleted": appointment_id})
