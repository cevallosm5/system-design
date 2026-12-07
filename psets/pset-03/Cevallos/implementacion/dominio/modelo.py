from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .regla_prioridad import PrioridadAntes18


class Conflicto(ValueError):
    pass


@dataclass(frozen=True)
class Franja:
    inicio: datetime
    minutos: int

    def __post_init__(self):
        if (type(self.minutos) is not int or not 0 < self.minutos <= 1440
                or self.inicio.tzinfo or self.inicio.second or self.inicio.microsecond
                or self.fin > self.inicio.replace(hour=0, minute=0) + timedelta(days=1)):
            raise ValueError("Franja inválida")

    @property
    def fin(self):
        return self.inicio + timedelta(minutes=self.minutos)

    def solapa(self, otra):
        return self.inicio < otra.fin and otra.inicio < self.fin


@dataclass(frozen=True)
class Dinero:
    centavos: int
    moneda: str = "USD"

    def __post_init__(self):
        if type(self.centavos) is not int or self.centavos <= 0 or self.moneda != "USD":
            raise ValueError("Importe inválido")


@dataclass(frozen=True)
class Reserva:
    id: str
    titular: str
    recurso: str
    franja: Franja
    rol: str
    unidades: frozenset[str]
    sede: str
    tipo: str
    equipo: tuple[str, ...] = ()
    observaciones: str = ""
    estado: str = "CONFIRMADA"

    @property
    def fecha_hora_inicio(self):
        return self.franja.inicio

    @property
    def requiere_garantia(self):
        return self.rol == "estudiante" and self.tipo == "cancha"


@dataclass(frozen=True)
class Evento:
    tipo: str
    reserva: Reserva


class Calendario:
    """Raíz por recurso físico, con las mitades dentro de la misma frontera."""

    def __init__(self):
        self._reservas = {}
        self._bloqueos = ()

    def buscar(self, identificador):
        return self._reservas.get(identificador)

    def reservas(self):
        return tuple(self._reservas.values())

    def cruces(self, franja, unidades):
        return tuple(r for r in self.reservas() if r.estado == "CONFIRMADA"
                     and r.unidades & unidades and r.franja.solapa(franja))

    def bloqueado(self, franja, unidades):
        return any(f.solapa(franja) and u & unidades for f, u in self._bloqueos)

    def libre(self, franja, unidades):
        return not self.bloqueado(franja, unidades) and not self.cruces(franja, unidades)

    def validar(self, nueva, ahora):
        if nueva.id in self._reservas:
            raise Conflicto("Identificador repetido")
        if nueva.franja.inicio <= ahora:
            raise Conflicto("La fecha ya pasó")
        if self.bloqueado(nueva.franja, nueva.unidades):
            raise Conflicto("Horario bloqueado")
        cruces = self.cruces(nueva.franja, nueva.unidades)
        prioridad = nueva.rol == "capitan" and PrioridadAntes18().tiene_prioridad(nueva.franja.inicio)
        if any(not prioridad or r.rol != "estudiante" or r.recurso != nueva.recurso or r.franja.inicio <= ahora for r in cruces):
            raise Conflicto("Horario ocupado")
        activas = sum(r.estado == "CONFIRMADA" and r.titular == nueva.titular
                      and r.recurso == nueva.recurso
                      and r.franja.inicio.date() == nueva.franja.inicio.date()
                      for r in self.reservas() if r not in cruces)
        if nueva.rol == "estudiante" and activas >= 2:
            raise Conflicto("Límite de 2 reservas por recurso y día")
        return cruces

    def reservar(self, nuevas, ahora):
        # Se valida sobre una copia de trabajo. Una excepción descarta todo el lote.
        trabajo = Calendario()
        trabajo._reservas = self._reservas.copy()
        trabajo._bloqueos = self._bloqueos
        eventos = []
        for nueva in nuevas:
            for anterior in trabajo.validar(nueva, ahora):
                eventos.extend(trabajo.cancelar(anterior.id, "ANULADA"))
            trabajo._reservas[nueva.id] = nueva
            eventos.append(Evento("ocupada", nueva))
        self._reservas = trabajo._reservas
        return tuple(eventos)

    def cancelar(self, identificador, estado):
        anterior = self.buscar(identificador)
        if anterior is None or anterior.estado != "CONFIRMADA":
            raise Conflicto("Reserva inactiva")
        if estado not in {"CANCELADA", "ANULADA", "NO_SHOW"}:
            raise ValueError("Resultado inválido")
        nueva = replace(anterior, estado=estado)
        self._reservas[identificador] = nueva
        return (Evento("liberada", nueva),)

    def bloquear(self, franja, unidades):
        cruces = self.cruces(franja, unidades)
        self._bloqueos += ((franja, unidades),)
        return tuple(evento for r in cruces for evento in self.cancelar(r.id, "ANULADA"))


@dataclass(frozen=True)
class Espacio:
    id: str
    hijos: tuple = ()
    calendario: str = ""
    unidades: frozenset[str] = frozenset()
    tipo: str = ""
    sede: str = ""

    def disponibles(self, franja, libre):
        propios = (self.id,) if self.calendario and libre(self, franja) else ()
        return propios + tuple(x for hijo in self.hijos for x in hijo.disponibles(franja, libre))

    def recorrido(self):
        yield self
        for hijo in self.hijos:
            yield from hijo.recorrido()


@dataclass(frozen=True)
class Oferta:
    id: str
    titular: str
    recurso: str
    franja: Franja
    vence: datetime
    estado: str = "PENDIENTE"

    def cerrar(self, estado, ahora):
        if self.estado != "PENDIENTE":
            raise Conflicto("Oferta cerrada")
        expiró = ahora >= self.vence
        if estado not in {"ACEPTADA", "VENCIDA", "NO_DISPONIBLE"} or expiró != (estado == "VENCIDA"):
            raise Conflicto("Oferta vencida o transición inválida")
        return replace(self, estado=estado)


@dataclass(frozen=True)
class Garantia:
    reserva_id: str
    importe: Dinero
    cargo: str
    estado: str = "COBRADA"

    def resolver(self, resultado):
        estado = {"ANULADA": "REEMBOLSADA", "CANCELADA": "REEMBOLSADA",
                  "NO_SHOW": "RETENIDA"}[resultado]
        return replace(self, estado=estado) if self.estado == "COBRADA" else self
