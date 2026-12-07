from datetime import datetime, timedelta


class RelojSimulado:
    def __init__(self):
        self._ahora = datetime(2026, 12, 7, 8)

    def ahora(self):
        return self._ahora

    def avanzar(self, minutos):
        if type(minutos) is not int or minutos < 0:
            raise ValueError("Minutos inválidos")
        self._ahora += timedelta(minutes=minutos)


class CacheDisponibilidad:
    ttl = timedelta(seconds=30)

    def __init__(self):
        self._datos = {}

    def leer(self, clave, ahora):
        registro = self._datos.get(clave)
        if registro and ahora < registro[0]:
            return registro[1]
        return None

    def guardar(self, clave, datos, ahora):
        self._datos = {k: v for k, v in self._datos.items()
                       if k[0] == clave[0] and ahora < v[0]}
        self._datos[clave] = ahora + self.ttl, datos


class NotificadorEmail:
    def __init__(self):
        self.caido = False

    def enviar(self, destinatario, texto):
        if self.caido:
            raise ConnectionError("Proveedor caído")
        return f"EMAIL para {destinatario}: {texto}"


class NotificadorSMS(NotificadorEmail):
    def enviar(self, destinatario, texto):
        if self.caido:
            raise ConnectionError("Proveedor caído")
        return f"SMS para {destinatario}: {texto}"


class PasarelaSimulada:
    def __init__(self):
        self.cargos = {}
        self.reembolsos = {}
        self.perder = 0

    def cobrar(self, operacion, importe):
        cargo = self.cargos.setdefault(operacion, f"cargo-{len(self.cargos) + 1}")
        if self.perder:
            self.perder -= 1
            raise ConnectionError("Respuesta de la pasarela perdida después del cargo")
        return cargo

    def reembolsar(self, operacion, cargo):
        self.reembolsos.setdefault(operacion, cargo)
