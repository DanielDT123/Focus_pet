"""
Modelos ORM para tareas y gamificación de un único usuario.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, Float, Integer, String, Text, Time

from database import Base


class Task(Base):
    """
    Una tarea con fecha, hora, dificultad y estado de completado.

    Puntos (+10 + 2*dificultad por cada tarea completada) y racha (días
    seguidos con al menos una tarea completada en esa fecha planeada)
    se calculan en el backend a partir de las filas guardadas aquí.
    """

    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String(200), nullable=False)
    fecha = Column(Date, nullable=False)
    hora = Column(Time, nullable=True)
    # Dificultad de 1 a 5 (validación también en FastAPI/forms)
    dificultad = Column(Integer, nullable=False, default=1)
    duracion_minutos = Column(Integer, nullable=False, default=30)
    completada = Column(Boolean, nullable=False, default=False)
    # Added via ALTER TABLE in startup; True for auto-generated study session tasks.
    is_estudio = Column(Integer, nullable=False, default=0)
    # Added via ALTER TABLE in startup; True = organizer may reschedule the work date.
    movible = Column(Boolean, default=True, nullable=False)
    # When set, the day the task will actually be worked on (movable tasks only).
    # fecha remains the deadline; fecha_trabajo is where it appears on the calendar.
    fecha_trabajo = Column(Date, nullable=True)


# ATENCIÓN: si focuspet.db ya existe en disco, la tabla `study_plans` no se
# creará automáticamente para una BD ya inicializada (SQLAlchemy `create_all`
# sólo crea las que faltan, lo cual normalmente sí basta — pero si alteras
# columnas de esta clase posteriormente NO hay sistema de migraciones). En ese
# caso, borra focuspet.db o ejecuta el CREATE TABLE manualmente vía SQLite CLI.
class StudyPlan(Base):
    """
    Plan de estudio con horas totales repartidas entre días disponibles
    hasta una fecha límite. La distribución concreta se calcula on-demand
    en `ai/planificador_estudio.py` y no se persiste — sólo el plan.
    """

    __tablename__ = "study_plans"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String(200), nullable=False)
    fecha_limite = Column(Date, nullable=False)
    horas_totales = Column(Float, nullable=False, default=0.0)
    # JSON con lista de ints 0-6 (lunes=0 … domingo=6)
    dias_disponibles = Column(String(64), nullable=False, default="[]")
    horas_por_dia = Column(Float, nullable=False, default=0.0)
    # JSON con lista de fechas ISO ("YYYY-MM-DD") excluidas
    dias_excluidos = Column(String(2000), nullable=False, default="[]")
    creado_en = Column(DateTime, nullable=False, default=datetime.utcnow)
    activo = Column(Boolean, nullable=False, default=True)
    # Added via ALTER TABLE in startup; JSON list of ISO dates marked as completed.
    sesiones_completadas = Column(Text, nullable=False, default="[]")


class DailyConfig(Base):
    """Objetivo de minutos de trabajo para un día concreto.

    Alimentado automáticamente desde StudyPlan al crear/borrar planes,
    y ajustable manualmente desde la vista lista.
    minutos_completados > 0 indica que el usuario ya marcó la sesión como hecha.
    """

    __tablename__ = "daily_configs"

    fecha = Column(Date, primary_key=True)
    minutos_objetivo = Column(Integer, nullable=False, default=0)
    # Added via ALTER TABLE in startup (not a real SQLAlchemy migration).
    minutos_completados = Column(Integer, nullable=False, default=0)
