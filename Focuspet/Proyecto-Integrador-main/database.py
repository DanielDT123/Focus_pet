"""
Configuración de la base de datos SQLite y sesión SQLAlchemy.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

# Archivo SQLite en el directorio del proyecto
DATABASE_URL = "sqlite:///./focuspet.db"

# check_same_thread=False permite usar SQLite desde FastAPI (varios hilos)
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    """
    Generador de sesión de base de datos para inyección en rutas FastAPI.
    Cierra la sesión al terminar la petición.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
