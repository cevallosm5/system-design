from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

from dominio.configuracion import Configuracion
from dominio.estrategia_cancelacion import CancelacionCapitan, CancelacionEstudiante
from dominio.modelo import Calendario, Conflicto, Dinero, Oferta, Reserva
from dominio.plantilla_bloqueo import PlantillaBloqueo

from .puertos import Cache, Reloj


class NoExiste(ValueError):
    pass


class Prohibido(ValueError):
    pass


@dataclass
class Mensaje:
    tipo: str
    datos: tuple
    intentos: int = 0


@dataclass
class Estado:
    calendarios: dict
    indice: dict = field(default_factory=dict)
    filas: dict = field(default_factory=dict)
    ofertas: dict = field(default_factory=dict)
    no_shows: dict = field(default_factory=dict)
    suspensiones: dict = field(default_factory=dict)
    garantias: dict = field(default_factory=dict)
    idempotencia: dict = field(default_factory=dict)
    cola: list = field(default_factory=list)
    muertos: list = field(default_factory=list)
    entregados: list = field(default_factory=list)
    revision: int = 0
    lecturas: int = 0


class Reservas:
    def __init__(self, catalogo, reloj: Reloj, cache: Cache):
        self.espacios = {n.id: n for raiz in catalogo for n in raiz.recorrido()}
        self.reloj = reloj
        self.cache = cache
        self.observadores = {
            "ocupada": (self.invalidar, self.actualizar_filas),
            "liberada": (self.invalidar, self.actualizar_filas),
        }

    def estado_inicial(self):
        return Estado({n.calendario: Calendario() for n in self.espacios.values() if n.calendario})

    def espacio(self, recurso):
        if recurso not in self.espacios:
            raise NoExiste("Espacio inexistente")
        return self.espacios[recurso]

    def buscar(self, estado, identificador):
        if identificador not in estado.indice:
            raise NoExiste("Reserva inexistente")
        return estado.calendarios[estado.indice[identificador]].buscar(identificador)

    def libre(self, estado, espacio, franja):
        return estado.calendarios[espacio.calendario].libre(franja, espacio.unidades)

    def disponibilidad(self, estado, recurso, franja):
        espacio = self.espacio(recurso)
        clave = (estado.revision, recurso, franja)
        ahora = self.reloj.ahora()
        valor = self.cache.leer(clave, ahora)
        if valor is None:
            estado.lecturas += 1
            valor = espacio.disponibles(franja, lambda n, f:
                                       self.horario_valido(n, f) and self.libre(estado, n, f))
            self.cache.guardar(clave, valor, ahora)
        return valor

    @staticmethod
    def horario_valido(espacio, franja):
        apertura, cierre = (6, 22) if espacio.sede == "norte" else (7, 23)
        inicio = franja.inicio.hour * 60 + franja.inicio.minute
        if not apertura * 60 <= inicio or inicio + franja.minutos > cierre * 60:
            return False
        if espacio.tipo == "cancha":
            return inicio % 60 == 0 and franja.minutos == 60
        return inicio % 30 == 0 and franja.minutos in (30, 60, 90)

    def reservar(self, estado, titular, rol, recurso, franja, pasos,
                 semanas=1, equipo=(), observaciones="", oferta=None):
        espacio = self.espacio(recurso)
        if not espacio.calendario or rol not in {"estudiante", "capitan"}:
            raise ValueError("Recurso o rol inválido")
        if rol == "capitan" and espacio.tipo != "cancha":
            raise ValueError("El capitán reserva canchas")
        if type(semanas) is not int or (semanas != 1 and not (rol == "capitan" and 2 <= semanas <= 8)):
            raise ValueError("La recurrencia exige capitán y 2 a 8 semanas")
        if len(set(equipo)) != len(equipo):
            raise ValueError("Equipo repetido")
        accesorios = tuple(self.espacio(x) for x in equipo)
        if any(x.tipo != "equipo" or x.sede != espacio.sede for x in accesorios):
            raise ValueError("El equipo debe pertenecer a la misma sede")
        if equipo and recurso in equipo:
            raise ValueError("El equipo ya es el recurso principal")
        ahora = self.reloj.ahora()
        if titular in estado.suspensiones and ahora < estado.suspensiones[titular]:
            raise Conflicto("Solicitante suspendido")
        calendario = estado.calendarios[espacio.calendario]
        nuevas = []
        grupos = []
        for semana in range(semanas):
            actual = type(franja)(franja.inicio + timedelta(weeks=semana), franja.minutos)
            if semanas > 1:
                pasos.append(f"Validar semana {semana + 1}")
            reserva = Reserva(uuid4().hex, titular, recurso, actual, rol, espacio.unidades,
                              espacio.sede, espacio.tipo, equipo, observaciones)
            vinculadas = tuple(Reserva(f"{reserva.id}:{x.id}", titular, x.id, actual,
                                       rol, x.unidades, x.sede, x.tipo) for x in accesorios)
            try:
                if not all(self.horario_valido(x, actual) for x in (espacio, *accesorios)):
                    raise Conflicto("Horario fuera de política")
                calendario.validar(reserva, ahora)
                for x, vinculada in zip(accesorios, vinculadas):
                    adicional = estado.calendarios[x.calendario]
                    if not adicional.libre(actual, x.unidades):
                        raise Conflicto("Equipo ocupado")
                    adicional.validar(vinculada, ahora)
            except Conflicto as error:
                if semanas > 1:
                    raise Conflicto(f"Semana {semana + 1}: {error}") from error
                raise
            pasos.append("Horario validado")
            nuevas.append(reserva)
            grupos.append(vinculadas)

        eventos = list(calendario.reservar(nuevas, ahora))
        for grupo in grupos:
            for vinculada in grupo:
                x = self.espacio(vinculada.recurso)
                eventos.extend(estado.calendarios[x.calendario].reservar((vinculada,), ahora))
        for reserva in nuevas:
            estado.indice[reserva.id] = espacio.calendario
        pasos.append("Reserva confirmada" if semanas == 1 else "Serie confirmada")
        if oferta:
            estado.ofertas[oferta.id] = oferta.cerrar("ACEPTADA", ahora)
            pasos.append("Oferta ACEPTADA")
        for evento in tuple(eventos):
            if evento.tipo == "liberada":
                eventos.extend(self.liberar_equipo(estado, evento.reserva))
                self.notificar_resultado(estado, evento.reserva)
        for evento in eventos:
            self.publicar(estado, evento, pasos)
        for reserva in nuevas:
            if reserva.requiere_garantia:
                estado.cola.append(Mensaje("cargo", (reserva.id, Dinero(500))))
            self.aviso(estado, reserva.sede, titular, "Reserva confirmada")
        pasos.append("Aviso de confirmación en cola")
        return nuevas

    def liberar_equipo(self, estado, reserva):
        eventos = []
        for identificador in reserva.equipo:
            calendario = estado.calendarios[self.espacio(identificador).calendario]
            vinculo = calendario.buscar(f"{reserva.id}:{identificador}")
            if vinculo.estado == "CONFIRMADA":
                eventos.extend(calendario.cancelar(vinculo.id, reserva.estado))
        return tuple(eventos)

    def cancelar(self, estado, identificador, titular, admin, pasos):
        reserva = self.buscar(estado, identificador)
        if not admin and reserva.titular != titular:
            raise Prohibido("Reserva ajena")
        ahora = self.reloj.ahora()
        estrategia = CancelacionCapitan() if reserva.rol == "capitan" else CancelacionEstudiante()
        resultado = "ANULADA" if admin else estrategia.evaluar(reserva, ahora)
        eventos = estado.calendarios[estado.indice[identificador]].cancelar(identificador, resultado)
        final = eventos[0].reserva
        pasos.append(f"Reserva {resultado}; franja liberada")
        if resultado == "NO_SHOW":
            registro = estado.no_shows.setdefault(titular, [])
            registro.append(ahora)
            config = Configuracion.obtener_objeto()
            if sum((x.year, x.month) == (ahora.year, ahora.month) for x in registro) >= config.limite_no_shows:
                estado.suspensiones[titular] = ahora + timedelta(days=config.dias_suspension)
        for evento in eventos + self.liberar_equipo(estado, final):
            self.publicar(estado, evento, pasos)
        self.notificar_resultado(estado, final)
        pasos.append("Aviso de cancelación en cola")
        if final.requiere_garantia:
            pasos.append("Resultado en cola de Pagos")
        return final

    def bloquear(self, estado, motivo, asignaciones, equipamiento, pasos):
        resultados = []
        cambios = []
        for recurso, franja in asignaciones:
            espacio = self.espacio(recurso)
            if not espacio.calendario:
                raise ValueError("El espacio no es reservable")
            plantilla = PlantillaBloqueo(motivo, franja.inicio.hour, franja.fin.hour, equipamiento)
            bloqueo = plantilla.clonar()
            bloqueo.cancha, bloqueo.fecha = recurso, franja.inicio.date()
            eventos = estado.calendarios[espacio.calendario].bloquear(franja, espacio.unidades)
            estado.revision += 1
            cambios.extend(eventos)
            anuladas = 0
            for evento in eventos:
                reserva = evento.reserva
                principal, separador, _ = reserva.id.partition(":")
                if separador:
                    calendario = estado.calendarios[estado.indice[principal]]
                    if calendario.buscar(principal).estado != "CONFIRMADA":
                        continue
                    (anulacion,) = calendario.cancelar(principal, "ANULADA")
                    cambios.append(anulacion)
                    reserva = anulacion.reserva
                cambios.extend(self.liberar_equipo(estado, reserva))
                self.notificar_resultado(estado, reserva)
                anuladas += 1
            resultados.append({"recurso": bloqueo.cancha, "anuladas": anuladas,
                               "equipamiento": bloqueo.equipamiento, "motivo": bloqueo.motivo})
        for evento in cambios:
            self.publicar(estado, evento, pasos)
        return resultados

    def publicar(self, estado, evento, pasos):
        for observador in self.observadores[evento.tipo]:
            observador(estado, evento, pasos)

    @staticmethod
    def invalidar(estado, evento, pasos):
        estado.revision += 1
        pasos.append(f"Evento {evento.tipo}; caché invalidada")

    @staticmethod
    def aviso(estado, sede, titular, texto):
        estado.cola.append(Mensaje("aviso", (sede, titular, texto)))

    def notificar_resultado(self, estado, reserva):
        self.aviso(estado, reserva.sede, reserva.titular, f"Reserva {reserva.estado}")
        if reserva.requiere_garantia:
            estado.cola.append(Mensaje("resultado", (reserva.id, reserva.estado)))

    def unirse(self, estado, titular, recurso, franja, pasos):
        espacio = self.espacio(recurso)
        if not espacio.calendario or not self.horario_valido(espacio, franja):
            raise ValueError("Franja no reservable")
        if franja.inicio <= self.reloj.ahora() or self.libre(estado, espacio, franja):
            raise Conflicto("La lista requiere una franja futura ocupada")
        clave = recurso, franja
        fila = estado.filas.setdefault(clave, [])
        if titular not in fila and not any(o.estado == "PENDIENTE" and o.titular == titular
                                           and (o.recurso, o.franja) == clave
                                           for o in estado.ofertas.values()):
            fila.append(titular)
        pasos.append("Ingreso en lista de espera")
        return len(fila)

    def actualizar_filas(self, estado, evento, pasos):
        cambio = evento.reserva
        origen = self.espacio(cambio.recurso)
        for recurso, franja in tuple(estado.filas):
            destino = self.espacio(recurso)
            if (origen.calendario == destino.calendario and cambio.unidades & destino.unidades
                    and cambio.franja.solapa(franja)):
                self.revisar_fila(estado, recurso, franja, pasos)

    def revisar_fila(self, estado, recurso, franja, pasos):
        ahora = self.reloj.ahora()
        espacio = self.espacio(recurso)
        libre = self.libre(estado, espacio, franja)
        clave = recurso, franja
        for oferta in tuple(estado.ofertas.values()):
            if oferta.estado != "PENDIENTE" or (oferta.recurso, oferta.franja) != clave:
                continue
            if ahora >= oferta.vence:
                final = "VENCIDA"
            elif not libre:
                final = "NO_DISPONIBLE"
            else:
                return
            estado.ofertas[oferta.id] = oferta.cerrar(final, ahora)
            pasos.append(f"Oferta {final}")
            texto = "ya no está disponible" if final == "NO_DISPONIBLE" else "Oferta vencida"
            self.aviso(estado, espacio.sede, oferta.titular, texto)
        fila = estado.filas[clave]
        if libre and fila and ahora < franja.inicio:
            oferta = Oferta(uuid4().hex, fila.pop(0), recurso, franja, ahora + timedelta(minutes=15))
            estado.ofertas[oferta.id] = oferta
            self.aviso(estado, espacio.sede, oferta.titular, "Oferta disponible durante 15 minutos")
            pasos.append("Oferta PENDIENTE; aviso en cola")

    def vencer(self, estado, pasos):
        for recurso, franja in tuple(estado.filas):
            self.revisar_fila(estado, recurso, franja, pasos)

    def aceptar(self, estado, identificador, titular, pasos):
        oferta = estado.ofertas.get(identificador)
        if oferta is None:
            raise NoExiste("Oferta inexistente")
        if oferta.titular != titular:
            raise Prohibido("Oferta ajena")
        oferta.cerrar("ACEPTADA", self.reloj.ahora())
        espacio = self.espacio(oferta.recurso)
        if not self.libre(estado, espacio, oferta.franja):
            raise Conflicto("Franja ocupada")
        return self.reservar(estado, titular, "estudiante", oferta.recurso, oferta.franja,
                             pasos, oferta=oferta)[0]
