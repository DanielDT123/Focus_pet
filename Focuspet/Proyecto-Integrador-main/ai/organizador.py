"""
Reparto automático de tareas movibles: las más difíciles van a días menos cargados.

Las tareas fijas (movible=False) nunca se mueven; sus fechas actúan como
restricciones que penalizan los días vecinos. Si un día candidato está
ocupado por sesiones de estudio y la tarea no cabe bajo el tope diario,
el organizador puede recortar la sesión de ese día y redistribuir los
minutos al resto del mismo plan, manteniendo las horas totales del plan.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

import pandas as pd

_CAP_MINUTOS_DIA = 480.0   # techo por día: 8 horas de trabajo planificado
_WEEKEND_FACTOR  = 0.70    # fines de semana tienen ~30 % menos capacidad efectiva
_ABSORBER_MAX    = 240     # un día receptor no puede pasar de 4 h de estudio


def _motivo_asignacion(
    diff: int,
    dur: float,
    pron: float,
    acum_min: float,
    es_fin_de_semana: bool,
    concentracion_penalizada: bool,
    dia_lleno: bool,
) -> str:
    if dia_lleno:
        return "Todos los días de la ventana superan el tope de 8 h; se asignó al menos cargado disponible."

    partes: list[str] = []

    if diff >= 4:
        if concentracion_penalizada:
            partes.append(f"tarea difícil ({diff}/5) asignada a día sin otras tareas difíciles")
        else:
            partes.append(f"tarea difícil ({diff}/5) asignada a día de baja carga")
    else:
        partes.append("menor carga combinada")

    if pron < 4.0:
        partes.append(f"pronóstico bajo ({pron:.1f}/10)")
    elif pron < 7.0:
        partes.append(f"pronóstico moderado ({pron:.1f}/10)")

    if acum_min <= 60:
        partes.append("día casi vacío")
    elif acum_min <= 180:
        partes.append(f"{acum_min:.0f} min ya planificados")

    if es_fin_de_semana:
        partes.append("fin de semana — capacidad reducida considerada")

    return ". ".join(p.capitalize() for p in partes) + "." if partes else "Menor carga combinada."


def _compute_shrink_plan(
    fecha_iso: str,
    study_d: int,
    acum_d: float,
    duracion: float,
    study_iso: dict[str, int],
    plan_iso: dict[str, int],
    plan_other_iso: dict[int, list[str]],
    committed_iso: set[str],
) -> dict[str, Any] | None:
    """Devuelve un plan de recorte para `fecha_iso`, o None si no es factible.

    Reduce los minutos de estudio del día para hacer hueco a la tarea, y
    redistribuye el déficit a otros días no comprometidos del mismo plan
    (cada uno hasta `_ABSORBER_MAX` minutos). El recorte preferido es por
    el tamaño de la tarea (para que ésta desplace tiempo de estudio en
    vez de apilarse encima); si la suma todavía pasa de 8 h, se recorta
    al menos lo justo para caber.
    """
    if fecha_iso in committed_iso:
        return None
    if study_d <= 0:
        return None
    plan_id = plan_iso.get(fecha_iso)
    if plan_id is None:
        return None

    min_keep = max(15, study_d // 2)
    max_shrink = study_d - min_keep
    if max_shrink <= 0:
        return None

    needed_to_fit = max(0, math.ceil(study_d + acum_d + duracion - _CAP_MINUTOS_DIA))
    if needed_to_fit > max_shrink:
        return None  # no cabe ni con recorte máximo

    preferred = min(int(duracion), max_shrink)
    required = max(needed_to_fit, preferred)
    if required <= 0:
        return None

    # Receptores candidatos: otras fechas del mismo plan, no comprometidas.
    absorbers: list[tuple[int, str]] = []
    for a_iso in plan_other_iso.get(plan_id, []):
        if a_iso == fecha_iso or a_iso in committed_iso:
            continue
        current = study_iso.get(a_iso, 0)
        cap = _ABSORBER_MAX - current
        if cap > 0:
            absorbers.append((cap, a_iso))

    if required > sum(c for c, _ in absorbers):
        return None

    absorbers.sort(reverse=True)  # primero el que tiene más hueco
    distribution: dict[str, int] = {}
    remaining = required
    for cap, a_iso in absorbers:
        if remaining <= 0:
            break
        add = min(cap, remaining)
        distribution[a_iso] = add
        remaining -= add

    return {
        "date": fecha_iso,
        "before": study_d,
        "after": study_d - required,
        "plan_id": plan_id,
        "absorbers": distribution,
    }


def planificar_distribucion(
    tareas_pendientes: list[dict[str, Any]],
    pronostico_por_fecha: dict[str, float],
    hoy: date,
    horizonte_dias: int = 14,
    *,
    study_by_date: dict[date, int] | None = None,
    plan_by_date: dict[date, int] | None = None,
    plan_other_dates: dict[int, list[date]] | None = None,
    committed_dates: set[date] | None = None,
) -> dict[str, Any]:
    """
    Redistribuye tareas movibles dentro de su ventana [mañana, deadline-1].

    Las tareas fijas no se mueven pero penalizan sus días (+300). Las sesiones
    de estudio cuentan como carga del día (study + acum); si placing una tarea
    requiere superar el tope, se intenta recortar la sesión y redistribuir al
    resto del plan (sólo cuando es estrictamente necesario para esa colocación).
    """
    empty = {"plan": [], "ajustes_estudio": []}

    if not tareas_pendientes:
        return {**empty, "mensaje": "No hay tareas pendientes para organizar."}

    # 1) Split: movibles vs fijas; días de examen como restricción.
    movibles = [
        t for t in tareas_pendientes
        if t.get("movible", True) and not t.get("is_estudio")
    ]
    fijas = [t for t in tareas_pendientes if not t.get("movible", True)]
    dias_examen: set[str] = {
        str(t["fecha"]) for t in fijas if not t.get("completada") and t.get("fecha")
    }

    if not movibles:
        return {**empty, "mensaje": "No hay tareas movibles para organizar."}

    # 2) Inputs de estudio → copias internas con claves ISO.
    study_by_date    = study_by_date    or {}
    plan_by_date     = plan_by_date     or {}
    plan_other_dates = plan_other_dates or {}
    committed_dates  = committed_dates  or set()

    study_iso: dict[str, int] = {
        d.isoformat(): int(m) for d, m in study_by_date.items() if m and m > 0
    }
    plan_iso: dict[str, int] = {d.isoformat(): pid for d, pid in plan_by_date.items()}
    plan_other_iso: dict[int, list[str]] = {
        pid: [d.isoformat() for d in dates] for pid, dates in plan_other_dates.items()
    }
    committed_iso: set[str] = {d.isoformat() for d in committed_dates}
    original_study = dict(study_iso)
    ajustes: dict[str, int] = {}

    # 3) Horizonte global.
    max_horizonte = max(1, int(horizonte_dias))
    for t in movibles:
        fs = str(t.get("fecha", ""))
        if not fs:
            continue
        try:
            f = date.fromisoformat(fs)
        except ValueError:
            continue
        if f > hoy:
            margen = (f - hoy).days - 1
            if margen > max_horizonte:
                max_horizonte = margen

    candidatas_globales = [hoy + timedelta(days=i) for i in range(1, max_horizonte + 1)]
    fechas_iso = [d.isoformat() for d in candidatas_globales]

    # 4) Acumuladores de tareas no-estudio.
    acum_minutos: dict[str, float] = {f: 0.0 for f in fechas_iso}
    max_diff_dia: dict[str, int]   = {f: 0   for f in fechas_iso}

    for t in fijas:
        f = str(t.get("fecha", "") or "")
        if f in acum_minutos:
            acum_minutos[f] += float(t.get("duracion_minutos") or 0)
            d = int(t.get("dificultad") or 1)
            if d > max_diff_dia[f]:
                max_diff_dia[f] = d

    for t in movibles:
        ft = str(t.get("fecha_trabajo") or "")
        if ft and ft in acum_minutos:
            acum_minutos[ft] += float(t.get("duracion_minutos") or 0)
            d = int(t.get("dificultad") or 1)
            if d > max_diff_dia[ft]:
                max_diff_dia[ft] = d

    # 5) Ordenar movibles: más difíciles y largas primero.
    df = pd.DataFrame(movibles)
    if df.empty:
        return {**empty, "mensaje": "No hay tareas movibles para organizar."}
    df = df.sort_values(by=["dificultad", "duracion_minutos"], ascending=[False, False])

    plan: list[dict[str, Any]] = []
    n_descartadas = 0

    for _, row in df.iterrows():
        task_id  = int(row["id"])
        nombre   = str(row.get("nombre", ""))
        dur      = float(row.get("duracion_minutos") or 0)
        diff     = int(row.get("dificultad") or 1)
        fecha_limite_str   = str(row.get("fecha", ""))
        fecha_trabajo_actual = str(row.get("fecha_trabajo") or "") or None
        fecha_anterior = fecha_trabajo_actual or fecha_limite_str

        fecha_limite: date | None = None
        if fecha_limite_str:
            try:
                fecha_limite = date.fromisoformat(fecha_limite_str)
            except ValueError:
                pass

        if fecha_limite is not None and fecha_limite <= hoy:
            n_descartadas += 1
            continue

        if fecha_limite is not None:
            tope = fecha_limite - timedelta(days=1)
            fechas_validas = [f for f in fechas_iso if hoy < date.fromisoformat(f) <= tope]
        else:
            tope = hoy + timedelta(days=horizonte_dias)
            fechas_validas = [f for f in fechas_iso if hoy < date.fromisoformat(f) <= tope]

        if not fechas_validas:
            plan.append({
                "task_id": task_id,
                "nombre": nombre,
                "fecha_anterior": fecha_anterior,
                "fecha_trabajo_sugerida": fecha_anterior,
                "fecha_limite": fecha_limite_str,
                "duracion_minutos": dur,
                "dificultad": diff,
                "motivo": "Sin margen para redistribuir: la fecha límite es inminente.",
            })
            continue

        # 6) Puntuar cada día candidato.
        candidatos: list[tuple[float, str, dict[str, Any] | None]] = []
        for f in fechas_validas:
            fdate = date.fromisoformat(f)
            study_f = float(study_iso.get(f, 0))
            acum_f  = float(acum_minutos.get(f, 0.0))
            combined = study_f + acum_f

            shrink_plan_f: dict[str, Any] | None = None

            # Si el día tiene estudio, intenta encoger la sesión para que la
            # tarea desplace tiempo de estudio en vez de apilarse encima.
            # Si está por encima del tope y no se puede recortar, infeasible.
            if study_f > 0:
                shrink_plan_f = _compute_shrink_plan(
                    f, int(study_f), acum_f, dur,
                    study_iso, plan_iso, plan_other_iso, committed_iso,
                )
                if shrink_plan_f is None and combined + dur > _CAP_MINUTOS_DIA:
                    candidatos.append((float("inf"), f, None))
                    continue

            pron      = float(pronostico_por_fecha.get(f, 5.0))
            weekend_f = _WEEKEND_FACTOR if fdate.weekday() >= 5 else 1.0
            score     = (pron * 100.0) * weekend_f + combined * (1.0 + diff / 5.0)

            if f in dias_examen:
                score += 300.0
            if max_diff_dia.get(f, 0) >= 4 and diff >= 4:
                score += diff * 60.0

            candidatos.append((score, f, shrink_plan_f))

        candidatos.sort(key=lambda x: (x[0], x[1]))
        mejor_score, mejor_fecha, mejor_shrink = candidatos[0]
        dia_lleno = mejor_score == float("inf")

        # 7) Aplicar shrink al ganador (sobre la copia local) si lo necesita.
        if mejor_shrink is not None and not dia_lleno:
            d_iso = mejor_shrink["date"]
            study_iso[d_iso] = mejor_shrink["after"]
            ajustes[d_iso]   = mejor_shrink["after"]
            for a_iso, added in mejor_shrink["absorbers"].items():
                new_a = study_iso.get(a_iso, 0) + int(added)
                study_iso[a_iso] = new_a
                ajustes[a_iso]   = new_a

        # 8) Datos para el motivo.
        acum_min_antes = float(acum_minutos.get(mejor_fecha, 0.0))
        pron_mejor     = float(pronostico_por_fecha.get(mejor_fecha, 5.0))
        concentracion_penalizada = diff >= 4 and max_diff_dia.get(mejor_fecha, 0) >= 4
        examen_en_ventana = dias_examen & set(fechas_validas)
        evito_examen = bool(examen_en_ventana) and mejor_fecha not in dias_examen

        # Actualizar acumuladores (tras decidir).
        acum_minutos[mejor_fecha] = acum_min_antes + dur
        if diff > max_diff_dia.get(mejor_fecha, 0):
            max_diff_dia[mejor_fecha] = diff

        fdate_mejor = date.fromisoformat(mejor_fecha)
        es_finde    = fdate_mejor.weekday() >= 5

        if dia_lleno:
            motivo = "Todos los días de la ventana superan el tope de 8 h; se asignó al menos cargado disponible."
        else:
            base = _motivo_asignacion(
                diff, dur, pron_mejor, acum_min_antes, es_finde,
                concentracion_penalizada, False,
            )
            prefijos: list[str] = []
            if evito_examen:
                fechas_exam_str = ", ".join(sorted(examen_en_ventana))
                prefijos.append(f"Movida fuera del día del examen ({fechas_exam_str})")
            if mejor_shrink is not None:
                prefijos.append(
                    f"se redujo la sesión de estudio de {mejor_fecha} "
                    f"({mejor_shrink['before']}→{mejor_shrink['after']} min) "
                    "para hacer hueco"
                )
            if prefijos:
                motivo = ". ".join(p[0].upper() + p[1:] for p in prefijos) + ". " + base
            else:
                motivo = base

        plan.append({
            "task_id": task_id,
            "nombre": nombre,
            "fecha_anterior": fecha_anterior,
            "fecha_trabajo_sugerida": mejor_fecha,
            "fecha_limite": fecha_limite_str,
            "duracion_minutos": dur,
            "dificultad": diff,
            "motivo": motivo,
        })

    # 9) Construir lista final de ajustes_estudio (sólo cambios netos).
    ajustes_estudio: list[dict[str, Any]] = []
    for iso in sorted(ajustes.keys()):
        new_val = ajustes[iso]
        old_val = original_study.get(iso, 0)
        if new_val == old_val:
            continue  # neto sin cambio: shrink + absorbió justo lo mismo
        plan_id = plan_iso.get(iso)
        if plan_id is None:
            continue
        ajustes_estudio.append({
            "fecha": iso,
            "plan_id": plan_id,
            "minutos_antes": old_val,
            "minutos_despues": new_val,
        })

    # 10) Mensaje final.
    cambiadas = sum(1 for p in plan if p["fecha_trabajo_sugerida"] != p["fecha_anterior"])

    if not plan and n_descartadas > 0:
        mensaje = (
            f"{n_descartadas} tarea{'s' if n_descartadas != 1 else ''} "
            "con fecha pasada o de hoy: no se pueden redistribuir."
        )
    elif not plan:
        mensaje = "No hay tareas movibles para organizar."
    elif cambiadas == 0 and not ajustes_estudio:
        mensaje = "Las tareas ya están en su distribución óptima."
    else:
        notas: list[str] = []
        if n_descartadas > 0:
            notas.append(f"{n_descartadas} con fecha pasada se omitieron")
        if ajustes_estudio:
            notas.append(f"{len(ajustes_estudio)} día(s) de estudio reajustados")
        sufijo = ("; " + "; ".join(notas) + ".") if notas else "."
        mensaje = f"Se redistribuyeron {cambiadas} de {len(plan)} tareas hasta su fecha límite{sufijo}"

    return {"plan": plan, "ajustes_estudio": ajustes_estudio, "mensaje": mensaje}
