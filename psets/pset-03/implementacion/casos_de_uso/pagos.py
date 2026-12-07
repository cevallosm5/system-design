from dominio.modelo import Conflicto, Dinero, Garantia

from .puertos import Notificador, PasarelaPagos


class Pagos:
    def __init__(self, pasarela: PasarelaPagos):
        self.pasarela = pasarela

    def cobrar(self, estado, reserva_id, importe):
        if importe != Dinero(500):
            raise ValueError("La garantía es de 500 centavos USD")
        garantia = estado.garantias.get(reserva_id)
        if garantia is None:
            cargo = self.pasarela.cobrar(f"cargo:{reserva_id}", importe)
            garantia = Garantia(reserva_id, importe, cargo)
            estado.garantias[reserva_id] = garantia
        return garantia

    def resolver(self, estado, reserva_id, resultado):
        garantia = estado.garantias.get(reserva_id)
        if garantia is None:
            raise Conflicto("Cargo pendiente")
        final = garantia.resolver(resultado)
        if final != garantia and final.estado == "REEMBOLSADA":
            self.pasarela.reembolsar(f"reembolso:{reserva_id}", garantia.cargo)
        estado.garantias[reserva_id] = final
        return final


class Trabajador:
    def __init__(self, pagos: Pagos, canales: dict[str, Notificador]):
        self.pagos = pagos
        self.canales = canales

    def ejecutar(self, estado, pasos, solo=None):
        # Una pasada procesa cada mensaje como máximo una vez.
        for mensaje in tuple(estado.cola):
            if solo and mensaje.tipo != solo:
                continue
            try:
                if mensaje.tipo == "aviso":
                    sede, destinatario, texto = mensaje.datos
                    canal = self.canales[sede]
                    entrega = canal.enviar(destinatario, texto)
                    estado.entregados.append(mensaje.datos)
                    pasos.append(entrega)
                elif mensaje.tipo == "cargo":
                    garantia = self.pagos.cobrar(estado, *mensaje.datos)
                    pasos.append(f"Pagos: garantía {garantia.estado}")
                else:
                    garantia = self.pagos.resolver(estado, *mensaje.datos)
                    pasos.append(f"Pagos: garantía {garantia.estado}")
            except (ConnectionError, Conflicto):
                mensaje.intentos += 1
                pasos.append(f"{mensaje.tipo}: intento {mensaje.intentos} fallido")
                if mensaje.intentos < 3:
                    continue
                estado.muertos.append(mensaje)
                pasos.append(f"{mensaje.tipo}: cola de mensajes muertos")
            estado.cola.remove(mensaje)
