import pickle
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
from threading import RLock


class RepositorioMemoria:
    def __init__(self, inicial):
        self._estado = deepcopy(inicial)
        self._lock = RLock()

    @contextmanager
    def transaccion(self):
        with self._lock:
            trabajo = deepcopy(self._estado)
            yield trabajo
            self._estado = trabajo


class RepositorioSQLite:
    """Un snapshot privado de la simulación, protegido por BEGIN IMMEDIATE."""

    def __init__(self, ruta, inicial):
        self.ruta = ruta
        with self._conexion() as db:
            db.execute("CREATE TABLE IF NOT EXISTS estado (id INTEGER PRIMARY KEY, datos BLOB)")
            db.execute("INSERT OR IGNORE INTO estado VALUES (1, ?)", (pickle.dumps(inicial),))

    @contextmanager
    def _conexion(self):
        db = sqlite3.connect(self.ruta, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def transaccion(self):
        with self._conexion() as db:
            db.execute("BEGIN IMMEDIATE")
            datos, = db.execute("SELECT datos FROM estado WHERE id=1").fetchone()
            trabajo = pickle.loads(datos)
            yield trabajo
            db.execute("UPDATE estado SET datos=? WHERE id=1", (pickle.dumps(trabajo),))
