import json
import re
from copy import deepcopy
from datetime import date, datetime, time
from threading import Lock

from casos_de_uso.puertos import RepositorioReservas
from casos_de_uso.reservas import NoExiste, Prohibido
from dominio.modelo import Conflicto, Dinero, Franja


def franja(cuerpo, version):
    fecha = cuerpo["fecha"]
    if not isinstance(fecha, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha):
        raise ValueError("Fecha inválida; se requiere AAAA-MM-DD")
    dia = date.fromisoformat(fecha)
    if version == "v1":
        hora = cuerpo["hora"]
        if type(hora) is not int or not 0 <= hora < 24:
            raise ValueError("Hora inválida")
        return Franja(datetime.combine(dia, time(hora)), 60)
    inicio = cuerpo["inicio"]
    if not isinstance(inicio, str) or not re.fullmatch(r"\d{2}:\d{2}", inicio):
        raise ValueError("Inicio inválido; se requiere HH:MM")
    return Franja(datetime.combine(dia, time.fromisoformat(inicio)), cuerpo["duracion_min"])


def representar(reserva, version):
    inicio = reserva.franja.inicio
    comunes = {"id": reserva.id, "titular": reserva.titular, "recurso": reserva.recurso,
               "estado": reserva.estado, "fecha": inicio.date().isoformat(),
               "equipo": reserva.equipo, "observaciones": reserva.observaciones}
    if version == "v1":
        return {**comunes, "hora": inicio.hour}
    return {**comunes, "inicio": inicio.strftime("%H:%M"), "duracion_min": reserva.franja.minutos}


class API:
    def __init__(self, nombre, repositorio: RepositorioReservas, reservas, pagos, control=None):
        self.nombre = nombre
        self.repositorio = repositorio
        self.reservas = reservas
        self.pagos = pagos
        self.control = control
        self.activa = True

    def health(self):
        return self.activa

    def atender(self, metodo, ruta, cuerpo, cabeceras):
        pasos = []
        ruta = "/" + ruta.strip("/")
        version, *partes = ruta[1:].split("/")
        clave = next((v for k, v in cabeceras.items() if k.lower() == "idempotency-key"), None)
        protegida = metodo == "POST" and ruta in ("/v2/reservas", "/v2/pagos")
        if not isinstance(cuerpo, dict):
            return 400, {"error": "Se requiere un objeto JSON"}, pasos
        if protegida and (not isinstance(clave, str) or not clave.strip()):
            return 400, {"error": "Falta Idempotency-Key"}, pasos
        identidad = metodo, ruta, clave
        try:
            huella = json.dumps(cuerpo, sort_keys=True, separators=(",", ":"), allow_nan=False)
            with self.repositorio.transaccion() as estado:
                if protegida and identidad in estado.idempotencia:
                    anterior, codigo, datos = estado.idempotencia[identidad]
                    if anterior != huella:
                        return 422, {"error": "Clave reutilizada con otro cuerpo"}, pasos
                    if codigo is not None:
                        return codigo, deepcopy(datos), ["Respuesta idempotente recuperada"]
                trabajo = deepcopy(estado) if protegida else estado
                try:
                    codigo, datos = self.despachar(trabajo, metodo, version, partes, cuerpo, pasos)
                except ConnectionError as error:
                    if not protegida:
                        raise
                    # La respuesta es transitoria, pero la clave ya quedó ligada al cuerpo.
                    estado.idempotencia[identidad] = huella, None, None
                    return 503, {"error": str(error)}, pasos
                except (ValueError, KeyError, TypeError, OverflowError) as error:
                    if not protegida:
                        raise
                    codigo, datos = self.error(error)
                else:
                    if protegida:
                        estado.__dict__.update(trabajo.__dict__)
                if protegida:
                    estado.idempotencia[identidad] = huella, codigo, deepcopy(datos)
        except ConnectionError as error:
            return 503, {"error": str(error)}, pasos
        except (ValueError, KeyError, TypeError, OverflowError) as error:
            codigo, datos = self.error(error)
        return codigo, datos, pasos

    @staticmethod
    def error(error):
        codigo = {NoExiste: 404, Prohibido: 403, Conflicto: 409}.get(type(error), 400)
        return codigo, {"error": str(error)}

    def despachar(self, estado, metodo, version, partes, c, pasos):
        if version == "_sim" and self.control:
            return self.control(estado, metodo, partes, c, pasos)
        if version not in ("v1", "v2"):
            raise NoExiste("Versión inexistente")
        match metodo, partes:
            case "GET", ["disponibilidad"]:
                return 200, {"libres": self.reservas.disponibilidad(estado, c["recurso"], franja(c, version))}
            case "GET", ["reservas", identificador]:
                return 200, representar(self.reservas.buscar(estado, identificador), version)
            case "GET", ["reservas"]:
                reservas = (self.reservas.buscar(estado, i) for i in estado.indice)
                return 200, [representar(r, version) for r in reservas if r.titular == c["titular"]]
            case "POST", ["reservas"] | ["recurrentes"]:
                es_serie = partes == ["recurrentes"]
                semanas = c["semanas"] if es_serie else 1
                if es_serie and (type(semanas) is not int or not 2 <= semanas <= 8):
                    raise ValueError("Se requieren de 2 a 8 semanas")
                nuevas = self.reservas.reservar(estado, c["titular"], c.get("rol", "estudiante"),
                                               c["recurso"], franja(c, version), pasos, semanas,
                                               tuple(c.get("equipo", ())), c.get("observaciones", ""))
                datos = [representar(r, version) for r in nuevas]
                return 201, datos if es_serie else datos[0]
            case "DELETE", ["reservas", identificador]:
                actual = self.reservas.buscar(estado, identificador)
                admin = c.get("rol") == "administrador"
                if actual.titular != c["titular"] and not admin:
                    raise Prohibido("Reserva ajena")
                if actual.estado != "CONFIRMADA":
                    return 200, representar(actual, version)
                final = self.reservas.cancelar(estado, identificador, c["titular"], admin, pasos)
                return 200, representar(final, version)
            case "POST", ["bloqueos"] if version == "v2":
                if c.get("rol") != "administrador":
                    raise Prohibido("Solo administrador")
                asignaciones = [(x["recurso"], franja(x, version)) for x in c["asignaciones"]]
                return 201, self.reservas.bloquear(estado, c["motivo"], asignaciones, c.get("equipo", ()), pasos)
            case "POST", ["lista-espera"] if version == "v2":
                posicion = self.reservas.unirse(estado, c["titular"], c["recurso"], franja(c, version), pasos)
                return 201, {"en_espera": posicion}
            case "GET", ["ofertas"] if version == "v2":
                return 200, [{"id": o.id, "estado": o.estado, "recurso": o.recurso,
                              "vence": o.vence.isoformat()} for o in estado.ofertas.values()
                             if o.titular == c["titular"]]
            case "POST", ["ofertas", identificador, "aceptar"] if version == "v2":
                reserva = self.reservas.aceptar(estado, identificador, c["titular"], pasos)
                return 201, representar(reserva, version)
            case "POST", ["pagos"] if version == "v2":
                reserva = self.reservas.buscar(estado, c["reserva_id"])
                if not reserva.requiere_garantia:
                    raise Conflicto("La reserva no requiere garantía")
                garantia = self.pagos.cobrar(estado, reserva.id, Dinero(c["centavos"]))
                pasos.append("Pagos: cargo confirmado")
                return 200, {"cargo": garantia.cargo, "estado": garantia.estado}
            case _:
                raise NoExiste("Ruta inexistente")


class Balanceador:
    def __init__(self, instancias):
        self.instancias = tuple(instancias)
        self._turno = 0
        self._lock = Lock()

    def solicitar(self, metodo, ruta, cuerpo=None, cabeceras=None, *, perder=False, caer=False):
        with self._lock:
            for _ in self.instancias:
                api = self.instancias[self._turno]
                self._turno = (self._turno + 1) % len(self.instancias)
                if api.health():
                    break
            else:
                return "balanceador", 503, {"error": "Sin instancias sanas"}, []
        codigo, datos, pasos = api.atender(metodo, ruta, {} if cuerpo is None else cuerpo, cabeceras or {})
        if caer:
            api.activa = False
            pasos.append(f"Health check: {api.nombre} fuera de servicio")
        if perder:
            return api.nombre, 504, {"error": "Respuesta HTTP perdida"}, pasos
        return api.nombre, codigo, datos, pasos
