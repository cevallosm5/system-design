from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from dominio.modelo import Dinero


class RepositorioReservas(Protocol):
    def transaccion(self) -> AbstractContextManager: ...


class Reloj(Protocol):
    def ahora(self) -> datetime: ...


class Cache(Protocol):
    def leer(self, clave: tuple, ahora: datetime) -> tuple | None: ...
    def guardar(self, clave: tuple, valor: tuple, ahora: datetime) -> None: ...


class Notificador(Protocol):
    def enviar(self, destinatario: str, texto: str) -> str: ...


class PasarelaPagos(Protocol):
    def cobrar(self, operacion: str, importe: Dinero) -> str: ...
    def reembolsar(self, operacion: str, cargo: str) -> None: ...
