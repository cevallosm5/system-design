from casos_de_uso.pagos import Pagos, Trabajador
from casos_de_uso.reservas import Reservas, NoExiste
from dominio.modelo import Espacio

from .http import API, Balanceador
from .repositorios import RepositorioMemoria, RepositorioSQLite
from .servicios import (CacheDisponibilidad, NotificadorEmail, NotificadorSMS,
                        PasarelaSimulada, RelojSimulado)


def catalogo():
    def recurso(nombre, tipo, sede="norte", calendario=None, unidades=None, hijos=()):
        return Espacio(nombre, hijos, calendario or nombre,
                       frozenset(unidades or (nombre,)), tipo, sede)

    a = recurso("cancha-principal-a", "cancha", calendario="cancha-principal", unidades=("a",))
    b = recurso("cancha-principal-b", "cancha", calendario="cancha-principal", unidades=("b",))
    principal = recurso("cancha-principal", "cancha", unidades=("a", "b"), hijos=(a, b))
    sala = recurso("sala-101", "sala", hijos=(recurso("proyector-101", "equipo"),))
    piso = Espacio("piso-1", (sala, recurso("sala-102", "sala")))
    biblioteca = Espacio("biblioteca", (piso, Espacio("piso-2", (recurso("sala-201", "sala"),))))
    complejo = Espacio("complejo", (principal, recurso("cancha-norte", "cancha"),
                                    *(recurso(x, "equipo") for x in ("balon", "red", "chalecos"))))
    return (Espacio("campus-norte", (biblioteca, complejo)),
            Espacio("campus-sur", (recurso("cancha-sur", "cancha", "sur"),)))


class ControlSimulado:
    def __init__(self, reloj, reservas, trabajador, pasarela, canales):
        self.reloj, self.reservas, self.trabajador = reloj, reservas, trabajador
        self.pasarela, self.canales = pasarela, canales

    def __call__(self, estado, metodo, partes, c, pasos):
        match metodo, partes:
            case "POST", ["reloj"]:
                self.reloj.avanzar(c["minutos"])
                self.reservas.vencer(estado, pasos)
            case "POST", ["trabajador"]:
                self.trabajador.ejecutar(estado, pasos, c.get("solo"))
            case "POST", ["proveedor"]:
                self.canales[c["sede"]].caido = c["caido"]
            case "POST", ["pasarela"]:
                self.pasarela.perder = c["perder"]
            case "GET", ["metricas"]:
                return 200, {"lecturas": estado.lecturas, "revision": estado.revision,
                             "cargos": len(self.pasarela.cargos),
                             "reembolsos": len(self.pasarela.reembolsos),
                             "pendientes": len(estado.cola), "muertos": len(estado.muertos),
                             "entregas": tuple(estado.entregados),
                             "garantias": {k: g.estado for k, g in estado.garantias.items()}}
            case _:
                raise NoExiste("Control inexistente")
        return 200, {"ok": True}


def construir(ruta_sqlite=None):
    reloj = RelojSimulado()
    cache = CacheDisponibilidad()
    reservas = Reservas(catalogo(), reloj, cache)
    inicial = reservas.estado_inicial()
    repositorio = RepositorioSQLite(ruta_sqlite, inicial) if ruta_sqlite else RepositorioMemoria(inicial)
    pasarela = PasarelaSimulada()
    pagos = Pagos(pasarela)
    canales = {"norte": NotificadorEmail(), "sur": NotificadorSMS()}
    control = ControlSimulado(reloj, reservas, Trabajador(pagos, canales), pasarela, canales)
    return Balanceador(API(f"api-{i}", repositorio, reservas, pagos, control) for i in range(1, 4))
