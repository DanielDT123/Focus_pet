"""
Lógica pura de distribución de sesiones de estudio.
Sin efectos secundarios ni dependencias de red.
"""
from __future__ import annotations

import json
from datetime import date, timedelta


def distribuir_sesiones(plan: dict, hoy: date) -> list[dict]:
    """
    Distribuye horas_totales*60 minutos entre los días disponibles desde mañana
    hasta fecha_limite-1 inclusive.

    Args:
        plan: Dict con nombre, fecha_limite (ISO str o date), horas_totales (float),
              dias_disponibles (JSON str con lista de ints 0-6, lunes=0),
              dias_excluidos (JSON str con lista de fechas ISO).
        hoy: Fecha actual; las sesiones empiezan en hoy+1.

    Returns:
        Lista de dicts [{fecha, minutos, nombre}]. Vacía si no hay días disponibles
        o si fecha_limite <= hoy.
    """
    # Parsear fecha límite: acepta str ISO o date directamente
    fl = plan.get("fecha_limite")
    fecha_limite: date = date.fromisoformat(fl) if isinstance(fl, str) else fl  # type: ignore[arg-type]

    # Sin sesiones si el plazo ya venció o es hoy mismo
    if fecha_limite <= hoy:
        return []

    horas_totales = float(plan.get("horas_totales") or 0)
    nombre = str(plan.get("nombre", ""))

    # Días de semana permitidos (weekday 0=lunes … 6=domingo)
    raw_dias = plan.get("dias_disponibles", "[]")
    dias_permitidos: set[int] = set(
        json.loads(raw_dias) if isinstance(raw_dias, str) else raw_dias
    )

    # Fechas ISO excluidas explícitamente (vacaciones, festivos, etc.)
    raw_excl = plan.get("dias_excluidos", "[]")
    dias_excluidos: set[str] = set(
        json.loads(raw_excl) if isinstance(raw_excl, str) else raw_excl
    )

    # Construir lista de días candidatos: desde mañana hasta fecha_limite - 1
    candidatos: list[date] = []
    dia = hoy + timedelta(days=1)
    while dia < fecha_limite:
        if dia.weekday() in dias_permitidos and dia.isoformat() not in dias_excluidos:
            candidatos.append(dia)
        dia += timedelta(days=1)

    if not candidatos:
        return []

    # Distribución equitativa: base + sobrante en el primer día
    minutos_totales = int(round(horas_totales * 60))
    n = len(candidatos)
    minutos_base = minutos_totales // n
    sobrante = minutos_totales % n

    sesiones: list[dict] = []
    for i, d in enumerate(candidatos):
        mins = minutos_base + (sobrante if i == 0 else 0)
        sesiones.append({"fecha": d.isoformat(), "minutos": mins, "nombre": nombre})

    return sesiones
