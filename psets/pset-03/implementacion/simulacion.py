from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock

from adaptadores.composicion import construir


class Cliente:
    def __init__(self, balanceador):
        self.balanceador = balanceador
        self.salida = Lock()

    def http(self, metodo, ruta, cuerpo=None, esperado=200, clave=None, silencioso=False, **transporte):
        cabeceras = {"Idempotency-Key": clave} if clave else {}
        instancia, codigo, datos, pasos = self.balanceador.solicitar(
            metodo, ruta, cuerpo, cabeceras, **transporte)
        with self.salida:
            if not silencioso:
                print(f"  {metodo} {ruta} → {instancia}")
                for paso in pasos:
                    print(f"    {paso}")
                print(f"    HTTP {codigo}" + (f" · {datos['error']}" if codigo >= 400 else ""))
        assert codigo in (esperado if isinstance(esperado, tuple) else (esperado,)), (ruta, codigo, datos)
        return datos, instancia

    def reservar(self, clave, recurso, titular, inicio, duracion=60, **opciones):
        cuerpo = franja(recurso, inicio, duracion) | {"titular": titular}
        return self.http("POST", "/v2/reservas", cuerpo, clave=clave,
                         esperado=opciones.pop("esperado", 201), **opciones)[0]

    def libres(self, recurso, inicio="18:00", silencioso=False):
        return self.http("GET", "/v2/disponibilidad", franja(recurso, inicio),
                         silencioso=silencioso)[0]["libres"]

    def control(self, ruta, cuerpo=None, silencioso=False):
        return self.http("GET" if cuerpo is None else "POST", f"/_sim/{ruta}", cuerpo,
                         silencioso=silencioso)[0]

    def cancelar(self, reserva, rol=None):
        return self.http("DELETE", f"/v2/reservas/{reserva['id']}",
                         {"titular": reserva["titular"], "rol": rol})[0]


def franja(recurso, inicio, duracion=60, fecha="2026-12-07"):
    return {"recurso": recurso, "fecha": fecha, "inicio": inicio, "duracion_min": duracion}


def titulo(numero, texto):
    print(f"\n{numero}. {texto}", flush=True)


def carrera_cupo(cliente):
    salida = Barrier(3)

    def intentar(hora):
        salida.wait()
        dato = cliente.reservar(f"cupo-{hora}", "sala-102", "Julia", hora, 30,
                                esperado=(201, 409), silencioso=True)
        return dato.get("estado", dato.get("error"))

    with ThreadPoolExecutor(max_workers=3) as grupo:
        resultado = sorted(grupo.map(intentar, ("10:00", "11:00", "12:00")))
    assert resultado == ["CONFIRMADA", "CONFIRMADA", "Límite de 2 reservas por recurso y día"]
    propias, _ = cliente.http("GET", "/v2/reservas", {"titular": "Julia"}, silencioso=True)
    assert len(propias) == 2
    print("  3 POST simultáneos → " + " | ".join(resultado))
    return resultado


def principal():
    c = Cliente(construir())
    titulo(1, "Búsqueda Composite entre 18:00 y 19:00")
    resultados = []
    for nodo in ("campus-norte", "biblioteca", "piso-1", "sala-101"):
        libres = c.libres(nodo)
        resultados.append(libres)
        print(f"    {nodo}: {', '.join(libres)}")
    assert len(set(resultados)) == 4

    titulo(2, "Media cancha y rechazo atómico de cancha completa")
    c.reservar("mitad", "cancha-principal-a", "Ana", "18:00")
    anterior = c.control("metricas", silencioso=True)
    c.reservar("entera", "cancha-principal", "Luis", "18:00", esperado=409)
    assert anterior == c.control("metricas", silencioso=True)
    assert c.libres("cancha-principal") == ("cancha-principal-b",)
    c.reservar("entera-libre", "cancha-principal", "Luis", "19:00")
    assert c.libres("cancha-principal", "19:00") == ()

    titulo(3, "Límite de dos bajo concurrencia")
    memoria = carrera_cupo(c)

    titulo(4, "Cancelación, vencimiento y aceptación FIFO")
    original = c.reservar("orig", "sala-101", "Eva", "18:00")
    espera = franja("sala-101", "18:00")
    for titular in ("Paz", "Sara"):
        c.http("POST", "/v2/lista-espera", espera | {"titular": titular}, 201)
    assert c.cancelar(original)["estado"] == "CANCELADA"
    c.control("trabajador", {})
    c.control("reloj", {"minutos": 15})
    primera, _ = c.http("GET", "/v2/ofertas", {"titular": "Paz"})
    segunda, _ = c.http("GET", "/v2/ofertas", {"titular": "Sara"})
    assert primera[0]["estado"] == "VENCIDA" and segunda[0]["estado"] == "PENDIENTE"
    c.http("POST", f"/v2/ofertas/{segunda[0]['id']}/aceptar", {"titular": "Sara"}, 201)
    segunda, _ = c.http("GET", "/v2/ofertas", {"titular": "Sara"})
    assert segunda[0]["estado"] == "ACEPTADA"
    c.control("trabajador", {})
    assert not any(t == "Sara" and "ya no está disponible" in m
                   for _, t, m in c.control("metricas", silencioso=True)["entregas"])

    titulo(5, "Cache-aside, invalidación y lectura actualizada")
    antes = c.control("metricas", silencioso=True)["lecturas"]
    for i in range(50):
        assert c.libres("sala-201", silencioso=i not in (0, 49)) == ("sala-201",)
    assert c.control("metricas", silencioso=True)["lecturas"] - antes == 1
    print("  50 GET → 1 lectura de disponibilidad y 49 aciertos")
    c.reservar("cache", "sala-201", "Lia", "18:00")
    assert c.libres("sala-201") == ()
    assert c.control("metricas", silencioso=True)["lecturas"] - antes == 2

    titulo(6, "Proveedor Sur caído, recuperación y mensajes muertos")
    c.control("trabajador", {})
    c.control("proveedor", {"sede": "sur", "caido": True})
    assert c.reservar("sur-1", "cancha-sur", "Sol", "18:00")["estado"] == "CONFIRMADA"
    c.control("trabajador", {})
    assert c.control("metricas", silencioso=True)["pendientes"] == 1
    c.control("proveedor", {"sede": "sur", "caido": False})
    c.control("trabajador", {})
    assert ("sur", "Sol", "Reserva confirmada") in c.control("metricas", silencioso=True)["entregas"]
    c.control("proveedor", {"sede": "sur", "caido": True})
    c.reservar("sur-2", "cancha-sur", "Mar", "19:00")
    for _ in range(3):
        c.control("trabajador", {})
    metricas = c.control("metricas", silencioso=True)
    assert metricas["muertos"] == 1 and metricas["pendientes"] == 0
    c.control("proveedor", {"sede": "sur", "caido": False})

    titulo(7, "Dos pérdidas de respuesta, un cargo y 422")
    reserva = c.reservar("pago-1", "cancha-norte", "Teo", "20:00")
    pago = {"reserva_id": reserva["id"], "centavos": 500}
    antes = c.control("metricas", silencioso=True)["cargos"]
    c.control("pasarela", {"perder": 1})
    c.http("POST", "/v2/pagos", pago, esperado=503, clave="garantia-1")
    c.http("POST", "/v2/pagos", pago, esperado=504, clave="garantia-1", perder=True)
    cobro, _ = c.http("POST", "/v2/pagos", pago, clave="garantia-1")
    assert cobro["estado"] == "COBRADA"
    c.http("POST", "/v2/pagos", pago | {"centavos": 800}, esperado=422, clave="garantia-1")
    assert c.control("metricas", silencioso=True)["cargos"] - antes == 1

    titulo(8, "Reembolso y retención por cola")
    tardia = c.reservar("tardia", "cancha-norte", "Cris", "10:00")
    admin = c.reservar("admin", "cancha-norte", "Pau", "21:00")
    assert c.cancelar(reserva)["estado"] == "CANCELADA"
    assert c.cancelar(tardia)["estado"] == "NO_SHOW"
    assert c.cancelar(admin, "administrador")["estado"] == "ANULADA"
    c.control("trabajador", {})
    garantias = c.control("metricas", silencioso=True)["garantias"]
    assert [garantias[r["id"]] for r in (reserva, tardia, admin)] == [
        "REEMBOLSADA", "RETENIDA", "REEMBOLSADA"]

    titulo(9, "Lectura cruzada v1 y v2")
    vieja, _ = c.http("POST", "/v1/reservas",
                      {"recurso": "cancha-norte", "fecha": "2026-12-07", "hora": 16,
                       "titular": "Elena"}, 201)
    nueva = c.reservar("nueva", "sala-101", "Leo", "15:30", 90)
    v2, _ = c.http("GET", f"/v2/reservas/{vieja['id']}")
    v1, _ = c.http("GET", f"/v1/reservas/{nueva['id']}")
    assert (v2["inicio"], v2["duracion_min"], v1["hora"]) == ("16:00", 60, 15)
    print("  v1 → v2: 16:00 / 60 min. v2 → v1: hora 15 para una reserva de 15:30 / 90 min.")

    titulo(10, "Failover durante reintento de cobro")
    reserva = c.reservar("failover", "cancha-norte", "Ian", "19:00")
    pago = {"reserva_id": reserva["id"], "centavos": 500}
    antes = c.control("metricas", silencioso=True)["cargos"]
    _, caida = c.http("POST", "/v2/pagos", pago, esperado=504, clave="garantia-2", perder=True, caer=True)
    cobro, sana = c.http("POST", "/v2/pagos", pago, clave="garantia-2")
    assert sana != caida and cobro["estado"] == "COBRADA"
    assert c.control("metricas", silencioso=True)["cargos"] - antes == 1
    print(f"  {caida} → {sana}: un único cargo")

    titulo(11, "Misma carrera con memoria y SQLite")
    assert carrera_cupo(Cliente(construir())) == memoria
    with TemporaryDirectory() as tmp:
        assert carrera_cupo(Cliente(construir(Path(tmp) / "reservau.sqlite"))) == memoria

    titulo("PSet #2", "Validación semanal, prioridad, suspensión y bloqueos")
    legado()
    print("\nLOS 11 ESCENARIOS PASARON")


def legado():
    c = Cliente(construir())
    base = franja("cancha-norte", "17:00") | {"rol": "capitan", "titular": "Capitán",
                                              "semanas": 3, "equipo": ["red"],
                                              "observaciones": "Abrir diez minutos antes"}
    c.reservar("desplazar", "cancha-norte", "Ana", "17:00")
    serie, _ = c.http("POST", "/v2/recurrentes", base, 201)
    assert len(serie) == 3
    fallida = base | {"fecha": "2026-11-30", "titular": "Otro capitán"}
    c.http("POST", "/v2/recurrentes", fallida, 409)
    c.http("POST", "/v2/recurrentes", base | {"fecha": "2026-11-30"}, 409)
    # Las semanas 1 y 2 están libres, la 3 choca con la serie anterior.
    fallida = base | {"fecha": "2026-12-21", "inicio": "18:00", "equipo": [],
                     "titular": "Otro capitán"}
    c.http("POST", "/v2/reservas", franja("cancha-norte", "18:00", fecha="2027-01-04")
           | {"titular": "Otra"}, 201, "conflicto")
    datos, _ = c.http("POST", "/v2/recurrentes", fallida, 409)
    assert datos["error"].startswith("Semana 3")
    assert not c.http("GET", "/v2/reservas", {"titular": "Otro capitán"})[0]
    bloquear = {"rol": "administrador", "motivo": "Evento", "equipo": ["red"],
                "asignaciones": [franja("cancha-norte", "17:00"), franja("cancha-sur", "17:00")]}
    aplicados, _ = c.http("POST", "/v2/bloqueos", bloquear, 201)
    assert [r["anuladas"] for r in aplicados] == [1, 0]
    c.reservar("bloqueada", "cancha-norte", "Ana", "17:00", esperado=409)
    for i in range(3):
        r = c.reservar(f"no-show-{i}", "sala-101", "Ana", "09:00", 30)
        assert c.cancelar(r)["estado"] == "NO_SHOW"
    c.reservar("suspension", "sala-101", "Ana", "19:00", esperado=409)
    c.control("trabajador", {})


if __name__ == "__main__":
    principal()
