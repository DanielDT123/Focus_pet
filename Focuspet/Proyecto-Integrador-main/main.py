"""
Aplicación FocusPet — calendario gamificado local con IA sencilla.
"""

from __future__ import annotations

import calendar as pycalendar
import json
import time as _time
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ai import forecasting, organizador, planificador_estudio
from database import Base, engine, get_db
from models import DailyConfig, StudyPlan, Task

BASE_DIR = Path(__file__).parent.resolve()

# Stamped once at startup; changes on every uvicorn reload so browsers always
# fetch fresh static files instead of serving a stale cached version.
_STATIC_VER = str(int(_time.time()))


class _AplicarItem(BaseModel):
    task_id: int
    fecha_trabajo_sugerida: str  # ISO YYYY-MM-DD


class _AjusteEstudio(BaseModel):
    fecha: str  # ISO YYYY-MM-DD
    minutos_despues: int
    # plan_id and minutos_antes are echoed by the client but the backend
    # doesn't need them; pydantic will simply ignore them by default.


class _AplicarPayload(BaseModel):
    plan: list[_AplicarItem]
    ajustes_estudio: list[_AjusteEstudio] = []


MESES_ES = (
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)


app = FastAPI(title="FocusPet", description="Calendario gamificado para un sólo usuario")

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.on_event("startup")
def startup_crear_tablas():
    """Crea las tablas SQLite si no existen y añade columnas nuevas si faltan."""
    from sqlalchemy import text
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        for sql in [
            "ALTER TABLE daily_configs ADD COLUMN minutos_completados INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE study_plans ADD COLUMN sesiones_completadas TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE tasks ADD COLUMN is_estudio INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE tasks ADD COLUMN movible BOOLEAN NOT NULL DEFAULT 1",
            "ALTER TABLE tasks ADD COLUMN fecha_trabajo DATE",
        ]:
            try:
                conn.execute(text(sql))
                conn.commit()
            except Exception:
                pass


def puntos_totales_usuario(db: Session) -> int:
    """Suma +10+2*dificultad por cada tarea completada (incluye sesiones de estudio)."""
    return sum(10 + t.dificultad * 2 for t in db.query(Task).filter(Task.completada.is_(True)).all())


def racha_actual(db: Session) -> int:
    """
    Contador de días consecutivos terminando hoy: cada día debe tener al menos una
    tarea completada cuya fecha planeada coincide con ese día.
    """
    hoy = date.today()
    fechas_ok = {
        r.fecha
        for r in db.query(Task).filter(Task.completada.is_(True)).all()
    }

    cuenta = 0
    dia = hoy
    while dia in fechas_ok:
        cuenta += 1
        dia -= timedelta(days=1)

    return cuenta


_NIVEL_UMBRALES: list[tuple[int, int | None, str, str, str]] = [
    (0,   100,  "triste", "Triste", "¿Necesitas un café? ¡Vamos despacio!"),
    (100, 300,  "normal", "Normal", "Equilibrado. Buen ritmo."),
    (300, 600,  "feliz",  "Feliz",  "¡Genial, vas con buena energía!"),
    (600, None, "epico",  "Épico",  "¡Modo épico desbloqueado!"),
]


def nivel_mascota(puntos: int) -> tuple[str, str, str, int, int]:
    """Devuelve (clase-css, nombre_nivel, texto, pts_en_nivel, pts_del_rango)."""
    for inicio, fin, css, nombre, texto in _NIVEL_UMBRALES:
        if fin is None or puntos < fin:
            return (css, nombre, texto, puntos - inicio, (fin - inicio) if fin else 0)
    inicio, _, css, nombre, texto = _NIVEL_UMBRALES[-1]
    return (css, nombre, texto, puntos - inicio, 0)


def tarea_a_dict(t: Task) -> dict[str, Any]:
    """Convierte un modelo Task a serialización simple para IA y JSON."""
    h = t.hora.strftime("%H:%M") if t.hora else None
    return {
        "id": t.id,
        "nombre": t.nombre,
        "fecha": t.fecha.isoformat(),
        "hora": h,
        "dificultad": t.dificultad,
        "duracion_minutos": t.duracion_minutos,
        "completada": bool(t.completada),
    }


def _parse_hora(txt: str | None) -> time | None:
    """Interpreta texto HH:MM opcional."""
    if not txt or not str(txt).strip():
        return None
    txt = txt.strip()
    try:
        return datetime.strptime(txt, "%H:%M").time()
    except ValueError:
        return None


def _parse_fecha(txt: str) -> date:
    """Convierte una cadena YYYY-MM-DD a date."""
    return datetime.strptime(txt, "%Y-%m-%d").date()


def fecha_efectiva(t: Task) -> date:
    """Where a non-study task is actually planned to be done."""
    if t.movible and t.fecha_trabajo:
        return t.fecha_trabajo
    return t.fecha


def tareas_marcador_vencimiento(tasks: list[Task]) -> list[Task]:
    """Tasks that need a deadline marker on their fecha (separate from the work-day card)."""
    return [
        t for t in tasks
        if t.movible
        and not t.completada
        and t.fecha_trabajo is not None
        and t.fecha_trabajo != t.fecha
    ]


def _validar_campos(
    nombre: str,
    dificultad: int,
    duracion_minutos: int,
) -> tuple[str | None, int, int]:
    """Devuelve (error|None), dificultad y duración saneadas."""
    nombre = (nombre or "").strip()
    if not nombre:
        return ("El nombre es obligatorio", max(1, min(5, dificultad)), max(1, duracion_minutos))

    df = max(1, min(5, int(dificultad)))
    dur = max(1, min(480, int(duracion_minutos)))

    return (None, df, dur)


def _media_forecast_semana_proxima(db: Session, hoy: date) -> float | None:
    """
    Carga media 0–10 para los próximos 7 días (hoy+1 … hoy+7).

    Usa una fórmula de intensidad directa (duracion/60 * (1 + dif/5)) en lugar
    del modelo AI para evitar el prior neutro de 5.0 cuando no hay histórico.
    Si no hay tareas pendientes la semana que viene devuelve 0.0 (el header
    mostrará '0.0/10' en vez del engañoso '5.0/10').
    """
    desde_iso = (hoy + timedelta(days=1)).isoformat()
    hasta_iso = (hoy + timedelta(days=7)).isoformat()

    pend_semana = []
    for t in db.query(Task).filter(Task.completada.is_(False)).all():
        f_iso = t.fecha.isoformat() if t.is_estudio else fecha_efectiva(t).isoformat()
        if desde_iso <= f_iso <= hasta_iso:
            pend_semana.append({"fecha": f_iso, "duracion_minutos": t.duracion_minutos, "dificultad": t.dificultad})

    if not pend_semana:
        return 0.0

    carga_dia: dict[str, float] = {}
    for p in pend_semana:
        dur = float(p.get("duracion_minutos") or 0)
        dif = float(p.get("dificultad") or 1)
        inten = dur / 60.0 * (1.0 + dif / 5.0)
        carga_dia[p["fecha"]] = min(10.0, carga_dia.get(p["fecha"], 0.0) + inten)

    # Average over all 7 days; days with no tasks contribute 0.
    return round(sum(carga_dia.values()) / 7, 1)


def contexto_nav(db: Session) -> dict[str, Any]:
    """Información repetida para la barra superior (puntos + racha + mascota)."""
    pts = puntos_totales_usuario(db)
    mascota_css, nivel_nombre, texto, pts_nivel, pts_rango = nivel_mascota(pts)
    return {
        "puntos": pts,
        "racha": racha_actual(db),
        "mascota_css": mascota_css,
        "nivel_nombre": nivel_nombre,
        "mascota_texto": texto,
        "pts_nivel": pts_nivel,
        "pts_rango": pts_rango,
        "titulo_app": "FocusPet",
        "forecast_semana_proxima": _media_forecast_semana_proxima(db, date.today()),
        "static_ver": _STATIC_VER,
    }


def construir_mes(year: int, month: int, tareas_map: dict[str, list[Task]]):
    """
    Lista de semanas para un calendario mensual típico.
    Cada celda tiene {"day": día o None, "tasks": [...], "iso": "..." opcional}.
    """
    primer_dow, dias_en_mes = pycalendar.monthrange(year, month)
    dias = [{"day": None, "tasks": [], "iso": ""} for _ in range(primer_dow)]
    from datetime import date as date_cls

    for d in range(1, dias_en_mes + 1):
        f = date_cls(year, month, d)
        iso = f.isoformat()
        dias.append({"day": d, "tasks": tareas_map.get(iso, []), "iso": iso})

    semanas = []
    for idx in range(0, len(dias), 7):
        chunk = dias[idx : idx + 7]

        chunk += [{"day": None, "tasks": [], "iso": ""} for _ in range(7 - len(chunk))]
        semanas.append(chunk)
    return semanas


@app.get("/", response_class=HTMLResponse)
def raiz_redirect():
    """Va directo al calendario mensual."""
    return RedirectResponse(url="/calendario")


@app.get("/calendario", response_class=HTMLResponse)
def vista_calendario(
    request: Request,
    year: int | None = None,
    month: int | None = None,
    db: Session = Depends(get_db),
):
    """
    Mes simple con todas las tareas agrupadas por día dentro de cada celda.
    """
    hoy = date.today()
    actual_y = year or hoy.year
    actual_m = month or hoy.month
    mes_anterior = (date(actual_y, actual_m, 1) - timedelta(days=1)).replace(day=1)
    siguiente = (date(actual_y, actual_m, 28) + timedelta(days=4)).replace(day=1)

    lt = pycalendar.monthrange(actual_y, actual_m)[1]

    primer_dia = date(actual_y, actual_m, 1)
    ultimo = date(actual_y, actual_m, lt)
    tareas_db = (
        db.query(Task)
        .filter(
            or_(
                (Task.fecha >= primer_dia) & (Task.fecha <= ultimo),
                (Task.fecha_trabajo >= primer_dia) & (Task.fecha_trabajo <= ultimo),
            )
        )
        .all()
    )

    tareas_map: dict[str, list[Task]] = {}
    for t in tareas_db:
        iso = t.fecha.isoformat() if t.is_estudio else fecha_efectiva(t).isoformat()
        tareas_map.setdefault(iso, []).append(t)

    marcadores_por_dia: dict[str, list[Task]] = {}
    for t in tareas_marcador_vencimiento(tareas_db):
        if primer_dia <= t.fecha <= ultimo:
            marcadores_por_dia.setdefault(t.fecha.isoformat(), []).append(t)

    semanas = construir_mes(actual_y, actual_m, tareas_map)

    budget_map = {
        dc.fecha.isoformat(): dc.minutos_objetivo
        for dc in db.query(DailyConfig)
            .filter(DailyConfig.fecha >= primer_dia, DailyConfig.fecha <= ultimo)
            .filter(DailyConfig.minutos_objetivo > 0)
            .all()
    }

    ctx_nav = contexto_nav(db)

    prev_url = f"/calendario?year={mes_anterior.year}&month={mes_anterior.month}"
    next_url = f"/calendario?year={siguiente.year}&month={siguiente.month}"

    return templates.TemplateResponse(
        request=request,
        name="calendario.html",
        context={
            "semanas": semanas,
            "titulo_seccion": "Vista mensual",
            "vista_activa": "cal",
            **ctx_nav,
            "year_current": actual_y,
            "month_current": actual_m,
            "label_mes": f"{MESES_ES[actual_m - 1]} {actual_y}",
            "prev_month_url": prev_url,
            "next_month_url": next_url,
            "fecha_hoy": hoy.isoformat(),
            "budget_map": budget_map,
            "marcadores_por_dia": marcadores_por_dia,
        },
    )


@app.get("/lista", response_class=HTMLResponse)
def vista_lista(
    request: Request,
    fecha: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    """Lista todas las tareas de un día concretadas, orden descendente por dificultad."""
    f_obj = date.today()
    if fecha:
        try:
            f_obj = _parse_fecha(fecha)
        except ValueError:
            f_obj = date.today()

    tareas = [
        t for t in (
            db.query(Task)
            .filter(or_(Task.fecha == f_obj, Task.fecha_trabajo == f_obj))
            .order_by(Task.dificultad.desc())
            .all()
        )
        if (t.is_estudio and t.fecha == f_obj) or (not t.is_estudio and fecha_efectiva(t) == f_obj)
    ]

    dc = db.get(DailyConfig, f_obj)
    minutos_objetivo = dc.minutos_objetivo if dc and dc.minutos_objetivo > 0 else None
    minutos_completados = getattr(dc, "minutos_completados", 0) if dc else 0
    # La barra de progreso del día representa la sesión de estudio, no las
    # tareas normales. Sumarlas todas hacía que añadir una tarea de 100 min
    # rellenara la barra como si fuese estudio.
    minutos_usados = minutos_completados

    marcadores_hoy = (
        db.query(Task)
        .filter(
            Task.completada.is_(False),
            Task.movible.is_(True),
            Task.is_estudio.is_(False),
            Task.fecha == f_obj,
            Task.fecha_trabajo.isnot(None),
            Task.fecha_trabajo != f_obj,
        )
        .all()
    )

    ctx_nav = contexto_nav(db)
    fecha_sel = f_obj.isoformat()

    return templates.TemplateResponse(
        request=request,
        name="lista.html",
        context={
            "titulo_seccion": "Vista día",
            "vista_activa": "list",
            "tareas": tareas,
            "marcadores_hoy": marcadores_hoy,
            "fecha_actual": fecha_sel,
            "error": error,
            "minutos_usados": minutos_usados,
            "minutos_objetivo": minutos_objetivo,
            "minutos_completados": minutos_completados,
            **ctx_nav,
            "fecha_hoy": date.today().isoformat(),
        },
    )


@app.post("/lista/config-dia")
def set_config_dia(
    fecha: str = Form(...),
    minutos_objetivo: int = Form(0),
    db: Session = Depends(get_db),
):
    """Guarda o actualiza el objetivo de minutos para un día concreto."""
    try:
        f_obj = _parse_fecha(fecha)
    except ValueError:
        return RedirectResponse(url=f"/lista?fecha={date.today().isoformat()}", status_code=303)
    dc = db.get(DailyConfig, f_obj)
    if dc is None:
        db.add(DailyConfig(fecha=f_obj, minutos_objetivo=max(0, minutos_objetivo)))
    else:
        dc.minutos_objetivo = max(0, minutos_objetivo)
    db.commit()

    # If this date belongs to an active study plan, treat the new objective as a
    # committed allocation and redistribute the remaining hours across other days.
    fecha_iso = f_obj.isoformat()
    plan_touched = False
    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        all_sesiones = planificador_estudio.distribuir_sesiones(_plan_a_dict(p), date(2000, 1, 1))
        if any(s["fecha"] == fecha_iso for s in all_sesiones):
            plan_touched = True  # redistribute whenever objective changes for a plan session
            done = json.loads(getattr(p, "sesiones_completadas", None) or "[]")
            if fecha_iso not in done:
                done.append(fecha_iso)
                p.sesiones_completadas = json.dumps(done)
    if plan_touched:
        db.commit()
        _redistribuir_planes(db)
    else:
        _sincronizar_tasks_estudio(db)
    return RedirectResponse(url=f"/lista?fecha={fecha}", status_code=303)


@app.post("/tareas/{task_id}/completar-estudio")
def completar_estudio_task(
    task_id: int,
    minutos: int = Form(0),
    db: Session = Depends(get_db),
):
    """Completa una sesión de estudio registrando los minutos reales (≤ objetivo)."""
    t = db.get(Task, task_id)
    if not t or not t.is_estudio:
        return RedirectResponse(url=f"/lista?fecha={date.today().isoformat()}", status_code=303)

    minutos_reales = max(1, min(int(minutos or t.duracion_minutos), t.duracion_minutos))
    t.completada = True

    dc = db.get(DailyConfig, t.fecha)
    if dc is None:
        dc = DailyConfig(fecha=t.fecha, minutos_objetivo=t.duracion_minutos)
        db.add(dc)
        db.flush()
    dc.minutos_completados = minutos_reales

    fecha_iso = t.fecha.isoformat()
    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        sesiones = planificador_estudio.distribuir_sesiones(_plan_a_dict(p), date(2000, 1, 1))
        if any(s["fecha"] == fecha_iso for s in sesiones):
            done = json.loads(getattr(p, "sesiones_completadas", None) or "[]")
            if fecha_iso not in done:
                done.append(fecha_iso)
                p.sesiones_completadas = json.dumps(done)

    fiso = t.fecha.isoformat()
    db.commit()
    _redistribuir_planes(db)
    return RedirectResponse(url=f"/lista?fecha={fiso}", status_code=303)


@app.post("/tareas/nueva")
def crear_tarea(
    nombre: str = Form(""),
    fecha: str = Form(...),
    hora: str | None = Form(None),
    dificultad: int = Form(1),
    duracion_minutos: int = Form(30),
    movible: str | None = Form(None),
    db: Session = Depends(get_db),
):
    """Crea una tarea nueva y vuelve a la vista día en esa fecha."""
    err, dificultad, dur = _validar_campos(nombre, dificultad, duracion_minutos)
    try:
        f_obj = _parse_fecha(fecha)
    except ValueError:
        return RedirectResponse(
            url=f"/lista?fecha={date.today().isoformat()}&error={quote('Fecha inválida')}",
            status_code=303,
        )

    if err:
        return RedirectResponse(
            url=f"/lista?fecha={fecha}&error={quote(err)}",
            status_code=303,
        )

    nueva = Task(
        nombre=nombre.strip(),
        fecha=f_obj,
        hora=_parse_hora(hora),
        dificultad=dificultad,
        duracion_minutos=dur,
        completada=False,
        movible=movible is not None,
    )

    db.add(nueva)

    db.commit()

    return RedirectResponse(url=f"/lista?fecha={f_obj.isoformat()}", status_code=303)


@app.post("/tareas/{task_id}/editar")
def editar_tarea(
    task_id: int,
    nombre: str = Form(""),
    fecha: str = Form(...),
    hora: str | None = Form(None),
    dificultad: int = Form(1),
    duracion_minutos: int = Form(30),
    movible: str | None = Form(None),
    db: Session = Depends(get_db),
):

    """Actualiza texto, fecha, hora, dificultad y duración de una fila."""
    t = db.get(Task, task_id)
    if not t:
        return RedirectResponse(url=f"/lista?fecha={date.today().isoformat()}", status_code=303)

    err, df, dm = _validar_campos(nombre, dificultad, duracion_minutos)
    if err:
        return RedirectResponse(
            url=f"/lista?fecha={t.fecha.isoformat()}&error={quote(err)}",
            status_code=303,
        )

    try:
        f_obj = _parse_fecha(fecha)
    except ValueError:
        return RedirectResponse(
            url=f"/lista?fecha={t.fecha.isoformat()}&error={quote('Fecha inválida')}",
            status_code=303,
        )

    bool_movible = movible is not None
    t.nombre = nombre.strip()
    t.fecha = f_obj
    t.hora = _parse_hora(hora)
    t.dificultad = df
    t.duracion_minutos = dm
    t.movible = bool_movible
    if not bool_movible:
        t.fecha_trabajo = None
    elif t.fecha_trabajo and t.fecha_trabajo > f_obj:
        t.fecha_trabajo = None

    db.commit()

    return RedirectResponse(url=f"/lista?fecha={f_obj.isoformat()}", status_code=303)


@app.post("/tareas/{task_id}/borrar")
def borrar_tarea(task_id: int, db: Session = Depends(get_db)):
    """Elimina la tarea."""

    t = db.get(Task, task_id)
    if not t:
        return RedirectResponse(url=f"/lista?fecha={date.today().isoformat()}", status_code=303)

    fiso = t.fecha.isoformat()
    db.delete(t)
    db.commit()
    return RedirectResponse(url=f"/lista?fecha={fiso}", status_code=303)


@app.post("/tareas/{task_id}/toggle-completado")
def toggle_completado(task_id: int, db: Session = Depends(get_db)):
    """Alterna estado completado. Si es una sesión de estudio y se desmarca, limpia la
    finalización y redistribuye las horas restantes del plan."""
    t = db.get(Task, task_id)
    if not t:
        return RedirectResponse(url=f"/lista?fecha={date.today().isoformat()}", status_code=303)

    was_done = t.completada
    t.completada = not t.completada
    fiso = t.fecha.isoformat()

    if was_done and t.is_estudio:
        # Undo study completion: clear minutes and remove from plan's done list.
        dc = db.get(DailyConfig, t.fecha)
        if dc:
            dc.minutos_completados = 0
        for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
            done = json.loads(getattr(p, "sesiones_completadas", None) or "[]")
            if fiso in done:
                done.remove(fiso)
                p.sesiones_completadas = json.dumps(done)
        db.commit()
        _redistribuir_planes(db)
    else:
        db.commit()

    return RedirectResponse(url=f"/lista?fecha={fiso}", status_code=303)


@app.get("/api/forecast")
def api_forecast(db: Session = Depends(get_db)) -> dict[str, Any]:
    """
    Calcula niveles de carga 0–10 para la siguiente semana y colores por riesgo.
    """

    hoy = date.today()
    historia = [{"fecha": t.fecha.isoformat(), "duracion_minutos": t.duracion_minutos} for t in db.query(Task).all()]

    pend_tasks = db.query(Task).filter(Task.completada.is_(False)).all()
    pend_forecast = [
        {
            "fecha": (t.fecha if t.is_estudio else fecha_efectiva(t)).isoformat(),
            "duracion_minutos": t.duracion_minutos,
            "dificultad": t.dificultad,
        }
        for t in pend_tasks
    ]

    dias, mapa = forecasting.pronosticar_siguientes_dias(historia, hoy, pend_forecast)

    # Override the AI's neutral prior (5.0) to 0 for days with no pending tasks.
    # The prior is meaningless when we know there's nothing planned.
    fechas_con_pendientes = {
        (t.fecha if t.is_estudio else fecha_efectiva(t)).isoformat()
        for t in pend_tasks
    }
    for dia in dias:
        if dia["fecha"] not in fechas_con_pendientes:
            dia["carga_0_10"] = 0.0
            dia["color_carga"] = "verde"
            mapa[dia["fecha"]] = 0.0

    pend_min = [
        {
            "id": t.id,
            "nombre": t.nombre,
            "fecha": (t.fecha if t.is_estudio else fecha_efectiva(t)).isoformat(),
            "dificultad": t.dificultad,
            "duracion_minutos": t.duracion_minutos,
        }
        for t in pend_tasks
    ]
    mapa_ff = forecasting.evaluar_riesgos_limite(pend_min, mapa)

    return {"dias": dias, "riesgos": mapa_ff, "fecha_hoy": hoy.isoformat()}


@app.get("/api/organizar")
def api_organizar(db: Session = Depends(get_db)) -> dict[str, Any]:
    """
    Genera una propuesta de plan repartiendo pendientes usando el pronóstico y pandas.
    """
    hoy = date.today()
    historia = [{"fecha": t.fecha.isoformat(), "duracion_minutos": t.duracion_minutos} for t in db.query(Task).all()]
    _, mapa7 = forecasting.pronosticar_siguientes_dias(historia, hoy)


    # Include ALL non-study pending tasks so the organizer sees fixed tasks
    # as constraints (dias_examen) even though it won't move them.
    pend_rows = [
        {
            "id": t.id,
            "nombre": t.nombre,
            "fecha": t.fecha.isoformat(),
            "fecha_trabajo": t.fecha_trabajo.isoformat() if t.fecha_trabajo else None,
            "duracion_minutos": t.duracion_minutos,
            "dificultad": t.dificultad,
            "movible": bool(t.movible),
            "is_estudio": False,
            "completada": False,
        }
        for t in db.query(Task)
            .filter(Task.completada.is_(False))
            .filter(Task.is_estudio.is_(False))
            .all()
    ]

    # Build study-day inputs so the organizer can reshape sessions when needed.
    plan_by_date: dict[date, int] = {}
    plan_dates_all: dict[int, list[date]] = {}
    committed_dates: set[date] = set()

    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        plan_dates: list[date] = []
        for s in planificador_estudio.distribuir_sesiones(_plan_a_dict(p), date(2000, 1, 1)):
            try:
                d = date.fromisoformat(s["fecha"])
            except (KeyError, ValueError):
                continue
            plan_dates.append(d)
            plan_by_date[d] = p.id
        plan_dates_all[p.id] = plan_dates

        try:
            done_list = json.loads(getattr(p, "sesiones_completadas", None) or "[]")
        except (TypeError, ValueError):
            done_list = []
        for iso in done_list:
            try:
                committed_dates.add(date.fromisoformat(iso))
            except (TypeError, ValueError):
                pass

    plan_other_dates: dict[int, list[date]] = {
        pid: [d for d in dates if d > hoy and d not in committed_dates]
        for pid, dates in plan_dates_all.items()
    }

    study_by_date: dict[date, int] = {
        dc.fecha: dc.minutos_objetivo
        for dc in db.query(DailyConfig)
            .filter(DailyConfig.minutos_completados == 0)
            .filter(DailyConfig.minutos_objetivo > 0)
            .filter(DailyConfig.fecha > hoy)
            .all()
    }

    mapa_extendido = dict(mapa7)
    for paso in range(7, 14):
        f_extra = (hoy + timedelta(days=paso)).isoformat()
        mapa_extendido.setdefault(f_extra, 5.0)

    resultado = organizador.planificar_distribucion(
        pend_rows, mapa_extendido, hoy, horizonte_dias=14,
        study_by_date=study_by_date,
        plan_by_date=plan_by_date,
        plan_other_dates=plan_other_dates,
        committed_dates=committed_dates,
    )
    resultado["fecha_hoy"] = hoy.isoformat()
    return resultado


@app.post("/api/organizar/aplicar")
def api_aplicar_plan(payload: _AplicarPayload, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Aplica el plan sugerido: mueve fecha_trabajo y reajusta sesiones de estudio."""
    updated = 0
    for item in payload.plan:
        t = db.get(Task, item.task_id)
        if not t or t.is_estudio or not t.movible:
            continue
        try:
            new_date = _parse_fecha(item.fecha_trabajo_sugerida)
            t.fecha_trabajo = None if new_date == t.fecha else new_date
            updated += 1
        except ValueError:
            pass

    ajustes_count = 0
    for adj in payload.ajustes_estudio:
        try:
            f = _parse_fecha(adj.fecha)
        except ValueError:
            continue
        nuevo = max(0, int(adj.minutos_despues))
        dc = db.get(DailyConfig, f)
        if dc is None:
            db.add(DailyConfig(fecha=f, minutos_objetivo=nuevo))
            ajustes_count += 1
        elif dc.minutos_completados == 0:
            dc.minutos_objetivo = nuevo
            ajustes_count += 1
        # else: día comprometido (minutos_completados > 0) → nunca tocar.

    if updated or ajustes_count:
        db.commit()
        if ajustes_count:
            # Sincronizar las filas Task is_estudio=1 con los nuevos objetivos.
            # NO llamamos _redistribuir_planes: el organizador ya dejó la
            # distribución balanceada, llamarlo la sobreescribiría.
            _sincronizar_tasks_estudio(db)

    return {"ok": True, "updated": updated, "ajustes": ajustes_count}


def _plan_a_dict(p: StudyPlan) -> dict[str, Any]:
    """Serialización auxiliar de un StudyPlan para pasarlo al planificador puro."""
    return {
        "id": p.id,
        "nombre": p.nombre,
        "fecha_limite": p.fecha_limite,
        "horas_totales": p.horas_totales,
        "dias_disponibles": p.dias_disponibles,
        "horas_por_dia": p.horas_por_dia,
        "dias_excluidos": p.dias_excluidos,
    }


def _sincronizar_tasks_estudio(db: Session) -> None:
    """Keeps study Task rows in sync with DailyConfig budgets.

    Deletes future non-completed study tasks, then creates one per DailyConfig
    row that has a budget and hasn't been completed yet. Call this after any
    change to DailyConfig so the task list always reflects the current plan.
    """
    hoy = date.today()
    db.query(Task).filter(
        Task.is_estudio.is_(True),
        Task.completada.is_(False),
        Task.fecha >= hoy,
    ).delete()
    db.flush()

    for dc in (
        db.query(DailyConfig)
        .filter(DailyConfig.fecha >= hoy)
        .filter(DailyConfig.minutos_objetivo > 0)
        .filter(DailyConfig.minutos_completados == 0)
        .all()
    ):
        db.add(Task(
            nombre="Sesión de estudio",
            fecha=dc.fecha,
            dificultad=3,
            duracion_minutos=dc.minutos_objetivo,
            completada=False,
            is_estudio=True,
        ))
    db.commit()


def _recalcular_daily_config(db: Session) -> None:
    """Rebuilds DailyConfig from all active StudyPlans, preserving completed rows."""
    hoy = date.today()
    db.query(DailyConfig).filter(DailyConfig.minutos_completados == 0).delete()
    db.flush()

    acum: dict[str, int] = {}
    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        done_dates = set(json.loads(getattr(p, "sesiones_completadas", None) or "[]"))
        for s in planificador_estudio.distribuir_sesiones(_plan_a_dict(p), hoy):
            if s["fecha"] not in done_dates:
                f = s["fecha"]
                acum[f] = acum.get(f, 0) + int(s["minutos"])

    kept = {dc.fecha.isoformat() for dc in db.query(DailyConfig).all()}
    for fecha_str, mins in acum.items():
        if fecha_str not in kept:
            db.add(DailyConfig(fecha=date.fromisoformat(fecha_str), minutos_objetivo=mins))
    db.commit()
    _sincronizar_tasks_estudio(db)


def _redistribuir_planes(db: Session) -> None:
    """Recalculates future DailyConfig budgets after a session is committed or completed.

    Preserves DailyConfig rows that are committed (in any plan's sesiones_completadas)
    even when minutos_completados is still 0 (user changed the objective but hasn't
    clicked Completar yet). Uses actual committed minutes to compute remaining hours,
    so doing 8 h on day 1 of a 10 h plan correctly leaves 2 h for the other days.
    """
    hoy = date.today()

    # Rows that must be kept: either already completed or committed via set_config_dia.
    all_committed: set[str] = set()
    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        all_committed.update(json.loads(getattr(p, "sesiones_completadas", None) or "[]"))

    # Delete only future rows that are NOT committed.
    for dc in db.query(DailyConfig).filter(
        DailyConfig.minutos_completados == 0,
        DailyConfig.fecha >= hoy,
    ).all():
        if dc.fecha.isoformat() not in all_committed:
            db.delete(dc)
    db.flush()

    acum: dict[str, int] = {}
    for p in db.query(StudyPlan).filter(StudyPlan.activo.is_(True)).all():
        done_dates = set(json.loads(getattr(p, "sesiones_completadas", None) or "[]"))
        plan_dict = _plan_a_dict(p)

        all_sesiones = planificador_estudio.distribuir_sesiones(plan_dict, date(2000, 1, 1))
        n_total = len(all_sesiones)
        if n_total == 0:
            continue
        horas_por_sesion = plan_dict["horas_totales"] / n_total

        # Use the actual committed/completed minutes instead of the estimated slot size.
        # This is what makes "I did 8 h today" correctly reduce the other days.
        horas_comprometidas = 0.0
        for fecha_iso in done_dates:
            try:
                dc_d = db.get(DailyConfig, date.fromisoformat(fecha_iso))
            except ValueError:
                horas_comprometidas += horas_por_sesion
                continue
            if dc_d and dc_d.minutos_completados > 0:
                horas_comprometidas += dc_d.minutos_completados / 60.0
            elif dc_d and dc_d.minutos_objetivo > 0:
                horas_comprometidas += dc_d.minutos_objetivo / 60.0
            else:
                horas_comprometidas += horas_por_sesion

        horas_restantes = max(0.0, plan_dict["horas_totales"] - horas_comprometidas)

        plan_resto = dict(plan_dict, horas_totales=horas_restantes)
        for s in planificador_estudio.distribuir_sesiones(plan_resto, hoy):
            if s["fecha"] not in done_dates:
                acum[s["fecha"]] = acum.get(s["fecha"], 0) + int(s["minutos"])

    kept = {dc.fecha.isoformat() for dc in db.query(DailyConfig).all()}
    for fecha_str, mins in acum.items():
        if fecha_str not in kept:
            db.add(DailyConfig(fecha=date.fromisoformat(fecha_str), minutos_objetivo=mins))
    db.commit()
    _sincronizar_tasks_estudio(db)


@app.get("/planificacion", response_class=HTMLResponse)
def vista_planificacion(
    request: Request,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    """Lista los planes activos junto con la distribución calculada de sesiones."""
    hoy = date.today()
    planes_db = (
        db.query(StudyPlan)
        .filter(StudyPlan.activo.is_(True))
        .order_by(StudyPlan.fecha_limite.asc())
        .all()
    )

    planes_render: list[dict[str, Any]] = []
    for p in planes_db:
        sesiones = planificador_estudio.distribuir_sesiones(_plan_a_dict(p), hoy)
        try:
            dias_set = json.loads(p.dias_disponibles or "[]")
        except (TypeError, ValueError):
            dias_set = []
        try:
            excluidos = json.loads(p.dias_excluidos or "[]")
        except (TypeError, ValueError):
            excluidos = []

        planes_render.append({
            "id": p.id,
            "nombre": p.nombre,
            "fecha_limite": p.fecha_limite.isoformat(),
            "horas_totales": p.horas_totales,
            "horas_por_dia": p.horas_por_dia,
            "dias_disponibles": dias_set,
            "dias_excluidos": excluidos,
            "sesiones": sesiones,
            "n_sesiones": len(sesiones),
        })

    ctx_nav = contexto_nav(db)

    return templates.TemplateResponse(
        request=request,
        name="planificacion.html",
        context={
            "titulo_seccion": "Planificación de estudio",
            "vista_activa": "plan",
            "planes": planes_render,
            "error": error,
            "fecha_hoy": hoy.isoformat(),
            **ctx_nav,
        },
    )


@app.post("/planificacion/nueva")
def crear_plan_estudio(
    nombre: str = Form(""),
    fecha_limite: str = Form(...),
    horas_totales: float = Form(0.0),
    horas_por_dia: float = Form(0.0),
    dias_disponibles: list[int] = Form(default=[]),
    dias_excluidos: str = Form(""),
    db: Session = Depends(get_db),
):
    """Crea un StudyPlan y vuelve a /planificacion. La distribución se recalcula al renderizar."""
    nombre = (nombre or "").strip()
    if not nombre:
        return RedirectResponse(
            url=f"/planificacion?error={quote('El nombre es obligatorio')}",
            status_code=303,
        )

    try:
        fl_obj = _parse_fecha(fecha_limite)
    except ValueError:
        return RedirectResponse(
            url=f"/planificacion?error={quote('Fecha límite inválida')}",
            status_code=303,
        )

    # Saneamos números: nada negativo, sin valores absurdamente grandes.
    horas_t = max(0.0, min(10000.0, float(horas_totales or 0)))
    horas_d = max(0.0, min(24.0, float(horas_por_dia or 0)))

    # Días de semana válidos: ints 0-6. Filtramos cualquier valor fuera de rango.
    dias_validos = sorted({int(d) for d in dias_disponibles if 0 <= int(d) <= 6})

    # Fechas excluidas: el form puede enviar lista vacía, una fecha o varias separadas
    # por comas, espacios o saltos de línea. Conservamos sólo las parseables ISO.
    fechas_excl: list[str] = []
    if dias_excluidos:
        crudos = [t.strip() for t in dias_excluidos.replace("\n", ",").replace(" ", ",").split(",")]
        for c in crudos:
            if not c:
                continue
            try:
                fechas_excl.append(_parse_fecha(c).isoformat())
            except ValueError:
                pass

    nuevo = StudyPlan(
        nombre=nombre,
        fecha_limite=fl_obj,
        horas_totales=horas_t,
        horas_por_dia=horas_d,
        dias_disponibles=json.dumps(dias_validos),
        dias_excluidos=json.dumps(fechas_excl),
        activo=True,
    )
    db.add(nuevo)
    db.commit()

    _recalcular_daily_config(db)

    return RedirectResponse(url="/planificacion", status_code=303)


@app.post("/planificacion/{plan_id}/borrar")
def borrar_plan_estudio(plan_id: int, db: Session = Depends(get_db)):
    """Soft-delete: borra todos los DailyConfig y study Tasks del plan antes de desactivarlo."""
    p = db.get(StudyPlan, plan_id)
    if not p:
        return RedirectResponse(url="/planificacion", status_code=303)

    # Collect every date this plan ever owned (scheduled + manually committed).
    plan_dates: set[str] = set()
    for s in planificador_estudio.distribuir_sesiones(_plan_a_dict(p), date(2000, 1, 1)):
        plan_dates.add(s["fecha"])
    plan_dates.update(json.loads(getattr(p, "sesiones_completadas", None) or "[]"))

    # Delete DailyConfig rows and study Tasks for those dates regardless of completion.
    for fecha_iso in plan_dates:
        try:
            f = date.fromisoformat(fecha_iso)
        except ValueError:
            continue
        dc = db.get(DailyConfig, f)
        if dc:
            db.delete(dc)
        db.query(Task).filter(Task.fecha == f, Task.is_estudio.is_(True)).delete()

    db.flush()
    p.activo = False
    db.commit()
    # Rebuild from any remaining active plans.
    _recalcular_daily_config(db)
    return RedirectResponse(url="/planificacion", status_code=303)


