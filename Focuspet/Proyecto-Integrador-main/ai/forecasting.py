"""
Predicción de carga por día (0–10) y colores de riesgo para fechas límite.

Combina un prior genérico, el patrón por día de la semana (pandas/numpy),
una tendencia con Ridge (sklearn) y, si hay datos suficientes, suavizado
SimpleExpSmoothing (statsmodels).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

try:
    from statsmodels.tsa.holtwinters import SimpleExpSmoothing
except ImportError:  # pragma: no cover
    SimpleExpSmoothing = None  # type: ignore


def _escalar_0_10(valores: np.ndarray) -> np.ndarray:
    """
    Escala un vector a rango [0, 10]. Si es casi constante, devuelve 5 en todos.
    """
    v = valores.astype(float)
    if v.size == 0:
        return v
    mn, mx = float(np.min(v)), float(np.max(v))
    if mx - mn < 1e-6:
        return np.full_like(v, 5.0, dtype=float)
    return np.clip((v - mn) / (mx - mn) * 10.0, 0.0, 10.0)


def _serie_diaria(df: pd.DataFrame, desde: date, hasta: date) -> pd.Series:
    """
    Minutos totales por día calendario entre `desde` y `hasta` (ceros si no hay tareas).
    """
    idx = pd.date_range(desde, hasta, freq="D")
    serie = pd.Series(0.0, index=idx)
    if df.empty:
        return serie
    agg = df.groupby(df["fecha"])["duracion_minutos"].sum()
    for d, val in agg.items():
        if desde <= d <= hasta:
            serie.loc[pd.Timestamp(d)] = float(val)
    return serie.astype(float)


def _carga_pendientes_por_dia(
    pending_rows: list[dict[str, Any]] | None,
    fechas: list[date],
) -> np.ndarray:
    """
    Intensidad ponderada de tareas pendientes en cada fecha del rango.

    intensidad = sum(duracion_minutos/60 * (1 + dificultad/5)) por día,
    saturada en 10 para que se mueva en la misma escala que el resto de
    componentes. Días sin tareas pendientes devuelven 0 (no aportan señal
    y luego se ignoran al fusionar).
    """
    salida = np.zeros(len(fechas), dtype=float)
    if not pending_rows:
        return salida
    df = pd.DataFrame(pending_rows)
    if df.empty:
        return salida
    df["fecha"] = pd.to_datetime(df["fecha"]).dt.date
    df["duracion_minutos"] = pd.to_numeric(df["duracion_minutos"], errors="coerce").fillna(0.0)
    df["dificultad"] = pd.to_numeric(df.get("dificultad", 1), errors="coerce").fillna(1.0)

    for i, f in enumerate(fechas):
        sub = df[df["fecha"] == f]
        if sub.empty:
            continue
        inten = float((sub["duracion_minutos"] / 60.0 * (1.0 + sub["dificultad"] / 5.0)).sum())
        salida[i] = min(10.0, inten)
    return salida


def pronosticar_siguientes_dias(
    history_rows: list[dict[str, Any]],
    hoy: date,
    pending_rows: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """
    Calcula la carga prevista (0–10) para los próximos 7 días a partir de `hoy`.

    Args:
        history_rows: histórico de tareas (todas, se filtra a fecha<=hoy internamente).
        hoy: fecha de referencia.
        pending_rows: tareas pendientes (no completadas). Cuando se proveen,
            su carga ponderada por día actúa como señal forward-looking que
            domina el día concreto en el que caen — útil sobre todo cuando
            no hay suficiente histórico para que dow/trend aporten algo.

    Returns:
        Tupla (lista de dicts con fecha y nivel, mapa ISO fecha -> nivel 0–10).
    """
    df = pd.DataFrame(history_rows)
    if df.empty:
        df = pd.DataFrame(columns=["fecha", "duracion_minutos"])
    else:
        df["fecha"] = pd.to_datetime(df["fecha"]).dt.date
        df["duracion_minutos"] = pd.to_numeric(df["duracion_minutos"], errors="coerce").fillna(0.0)

    fechas_sem = [hoy + timedelta(days=i) for i in range(8)]

    # Prior neutro: todos los días en el centro de la escala
    prior = np.array([5.0] * 8, dtype=float)

    # Componente por día de la semana (promedio histórico de minutos)
    dow_component = np.array([5.0] * 8, dtype=float)
    df_pasado = df[df["fecha"] <= hoy] if not df.empty else df
    if len(df_pasado) >= 3:
        tmp = df_pasado.assign(dow=df_pasado["fecha"].apply(lambda x: x.weekday()))
        por_dow = tmp.groupby("dow")["duracion_minutos"].mean()
        media_global = float(tmp["duracion_minutos"].mean()) if len(tmp) else 0.0
        raw = []
        for f in fechas_sem:
            m = por_dow.get(f.weekday())
            raw.append(float(m) if m is not None and not np.isnan(m) else media_global)
        dow_component = _escalar_0_10(np.array(raw, dtype=float))

    # Componente de tendencia (Ridge sobre índice de tiempo)
    trend_component = np.array([5.0] * 8, dtype=float)
    if len(df_pasado) >= 7:
        desde = df_pasado["fecha"].min()
        serie = _serie_diaria(df_pasado, desde, hoy)
        y = serie.to_numpy(dtype=float)
        x = np.arange(len(y), dtype=float).reshape(-1, 1)
        try:
            modelo = Ridge(alpha=2.0)
            modelo.fit(x, y)
            futuro_x = np.arange(len(y), len(y) + 8, dtype=float).reshape(-1, 1)
            pred = modelo.predict(futuro_x)
            trend_component = _escalar_0_10(pred)
        except Exception:
            trend_component = np.array([5.0] * 8, dtype=float)

    # Componente statsmodels: suavizado + pronóstico corto
    ses_component = np.array([5.0] * 8, dtype=float)
    if SimpleExpSmoothing is not None and df_pasado["fecha"].nunique() >= 14:
        desde = df_pasado["fecha"].min()
        serie = _serie_diaria(df_pasado, desde, hoy)
        y = serie.to_numpy(dtype=float)
        try:
            fit = SimpleExpSmoothing(y, initialization_method="estimated").fit(optimized=True)
            fore = fit.forecast(8)
            ses_component = _escalar_0_10(np.asarray(fore, dtype=float))
        except Exception:
            ses_component = np.array([5.0] * 8, dtype=float)

    # Componente forward-looking: tareas pendientes de los próximos 7 días.
    # Aporta una señal real en días con trabajo planificado, incluso cuando
    # no hay histórico suficiente (caso típico: usuario nuevo).
    pending_component = _carga_pendientes_por_dia(pending_rows, fechas_sem)

    # Mezcla ponderada según días únicos de historia (no filas):
    # — <3 días:   sin señal real, solo prior neutro
    # — 3-6 días:  dow se basa en ~1 obs/día-semana → prior domina, dow moderado
    # — 7-13 días: semana completa cubierta → dow confiable, trend aporta dirección
    # — ≥14 días:  SES captura nivel reciente mejor que trend a corto plazo
    n_dias = df_pasado["fecha"].nunique() if not df_pasado.empty else 0
    if n_dias < 3:
        final = prior.copy()
    elif n_dias < 7:
        w_prior, w_dow, w_trend = 0.45, 0.35, 0.20
        final = w_prior * prior + w_dow * dow_component + w_trend * trend_component
    elif n_dias < 14:
        w_prior, w_dow, w_trend = 0.25, 0.45, 0.30
        final = w_prior * prior + w_dow * dow_component + w_trend * trend_component
    else:
        w_prior, w_dow, w_trend, w_ses = 0.10, 0.25, 0.30, 0.35
        final = w_prior * prior + w_dow * dow_component + w_trend * trend_component + w_ses * ses_component

    # Override per-day: en los días que tienen trabajo pendiente real, ese
    # dato manda sobre los componentes históricos. Mezcla 40/60: el 60 % es la
    # carga real planificada (pending), el 40 % es el contexto histórico
    # (que sigue aportando p. ej. el patrón típico del día de la semana).
    # Días sin pendientes se quedan con el blend histórico intacto.
    mask_pend = pending_component > 0
    if mask_pend.any():
        final = np.where(mask_pend, 0.4 * final + 0.6 * pending_component, final)

    final = np.clip(final, 0.0, 10.0)

    salida: list[dict[str, Any]] = []
    mapa: dict[str, float] = {}
    for i, f in enumerate(fechas_sem):
        nivel = round(float(final[i]), 2)
        iso = f.isoformat()
        mapa[iso] = nivel
        color = "verde" if nivel < 4 else ("amarillo" if nivel < 7 else "rojo")
        salida.append({"fecha": iso, "carga_0_10": nivel, "color_carga": color})

    return salida, mapa


def _generar_explicacion(
    load: float,
    mins_otros: float,
    diff: int,
    dur: float,
    riesgo: str,
) -> str:
    """Genera una explicación legible del nivel de riesgo de una tarea."""
    partes: list[str] = []
    if load >= 7:
        partes.append(f"pronóstico alto ({load:.1f}/10)")
    elif load >= 4:
        partes.append(f"pronóstico moderado ({load:.1f}/10)")
    else:
        partes.append(f"pronóstico bajo ({load:.1f}/10)")

    horas_otras = mins_otros / 60.0
    if horas_otras >= 1:
        partes.append(f"{horas_otras:.1f} h de otras tareas ese día")

    if diff >= 4:
        partes.append(f"dificultad {diff}/5")

    base = " · ".join(partes)
    if riesgo == "alto":
        return f"Riesgo alto — {base}. Considera mover a un día con menor carga."
    if riesgo == "medio":
        return f"Riesgo medio — {base}."
    return f"Margen suficiente — {base}."


def evaluar_riesgos_limite(
    tareas_pendientes: list[dict[str, Any]],
    carga_por_fecha: dict[str, float],
) -> list[dict[str, Any]]:
    """
    Asigna verde / amarillo / rojo a cada tarea pendiente según:
    - carga pronosticada del día
    - minutos de otras tareas ese mismo día (excluye la tarea evaluada)
    - dificultad propia vs capacidad disponible (término de tensión)
    """
    minutos_dia: dict[str, float] = {}
    for t in tareas_pendientes:
        f = str(t.get("fecha", ""))
        if not f:
            continue
        minutos_dia[f] = minutos_dia.get(f, 0.0) + float(t.get("duracion_minutos") or 0)

    resultado: list[dict[str, Any]] = []
    for t in tareas_pendientes:
        fid = int(t["id"])
        fnombre = str(t.get("nombre", ""))
        ffecha = str(t.get("fecha", ""))
        if not ffecha:
            continue

        dur = float(t.get("duracion_minutos") or 0)
        load = float(carga_por_fecha.get(ffecha, 5.0))
        mins = max(0.0, float(minutos_dia.get(ffecha, 0.0)) - dur)
        diff = int(t.get("dificultad", 3))

        horas_otras = np.clip(mins / 60.0, 0.0, 8.0)
        # Tensión: tarea difícil y larga en día de alta carga pronosticada
        tension = min(5.0, max(0.0, (diff - 1) * (load / 10.0) * (dur / 120.0)))
        puntaje = load + horas_otras * (1.0 + diff / 5.0) + tension

        if puntaje < 6.0:
            riesgo, color = "bajo", "verde"
        elif puntaje < 10.0:
            riesgo, color = "medio", "amarillo"
        else:
            riesgo, color = "alto", "rojo"

        resultado.append(
            {
                "task_id": fid,
                "nombre": fnombre,
                "fecha": ffecha,
                "riesgo": riesgo,
                "color": color,
                "puntaje_interno": round(float(puntaje), 2),
                "explicacion": _generar_explicacion(load, mins, diff, dur, riesgo),
            }
        )
    return resultado
