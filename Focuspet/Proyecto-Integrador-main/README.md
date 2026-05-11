# FocusPet

Gestor de tareas local con gamificación y predicción de carga de trabajo mediante IA ligera. Sin registro, sin servicios externos — todo corre en tu máquina.

## Características

- **Calendario mensual** con colores de carga de trabajo pronosticada por día
- **Lista diaria** con presupuesto de minutos y CRUD completo de tareas
- **Planes de estudio** que distribuyen sesiones automáticamente entre tus días disponibles
- **Organizador IA** que redistribuye tareas pendientes según la carga prevista
- **Gamificación**: puntos, racha de días y estado de mascota (triste → normal → feliz → épico)
- **Pronóstico de 8 días** usando regresión Ridge + suavizado exponencial (sklearn / statsmodels)

## Stack

| Capa | Tecnología |
|---|---|
| Web | FastAPI + Jinja2 (SSR) |
| Base de datos | SQLite via SQLAlchemy |
| IA / forecasting | NumPy, pandas, scikit-learn, statsmodels |
| Frontend | Vanilla JS + CSS (sin frameworks) |

## Requisitos

- Python 3.10 o superior

## Instalación y ejecución

```powershell
# 1. Crear entorno virtual
python -m venv .venv
.venv\Scripts\Activate.ps1   # Windows PowerShell
# source .venv/bin/activate  # macOS / Linux

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Arrancar el servidor
uvicorn main:app --reload
```

Abre `http://127.0.0.1:8000` en tu navegador. La base de datos `focuspet.db` se crea automáticamente al primer arranque.

## Estructura del proyecto

```
├── main.py                   # Rutas FastAPI, lógica de negocio, contexto de navegación
├── models.py                 # Modelos SQLAlchemy (Task, StudyPlan, DailyConfig)
├── database.py               # Engine SQLite + sesión de DB
├── ai/
│   ├── forecasting.py        # Pronóstico de carga + evaluación de riesgos
│   ├── organizador.py        # Redistribución de tareas pendientes
│   └── planificador_estudio.py  # Distribución de sesiones de estudio
├── templates/                # Vistas Jinja2
│   ├── base.html
│   ├── calendario.html
│   ├── lista.html
│   └── planificacion.html
└── static/
    ├── app.js                # Llamadas a la API JSON + actualización del DOM
    └── style.css
```

## Vistas principales

| Ruta | Vista |
|---|---|
| `/calendario` | Cuadrícula mensual con colores de carga y pronóstico |
| `/lista` | Lista de tareas del día con CRUD y objetivo diario de minutos |
| `/planificacion` | Planes de estudio: crear, ver sesiones, eliminar |

## API JSON

```
GET  /api/forecast                  → pronóstico 8 días + riesgos por tarea
GET  /api/organizar                 → plan de redistribución de tareas
POST /api/organizar/aplicar         → aplica el plan (mueve fechas en DB)
GET  /api/sesiones-estudio          → sesiones derivadas de planes activos
```

## Modelo de datos

| Tabla | Descripción |
|---|---|
| `tasks` | Tareas: nombre, fecha, duración (min), dificultad 1–5, completada |
| `study_plans` | Planes de estudio con días disponibles y fecha límite |
| `daily_configs` | Objetivo de minutos por día (se recalcula al modificar planes) |

> No hay migraciones automáticas. Para añadir columnas a tablas existentes consulta el patrón `ALTER TABLE` en el `startup_event` de `main.py`.

## Gamificación

Calculada en cada petición a partir de las tareas completadas (nunca se persiste):

- **Puntos:** `10 + dificultad × 2` por tarea completada
- **Racha:** días consecutivos hasta hoy con al menos una tarea completada en su fecha planeada
- **Estado de la mascota:** triste (0) → normal (100 pts) → feliz (300 pts) → épico (600 pts)

## Licencia

MIT
