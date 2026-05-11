# FocusPet — Project Overview

Complete technical documentation of the architecture, tools, AI algorithms, and how every piece connects.

---

## Table of Contents

1. [What the App Does](#1-what-the-app-does)
2. [Technology Stack](#2-technology-stack)
3. [File Structure](#3-file-structure)
4. [Backend — File by File](#4-backend--file-by-file)
5. [Frontend — File by File](#5-frontend--file-by-file)
6. [Database Models](#6-database-models)
7. [Request Flow — How a Page Load Works](#7-request-flow--how-a-page-load-works)
8. [AI Algorithms — In Detail](#8-ai-algorithms--in-detail)
9. [Gamification System](#9-gamification-system)
10. [Frontend ↔ Backend Contract](#10-frontend--backend-contract)
11. [Key Internal Helpers](#11-key-internal-helpers)
12. [How Everything Connects — End to End](#12-how-everything-connects--end-to-end)

---

## 1. What the App Does

FocusPet is a **local, single-user task manager** built around three ideas:

- **Planning** — Create tasks with deadlines and effort estimates; set up study plans that automatically spread study hours across your available weekdays.
- **AI guidance** — A forecasting engine predicts how loaded each upcoming day will be (0–10 scale) and flags which tasks carry the most scheduling risk. A separate organizer algorithm suggests redistributing tasks to reduce overloading.
- **Gamification** — Completing tasks earns points; consistent daily completion builds a streak. Points unlock pet moods that create a subtle behavioral feedback loop.

The app runs entirely offline. There is no authentication, no cloud dependency, and no external API calls. All data lives in a single SQLite file (`focuspet.db`).

---

## 2. Technology Stack

### Backend

| Tool | Version | Role |
|---|---|---|
| **Python** | 3.10+ | Language |
| **FastAPI** | ≥ 0.110 | Web framework — routes, JSON API, form handling |
| **Uvicorn** | ≥ 0.27 | ASGI server that runs FastAPI |
| **SQLAlchemy** | ≥ 2.0 | ORM (Object-Relational Mapper) — Python classes map to SQLite tables |
| **SQLite** | built-in | Embedded database, stored as `focuspet.db` |
| **Jinja2** | ≥ 3.1 | HTML templating engine — server renders full pages |
| **Pydantic** | bundled with FastAPI | Validates JSON request bodies |
| **python-multipart** | ≥ 0.0.9 | Parses HTML form submissions |

### AI / Data Science

| Tool | Version | Role |
|---|---|---|
| **NumPy** | ≥ 1.26 | Array math, clipping, blending forecasts |
| **Pandas** | ≥ 2.1 | Time-series grouping, day-of-week averages, DataFrame sorting |
| **scikit-learn** | ≥ 1.4 | `Ridge` regression — trend component of the forecast |
| **statsmodels** | ≥ 0.14 | `SimpleExpSmoothing` — short-term exponential smoothing (optional, activates with ≥14 days of history) |

### Frontend

| Tool | How it's included | Role |
|---|---|---|
| **HTML5 / CSS3** | Written directly | Structure and styling |
| **Vanilla JavaScript (ES2020)** | `static/app.js` | Forecast coloring, organizer panel, edit toggle |
| **Phosphor Icons** | CDN (`unpkg.com`) | Icon library — the dog logo uses `ph-duotone ph-dog` |
| **No frontend framework** | — | No React, Vue, or Svelte. Every page is rendered server-side by Jinja2 |

---

## 3. File Structure

```
Proyecto-Integrador/
│
├── main.py                  # FastAPI app — all routes, business logic, helpers
├── database.py              # SQLAlchemy engine + session factory
├── models.py                # ORM table definitions (Task, StudyPlan, DailyConfig)
├── requirements.txt         # Python dependencies
├── focuspet.db              # SQLite database (auto-created at startup, not committed)
│
├── ai/
│   ├── __init__.py                  # Package marker
│   ├── forecasting.py               # Load forecast + per-task risk evaluation
│   ├── organizador.py               # Task redistribution algorithm
│   └── planificador_estudio.py      # Study session distribution logic
│
├── static/
│   ├── app.js               # Client-side JS (forecast colours, organizer panel)
│   └── style.css            # All CSS — dark theme, calendar, task cards, gamification
│
└── templates/
    ├── base.html                    # Shared layout: header, nav, pet, metrics
    ├── calendario.html              # Monthly calendar grid
    ├── lista.html                   # Daily task list with CRUD
    ├── planificacion.html           # Study plan management
    └── partials/
        └── logo.html                # Phosphor dog icon snippet
```

---

## 4. Backend — File by File

### `database.py`

Creates the SQLAlchemy engine and session. The only non-obvious line is:

```python
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
```

SQLite by default only allows access from the thread that created the connection. FastAPI uses a thread pool (multiple threads handle requests concurrently), so `check_same_thread=False` is required to avoid runtime errors.

`get_db()` is a FastAPI **dependency** — a generator function that opens a session before a request and closes it after, regardless of success or failure. Every route that needs the database declares `db: Session = Depends(get_db)` and FastAPI injects it automatically.

---

### `models.py`

Defines three SQLAlchemy ORM models. Each class maps to a SQLite table. Columns added after the initial table creation (because SQLAlchemy's `create_all` only creates missing tables, never alters existing ones) are added via `ALTER TABLE` in `main.py`'s startup event.

**`Task`** — A single unit of work.
- `fecha`: the planned date
- `dificultad`: 1–5, used by the risk scorer and the organizer
- `duracion_minutos`: effort estimate, the main input to the load forecast
- `completada`: boolean; toggling this is what earns points
- `is_estudio`: integer flag (0/1); marks auto-generated study session tasks

**`StudyPlan`** — A multi-day study schedule.
- `horas_totales`: total hours to study for this subject
- `dias_disponibles`: JSON list of weekday integers (0=Mon … 6=Sun) when the user is available
- `dias_excluidos`: JSON list of ISO date strings to skip (holidays, etc.)
- `sesiones_completadas`: JSON list of ISO dates that are either completed or manually committed (budget changed by the user)
- `activo`: soft-delete flag; deleted plans keep their rows in the DB

**`DailyConfig`** — One row per day, storing the minute budget.
- `fecha` is the primary key (one config per day)
- `minutos_objetivo`: how many minutes of study are planned (set automatically from StudyPlan or manually)
- `minutos_completados`: actual minutes recorded when the user clicks "Completar" on the study task

---

### `main.py`

The entire application lives here. It is organized into:

**Startup migration** — `startup_crear_tablas()` runs on every server start. It calls `create_all()` to create missing tables, then tries to `ALTER TABLE` to add columns that were added after the initial schema. The `try/except` silently ignores "column already exists" errors.

**Pure calculation functions** (no DB access):
- `puntos_totales_usuario` — sums `10 + dificultad*2` for every completed Task
- `racha_actual` — counts consecutive days ending today with at least one completed task
- `nivel_mascota` — maps a point total to a CSS class, level name, and flavor text

**Helper functions** (DB access, no HTTP):
- `contexto_nav` — assembles all header data (points, streak, pet level, weekly forecast) into a dict that every template receives
- `_media_forecast_semana_proxima` — calculates the 0–10 average load for the next 7 days using direct intensity formula (bypasses the AI model to avoid its neutral prior)
- `_sincronizar_tasks_estudio` — the single source of truth for study task rows; deletes all non-completed future study tasks and recreates one per DailyConfig budget row
- `_recalcular_daily_config` — wipes all uncommitted DailyConfig rows and rebuilds from active StudyPlans; calls `_sincronizar_tasks_estudio` at the end
- `_redistribuir_planes` — after a session is committed or completed, recalculates remaining hours and updates future DailyConfig rows; preserves committed rows; calls `_sincronizar_tasks_estudio` at the end

**HTML view routes** (return full rendered pages):
- `GET /` — redirects to `/calendario`
- `GET /calendario` — monthly grid with tasks and budget badges
- `GET /lista` — daily task list with CRUD and progress bar
- `GET /planificacion` — study plan management and session table

**Form action routes** (POST → 303 redirect, prevents resubmit on browser refresh):
- `POST /tareas/nueva` — creates a Task
- `POST /tareas/{id}/editar` — updates a Task; redirects to the new date if it changed
- `POST /tareas/{id}/borrar` — deletes a Task
- `POST /tareas/{id}/toggle-completado` — marks done/undone; if undoing a study session, clears `minutos_completados` and redistributes
- `POST /tareas/{id}/completar-estudio` — records actual study minutes, marks the date as committed in the plan, redistributes remaining hours
- `POST /lista/config-dia` — saves a daily minute objective; redistributes if the date belongs to a plan
- `POST /planificacion/nueva` — creates a StudyPlan and rebuilds DailyConfig
- `POST /planificacion/{id}/borrar` — deletes all DailyConfig and study Task rows for the plan's dates, then soft-deletes the plan

**JSON API routes** (called by `app.js`, not the browser directly):
- `GET /api/forecast` — runs the AI forecast and returns load + risk per task
- `GET /api/organizar` — runs the redistribution algorithm and returns a suggested plan
- `POST /api/organizar/aplicar` — applies the suggested plan by updating Task dates in the DB

---

## 5. Frontend — File by File

### `templates/base.html`

The shared layout that all pages extend. Contains:
- `<head>` with CSS links (Phosphor Icons CDN + local `style.css?v={{ static_ver }}`)
- The sticky header with the pet icon, points chip, streak chip, and the "Semana próx." forecast chip
- The level progress bar (filled by CSS `width` calculated in Jinja2)
- The navigation buttons (Calendario / Lista del día / Planificación / Organizar mis tareas)
- `{% block content %}` placeholder where child templates inject their content
- The `#organizer-panel` div (always present but hidden; filled by `app.js`)
- `<script src="/static/app.js?v={{ static_ver }}">` at the bottom

The `?v={{ static_ver }}` cache-busting appended to static URLs is a timestamp computed once at server startup (`_STATIC_VER = str(int(time.time()))`). Every restart forces browsers to fetch fresh CSS and JS.

### `templates/calendario.html`

Extends `base.html`. Renders a `<table>` where each `<td>` is a calendar day. Key attributes on each cell:

```html
<td class="celdia" data-date="YYYY-MM-DD">
```

`data-date` is read by `app.js` to match forecast API results to the correct cell and apply color classes (`cal-rojo`, `cal-amarillo`, `cal-verde`).

Inside each cell:
- A clickable day number that links to `/lista?fecha=YYYY-MM-DD`
- A `<span class="carga-mini">` where `app.js` writes the numeric load score
- A `<span class="budget-mini">` for the study budget (rendered server-side from `budget_map`)
- A `<ul class="mini-tasks">` listing truncated task names; completed tasks get class `ok`

### `templates/lista.html`

Extends `base.html`. Three main sections:

1. **Date navigator** — a date picker + "Ver calendario" link
2. **Progress panel** — shown only when `minutos_objetivo` exists; shows planned non-study minutes vs. the daily budget as a progress bar; has a collapsible "Cambiar objetivo" form
3. **Task list** — for each task, branches on `t.is_estudio`:
   - Study task: teal-bordered card with a "Completar (+pts)" form (minutes input capped at the session duration)
   - Regular task: standard card with risk badge `<p class="hint-riesgo" data-task-id="{{ t.id }}">`, edit form (toggled by JS), and delete button

### `templates/planificacion.html`

Extends `base.html`. Two sections:

1. **New plan form** — collects name, deadline, total hours, hours/day target, available weekdays (checkboxes), and excluded dates
2. **Active plans list** — for each plan, shows a table of remaining sessions (date + minutes) calculated on-demand by `distribuir_sesiones`

### `static/style.css`

Single CSS file, ~830 lines. Uses CSS custom properties (variables) for the dark color theme:

```css
:root {
    --bg: #0d1117;       /* page background */
    --panel: #161e2e;    /* card background */
    --accent: #5ad4c6;   /* teal — primary interactive color */
    --danger: #e06c75;   /* red */
    --warn: #f5c969;     /* yellow */
    --success: #6fd18b;  /* green */
}
```

Notable sections:
- `.celdia.cal-rojo/cal-amarillo/cal-verde` — left border + subtle background tint for forecast color
- `.hint-verde/hint-amarillo/hint-rojo` — pill badges on task risk labels
- `.tarjeta-estudio` — teal left border and gradient background for study session cards
- `.org-item.org-movida` — teal left border for tasks the organizer wants to move
- `.nivel-barra` — the pet level progress bar; color varies by level (`-triste`, `-normal`, `-feliz`, `-epico`)

### `static/app.js`

Runs after `DOMContentLoaded`. Does two things:

**`refrescarForecast()`** — called immediately on every page load:
1. Sets all `[data-task-id]` paragraphs to "Analizando riesgo…"
2. `fetch("/api/forecast")` to get the 8-day forecast + per-task risks
3. For each day in the response, finds `td.celdia[data-date="…"]` and adds the color class — but only if the cell has at least one `li:not(.ok)` (pending task). Empty or fully-completed days get no color class.
4. Writes the numeric load score to `.carga-mini` — only when `tienePendientes && dia.carga_0_10 > 0`
5. For each `[data-task-id]` paragraph, finds the matching risk from the API and fills in the explanation text + color class

**`ejecutarOrganizador()`** — called when the user clicks "Organizar mis tareas":
1. Disables the button and shows "…Calculando"
2. `fetch("/api/organizar")` to get the redistribution plan
3. Injects an HTML panel (`#organizer-panel`) showing each task with old date → new date and the AI's reasoning
4. Attaches a click handler to the "Aplicar plan" button that POSTs to `/api/organizar/aplicar`
5. On success, shows a confirmation message and reloads the page after 1.4 seconds

**Edit toggle** — a delegated click listener on the document catches any `.btn-editar` click, finds the target form by `data-target`, and toggles its `oculto` CSS class.

### `templates/partials/logo.html`

A one-line Jinja2 partial that renders the Phosphor dog icon. Included in `base.html` via `{% include %}`.

---

## 6. Database Models

```
tasks
─────────────────────────────────
id               INTEGER  PK
nombre           TEXT     task name (max 200 chars)
fecha            DATE     planned date
hora             TIME     optional start time
dificultad       INTEGER  1–5
duracion_minutos INTEGER  effort estimate in minutes
completada       BOOLEAN  done/not done
is_estudio       INTEGER  0=regular task, 1=auto study session

study_plans
─────────────────────────────────
id                    INTEGER  PK
nombre                TEXT
fecha_limite          DATE
horas_totales         FLOAT    total hours to cover
horas_por_dia         FLOAT    user's daily hour target (informational)
dias_disponibles      TEXT     JSON list of ints, e.g. "[0,1,2,3,4]"
dias_excluidos        TEXT     JSON list of ISO dates
sesiones_completadas  TEXT     JSON list of ISO dates (committed or done)
creado_en             DATETIME
activo                BOOLEAN  soft-delete flag

daily_configs
─────────────────────────────────
fecha               DATE     PRIMARY KEY (one row per day)
minutos_objetivo    INTEGER  daily study budget in minutes
minutos_completados INTEGER  minutes actually recorded when session completed
```

**No foreign keys.** Relationships are managed in Python:
- A StudyPlan owns the DailyConfig rows for its session dates — tracked via `sesiones_completadas`
- A DailyConfig row is mirrored by exactly one `is_estudio=1` Task with the same date and the same `duracion_minutos` (maintained by `_sincronizar_tasks_estudio`)

---

## 7. Request Flow — How a Page Load Works

### Full page (e.g., opening `/calendario`)

```
Browser → GET /calendario
              │
              ▼
          FastAPI route vista_calendario()
              ├── Query DB: all tasks for this month
              ├── Query DB: DailyConfig rows for this month → budget_map
              ├── Call contexto_nav(db)
              │       ├── puntos_totales_usuario()
              │       ├── racha_actual()
              │       ├── nivel_mascota(pts)
              │       └── _media_forecast_semana_proxima() → "Semana próx." value
              ├── Build semanas[] grid
              └── Jinja2 renders calendario.html → full HTML response
              │
Browser receives full HTML page
              │
              ▼
DOMContentLoaded fires in app.js
              │
              ▼
          fetch("/api/forecast")
              │
              ▼
          FastAPI route api_forecast()
              ├── Query DB: all tasks (history)
              ├── Query DB: pending tasks
              ├── ai.forecasting.pronosticar_siguientes_dias(history, hoy, pending)
              ├── Override AI output to 0 for days with no pending tasks
              └── ai.forecasting.evaluar_riesgos_limite(pending, load_map)
              │
app.js receives JSON → paints calendar cells + task risk badges
```

### Form submission (e.g., completing a task)

```
Browser → POST /tareas/{id}/toggle-completado
              │
              ▼
          FastAPI route toggle_completado()
              ├── Update Task.completada in DB
              ├── If undoing a study session:
              │       ├── Clear DailyConfig.minutos_completados
              │       ├── Remove date from StudyPlan.sesiones_completadas
              │       └── _redistribuir_planes() → rebuilds future DailyConfig + study tasks
              └── db.commit()
              │
              ▼
          RedirectResponse(url="/lista?fecha=...", status_code=303)
              │
Browser follows redirect → GET /lista → full page re-render
```

The POST → 303 redirect pattern prevents the browser from resubmitting the form if the user presses back or refresh.

---

## 8. AI Algorithms — In Detail

### 8.1 Load Forecast (`ai/forecasting.py → pronosticar_siguientes_dias`)

**Goal:** Predict a 0–10 load score for each of the next 8 days (today through today+7).

**Inputs:**
- `history_rows` — every task ever created (past dates), with `fecha` and `duracion_minutos`
- `hoy` — today's date
- `pending_rows` — tasks not yet completed (future and today), with `fecha`, `duracion_minutos`, `dificultad`

**How it works — four components blended together:**

**Component 1 — Neutral prior (always 5.0)**
A safe fallback for days when there's no useful signal. Represents "average day."

**Component 2 — Day-of-week pattern (requires ≥ 3 past days)**
Uses Pandas `groupby` to compute the historical average minutes worked on each weekday (Mon–Sun). For each forecast day, looks up the average for that weekday. The 8 raw values are then scaled to 0–10 with min-max normalization. If all values are nearly identical, the scaler returns 5.0 for all (no signal).

**Component 3 — Ridge regression trend (requires ≥ 7 past days)**
Builds a daily time series (total minutes per day) from the first task date to today. Fits a Ridge regression model with the day index as the sole feature (`alpha=2.0` regularization to avoid overfitting a short series). Predicts minutes for the next 8 days and scales to 0–10. This captures whether workload has been growing or shrinking recently.

**Component 4 — Exponential smoothing (requires ≥ 14 past days)**
Uses `statsmodels.SimpleExpSmoothing` on the same daily time series. The model finds an optimal smoothing parameter automatically. The 8-step forecast captures very recent level changes better than the Ridge trend.

**Blending weights by data maturity:**

| Days of history | prior | day-of-week | ridge trend | exponential smoothing |
|---|---|---|---|---|
| < 3 | 100% | — | — | — |
| 3–6 | 45% | 35% | 20% | — |
| 7–13 | 25% | 45% | 30% | — |
| ≥ 14 | 10% | 25% | 30% | 35% |

**Forward-looking override:**
After blending historical components, the algorithm checks `pending_rows`. For each day that has pending tasks, it computes an intensity score:

```
intensity = sum(duracion_minutos / 60 × (1 + dificultad / 5))
```

Saturated at 10. If a day has real pending work, the blend becomes:

```
final[day] = 0.4 × historical_blend + 0.6 × pending_intensity
```

Days with no pending work keep the historical blend unchanged.

**Output:** A list of 8 dicts `{fecha, carga_0_10, color_carga}` and a map `{ISO_date → float}`.

**Override in `main.py`:** After the AI runs, `api_forecast` forces `carga_0_10 = 0.0` and `color_carga = "verde"` for any day that has no pending tasks. This overrides the AI's neutral prior (which would return 5.0 for empty days — a meaningless "average" when there's actually nothing planned).

---

### 8.2 Per-Task Risk Evaluation (`ai/forecasting.py → evaluar_riesgos_limite`)

**Goal:** Assign verde / amarillo / rojo to each pending task.

**Inputs:**
- `tareas_pendientes` — list of pending task dicts
- `carga_por_fecha` — the load map from the forecast above

**Score formula (per task):**

```
mins_otros = total minutes on that day from other tasks (excluding this one)
horas_otras = clip(mins_otros / 60, 0, 8)
tension = min(5, max(0, (dificultad - 1) × (load / 10) × (duracion / 120)))
puntaje = load + horas_otras × (1 + dificultad / 5) + tension
```

- `load` — the forecast for that day (0–10)
- `tension` — penalizes hard, long tasks on high-load days (a 5★ 2-hour task on a day already at 8/10 gets pushed hard)
- `horas_otras` — days already packed with other tasks amplify the score

**Thresholds:** puntaje < 6 → verde; 6–9 → amarillo; ≥ 10 → rojo

Each result also includes a human-readable `explicacion` string combining the load level, hours of other work, and difficulty rating.

---

### 8.3 Task Redistribution (`ai/organizador.py → planificar_distribucion`)

**Goal:** Suggest a better date for each pending task, respecting each task's own deadline.

**Inputs:**
- `tareas_pendientes` — pending non-study tasks
- `pronostico_por_fecha` — the load map from the forecast
- `hoy` — today
- `horizonte_dias` — fallback window (14 days); extended if any task has a later deadline

**Algorithm:**

1. Build a global date pool from tomorrow to the furthest deadline.
2. Initialize `acum_minutos[date]` from the tasks' current dates (already-planned minutes per day).
3. Sort tasks by difficulty descending, then duration descending (hardest tasks get first pick of the best days).
4. For each task:
   - Determine its personal window: `[tomorrow, task.fecha - 1 day]`. Tasks with today's date or past dates are discarded (can't move them backward).
   - Score every candidate date in that window:
     ```
     score = forecast_load × 60 × weekend_factor + accumulated_minutes × (1 + difficulty / 5)
     ```
     `weekend_factor = 0.70` (weekends have 30% less effective capacity).
   - If a task is difficulty ≥ 4 and the candidate day already has another difficulty ≥ 4 task, add `difficulty × 60` penalty (avoids clustering hard tasks).
   - Days already at 480 minutes (8 hours) get score = ∞ (only used as last resort).
   - Pick the lowest-scoring candidate; update `acum_minutos` and `max_diff_dia` for that date.
5. Return the plan with each task's old date, new date, and a `motivo` string explaining the choice.

---

### 8.4 Study Session Distribution (`ai/planificador_estudio.py → distribuir_sesiones`)

**Goal:** Spread `horas_totales × 60` minutes evenly across allowed weekdays between today+1 and `fecha_limite - 1`.

**Algorithm:**
1. Enumerate every date from `hoy+1` to `fecha_limite - 1`.
2. Keep only dates whose weekday is in `dias_disponibles` and whose ISO string is not in `dias_excluidos`.
3. Divide total minutes by the number of candidate days (`minutos_base = total // n`). The remainder goes to the first day (`sobrante = total % n`).
4. Return a list of `{fecha, minutos, nombre}` dicts.

This function is **pure** (no database access, no side effects). It is called:
- In `main.py` to rebuild DailyConfig rows after plan changes
- In `vista_planificacion` to display the session table
- With `hoy = date(2000, 1, 1)` as a sentinel when all historical sessions (including past ones) need to be enumerated

---

## 9. Gamification System

All gamification state is **computed on every request** from the `tasks` table. Nothing is persisted separately.

### Points

```python
total = sum(10 + task.dificultad * 2 for task in completed_tasks)
```

| Difficulty | Points per task |
|---|---|
| 1★ | 12 |
| 2★ | 14 |
| 3★ | 16 (study sessions use difficulty 3) |
| 4★ | 18 |
| 5★ | 20 |

### Pet Levels

| Level | CSS class | Points range |
|---|---|---|
| Triste | `triste` | 0 – 99 |
| Normal | `normal` | 100 – 299 |
| Feliz | `feliz` | 300 – 599 |
| Épico | `epico` | 600+ |

The level bar in the header is filled proportionally within the current level's range.

### Streak

```python
streak = count of consecutive days ending today where at least one task.completada == True
```

The counter walks backwards from today; stops on the first day with no completed task.

---

## 10. Frontend ↔ Backend Contract

### API shapes (must not change without updating `app.js`)

**`GET /api/forecast`**
```json
{
  "dias": [
    { "fecha": "YYYY-MM-DD", "carga_0_10": 3.7, "color_carga": "verde" }
  ],
  "riesgos": [
    {
      "task_id": 42,
      "nombre": "Examen",
      "fecha": "YYYY-MM-DD",
      "riesgo": "alto",
      "color": "rojo",
      "explicacion": "Riesgo alto — pronóstico alto (8.1/10) · dificultad 5/5."
    }
  ],
  "fecha_hoy": "YYYY-MM-DD"
}
```

**`GET /api/organizar`**
```json
{
  "plan": [
    {
      "task_id": 42,
      "nombre": "Examen",
      "fecha_anterior": "YYYY-MM-DD",
      "fecha_sugerida": "YYYY-MM-DD",
      "duracion_minutos": 90,
      "dificultad": 5,
      "motivo": "Tarea difícil (5/5) asignada a día de baja carga."
    }
  ],
  "mensaje": "Se redistribuyeron 3 tareas hasta su fecha límite."
}
```

**`POST /api/organizar/aplicar`**

Request body:
```json
{ "plan": [{ "task_id": 42, "fecha_sugerida": "YYYY-MM-DD" }] }
```
Response:
```json
{ "ok": true, "updated": 1 }
```

### DOM nodes `app.js` depends on (must not be renamed)

| Selector | Set by | Used for |
|---|---|---|
| `#forecast-hint` | `base.html` (server) | Weekly load label — JS does NOT overwrite this |
| `#btn-organizar` | `base.html` | Click triggers `ejecutarOrganizador()` |
| `#organizer-panel` | `base.html` | JS injects the redistribution plan HTML here |
| `td.celdia[data-date="…"]` | `calendario.html` | Matched to forecast days for coloring |
| `.carga-mini` inside `td.celdia` | `calendario.html` | JS writes the numeric load score |
| `[data-task-id]` | `lista.html` | JS writes risk badge text and color class |

---

## 11. Key Internal Helpers

### `_sincronizar_tasks_estudio(db)`

The single function responsible for keeping `is_estudio=1` Task rows in sync with DailyConfig budgets.

1. Deletes all non-completed study tasks for today onwards.
2. Queries DailyConfig for dates ≥ today where `minutos_objetivo > 0` and `minutos_completados == 0`.
3. Creates one new Task per result with `is_estudio=1`, `dificultad=3`, `duracion_minutos=dc.minutos_objetivo`.

Called at the end of every function that changes DailyConfig data.

### `_redistribuir_planes(db)`

Recalculates future DailyConfig budgets after a session commitment.

1. Collects `all_committed` — every date in any active plan's `sesiones_completadas`.
2. Deletes future DailyConfig rows where `minutos_completados == 0` and date is not in `all_committed`.
3. For each active plan:
   - Gets all sessions ever (using `date(2000,1,1)` sentinel) to find `n_total` and compute `horas_por_sesion` as a fallback.
   - Computes `horas_comprometidas` from committed dates — prefers `minutos_completados` (actual), falls back to `minutos_objetivo` (committed but not yet done), then to the per-session estimate.
   - Distributes `horas_restantes = horas_totales - horas_comprometidas` across the remaining future session dates.
4. Adds new DailyConfig rows for dates not already in the DB.
5. Calls `_sincronizar_tasks_estudio`.

### `_recalcular_daily_config(db)`

A heavier rebuild used when creating or deleting a StudyPlan.

1. Deletes ALL DailyConfig rows where `minutos_completados == 0` (preserves completed sessions).
2. Re-runs `distribuir_sesiones` for every active plan to reconstruct future budgets.
3. Adds missing DailyConfig rows.
4. Calls `_sincronizar_tasks_estudio`.

### `contexto_nav(db)`

Returns a dict passed as `**ctx_nav` into every template context:

```python
{
    "puntos": int,
    "racha": int,
    "mascota_css": "triste" | "normal" | "feliz" | "epico",
    "nivel_nombre": str,
    "mascota_texto": str,
    "pts_nivel": int,          # points within current level
    "pts_rango": int,          # total points in current level's range
    "titulo_app": "FocusPet",
    "forecast_semana_proxima": float | None,
    "static_ver": str,         # timestamp for cache busting
}
```

---

## 12. How Everything Connects — End to End

Below is a trace of the full lifecycle of a study plan from creation to completion.

```
User creates a StudyPlan (POST /planificacion/nueva)
    │
    ▼
StudyPlan row saved to DB
    │
    ▼
_recalcular_daily_config()
    ├── Deletes uncommitted DailyConfig rows
    ├── planificador_estudio.distribuir_sesiones() → list of {fecha, minutos}
    ├── Adds DailyConfig row per session date
    └── _sincronizar_tasks_estudio()
            └── Adds Task(is_estudio=1) per new DailyConfig row
    │
    ▼
User opens /calendario
    ├── Server renders calendar with budget_map (DailyConfig rows)
    │   └── Each session day shows "60 min" badge
    └── app.js calls /api/forecast
            ├── forecasting.pronosticar_siguientes_dias()
            │   (session Tasks are in pending_rows → push their days' load scores up)
            └── Cells with study tasks get colored by AI forecast
    │
    ▼
User opens /lista?fecha=session_date
    ├── Server renders the 📚 study task card
    └── app.js fetches /api/forecast → risk badge appears on regular tasks
    │
    ▼
User clicks "Completar (+pts)" on the study task
    POST /tareas/{id}/completar-estudio
    ├── Marks Task.completada = True
    ├── Sets DailyConfig.minutos_completados = actual_minutes
    ├── Finds the owning StudyPlan via distribuir_sesiones(date(2000,1,1))
    ├── Adds today's date to StudyPlan.sesiones_completadas
    ├── db.commit()
    └── _redistribuir_planes()
            ├── Deducts actual_minutes from horas_totales
            ├── Redistributes remaining hours to future session dates
            ├── Updates DailyConfig rows
            └── _sincronizar_tasks_estudio()
                    ├── Deletes old study task rows (now stale)
                    └── Creates new Task rows with updated durations
    │
    ▼
Browser redirects to /lista?fecha=session_date
    └── Progress bar now shows 0/updated_minutes (session completed)
        Pet points increased by 16 (difficulty 3 × 2 + 10)
```

This chain ensures that a single user action (completing a study session) correctly propagates through the AI's forward-looking data, the database, the task list, the calendar, and the gamification layer — with no stale state left behind.
