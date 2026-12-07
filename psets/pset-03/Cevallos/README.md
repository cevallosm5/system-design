# PSet #3 · ReservaU a escala

**Martín Cevallos · Diseño de Sistemas · NRC 1642**

ReservaU incorpora salas, inventario reservable, lista de espera y garantías. Se conservan las políticas de Campus Norte y Sur, la prioridad oficial antes de las 18:00, las recurrencias atómicas de 2 a 8 semanas, la anulación administrativa, la suspensión tras 3 no-shows mensuales por 7 días y los bloqueos clonables.

## Ejecución

Desde `psets/pset-03/Cevallos/implementacion/`:

```bash
python3 simulacion.py
docker build -t reservau-v3 .
docker run --rm reservau-v3
```

El programa usa la biblioteca estándar y termina con `LOS 11 ESCENARIOS PASARON`. Todas las operaciones de la simulación pasan por HTTP simulado y round robin. Los UUID y el reparto exacto de los tres hilos pueden variar. El escenario 11 compara el resultado lógico normalizado de memoria y SQLite.

Los siete PDF numerados contienen requerimientos, dominio y contextos, casos y flujos, arquitectura de producción, arquitectura hexagonal, secuencia y estados, respectivamente.

## Evolución de ReservaUFacade

La fachada del PSet #2 coordinaba sede, calendarios, recurrentes y bloqueos desde un objeto ligado al campus. La coordinación pasa a `Reservas`, `Pagos` y `Trabajador`. `API` interpreta la solicitud, selecciona el caso de uso y delimita la transacción. `construir()` conecta repositorio, reloj, caché, canales, pasarela y tres adaptadores HTTP. Se reutilizan el Singleton de configuración, las estrategias de prioridad y cancelación y la plantilla Prototype. Los casos de uso reciben sus dependencias mediante puertos. En los casos concurrentes, la transacción compartida sustituye el candado por instancia de cancha.

El calendario físico de la principal tiene dos unidades. Una reserva completa incluye ambas en una escritura. El cupo cuenta reservas activas por identificador solicitado, titular y fecha local. La cancha completa y cada mitad son identificadores distintos dentro del mismo calendario. El espacio compartido exige exclusión entre una mitad y la cancha completa. La prioridad oficial permite desplazar una reserva ordinaria futura del mismo identificador. Cualquier ocupación de una mitad por separado impide reservar la cancha completa. Las salas y equipos usan bloques de media hora dentro del horario de su sede. Un bloqueo administrativo sobre equipo prestado anula la reserva vinculada y libera sus demás recursos dentro de la misma transacción.

La lista es FIFO por recurso y franja exacta. Una oferta dura 15 minutos desde su creación y puede cerrarse por ocupación directa. Si el espacio queda ocupado, el siguiente permanece en espera hasta una liberación. En la aceptación se registra `ACEPTADA` antes de publicar `ocupada` y el observador omite ofertas terminales. La simulación hace avanzar el reloj por HTTP. Producción necesita un planificador periódico que procese vencimientos y la aceptación siempre verifica el plazo.

Confirmar una cancha estudiantil registra una orden durable de USD 5 dentro de la transacción. El cobro se liquida en la cola o con `POST /v2/pagos`, ambos con la misma identidad de operación de pasarela. La confirmación representa la asignación del horario y una obligación de cobro, cuyo resultado se registra por separado en Pagos. Cancelar transmite solamente el ID de reserva y el resultado a ese contexto. Una pasarela externa de producción debe conservar la clave de operación y devolver el mismo cargo o reembolso al reintentar. Se usaría una transacción propia para la contabilidad de Pagos.

Memoria protege el snapshot con un candado compartido. SQLite guarda un snapshot privado en un archivo y serializa transacciones con `BEGIN IMMEDIATE`, incluso si dos conexiones acceden al archivo. El snapshot facilita intercambiar adaptadores en la simulación. Producción usa tablas normalizadas y bloqueos por calendario, con el outbox y el registro de idempotencia en la misma transacción. Las instancias HTTP conservan dependencias y salud. El estado de usuario, la cola, la revisión de catálogo y la idempotencia viven en el repositorio compartido. La pasarela simulada usa un libro compartido dentro del proceso.

## Capacidad y balanceo

En la hora llegan `12 000 × 20 = 240 000` consultas y `12 000 × 1,5 = 18 000` reservas, para **258 000 solicitudes**. En el minuto pico llegan `0,10 × 258 000 = 25 800`; al dividir por 60 se obtienen **430 solicitudes/s**. Cada servidor atiende 500 solicitudes/s. El **mínimo teórico es 2 servidores** porque `ceil(430/500) + 1 = 2`. Con una caída queda una capacidad de 500 solicitudes/s. La **simulación exige al menos 3 instancias** y usa tres, con 1 000 solicitudes/s nominales si cae una. La simulación verifica el failover funcional. Los 430 rps son una estimación y deben medirse en producción, incluyendo base de datos, colas y latencia.

Round robin con health checks reparte turnos entre instancias sanas de capacidad semejante. Frente a afinidad por usuario simplifica el failover, y frente a menos conexiones evita compartir contadores de carga. Si cae el único balanceador, la API se vuelve inaccesible. Producción usa balanceo administrado redundante en varias zonas con endpoint estable y health checks. El cliente reintenta mutaciones protegidas con la misma clave.

## Particiones, réplicas y lecturas

La clave de distribución propuesta es `hash(calendario_id)` sobre particiones virtuales, donde `calendario_id` es el recurso físico y agrupa mitades, registros activos y bloques. Cada historial se indexa por recurso/fecha y se puede subdividir por año dentro de su shard. El hash distribuye calendarios de las cuatro sedes sin concentrar un campus entero. Un calendario de alta demanda sigue siendo una clave caliente. Se monitorean solicitudes por shard y se reasignan particiones virtuales al agregar capacidad. Las sedes nuevas crean calendarios que entran al anillo. Las claves existentes conservan su destino salvo el rebalanceo explícito. Reservas con equipos asociados en otro shard requieren coordinación transaccional y orden fijo de bloqueo antes de confirmar. Los calendarios independientes conservan su propio límite y exclusión.

| Consulta | Enrutamiento | Fuente y garantía |
|---|---|---|
| Disponibilidad de recurso en fecha | Un shard por calendario. Búsqueda por campus agrega sus calendarios | Cache-aside y primaria en fallo. Evita rellenar la caché desde réplicas atrasadas. |
| Mis reservas | Scatter-gather por titular con índice local y paginación | Primaria de cada shard consultado para lectura inmediata de las propias escrituras. |
| Ocupación semanal por sede | Scatter-gather sobre shards, con filtro sede/semana | Réplicas. El reporte incluye el punto de corte y el retraso de replicación. |
| Verificación previa a reservar | Primaria de cada calendario involucrado | Transacción con bloqueos ordenados; el agregado valida contra datos vigentes. |

Cada shard tiene primaria y réplicas en zonas distintas. Una réplica síncrona elegible preserva escrituras confirmadas al promoverse; otras réplicas pueden servir reportes. Elección con quórum y fencing impide dos primarias. Si no hay quórum se suspenden escrituras. La clave por campus simplificaría el reporte de sede, pero dejaría una sede grande limitada a un shard. El hash por estudiante repartiría mejor esos usuarios, pero dispersaría los conflictos del mismo calendario entre shards.

## Caché, CDN y eventos

La disponibilidad usa cache-aside con **TTL de 30 s**. La clave incluye nodo, franja y revisión compartida. Los eventos incrementan la revisión dentro de la transacción, así que la próxima lectura usa otra clave, incluso desde otra API, y el TTL acota la vida de cada entrada. En la simulación toda la disponibilidad comparte una revisión; en producción se usarían revisiones por calendario o subárbol para reducir la amplitud de las invalidaciones. El CDN sirve fotos y mapas con URLs versionadas desde almacenamiento de objetos, cerca del usuario y con una vida larga. Redis guarda datos de horario breves e invalidados. Los activos compartidos ahorran ancho de banda y solicitudes al origen.

| Evento | Entrega | Fallo o cambio de servidor |
|---|---|---|
| `ocupada`, `liberada` | Observer local; se suscriben revisión de caché y lista de espera | Los dos actúan tras cambiar el calendario dentro de la transacción. Si fallan, la transacción revierte. La revisión, ofertas y avisos sí son compartidos. |
| Confirmación, cancelación, oferta creada, vencida o cerrada | Cola durable de notificaciones | El proveedor puede fallar. El trabajador reintenta hasta 3 veces y registra el mensaje en DLQ antes de retirarlo. |
| Orden de cobro, resultado `CANCELADA`, `ANULADA` o `NO_SHOW` | Cola de Pagos | El consumidor puede cambiar de servidor. Operaciones por ID de reserva y transiciones terminales hacen seguro el reintento financiero. |

En producción se usa un relay de outbox, un broker durable con confirmaciones y DLQ, consumidores idempotentes y reproceso operativo. La simulación combina outbox y cola en el repositorio. El trabajador los lee en una pasada controlada por reloj/HTTP y retira cada mensaje tras entrega exitosa o traslado a DLQ.

## Contrato REST simulado

Las lecturas reciben parámetros de consulta, representados como diccionario por el transporte local. `F1={fecha,hora}` usa hora entera y duración 60. `F2={fecha,inicio,duracion_min}` usa `HH:MM` y minutos. Las lecturas v1 de datos v2 proyectan la hora entera de inicio; la duración y los minutos originales se conservan en el registro y se ven en v2. La granularidad de media hora y los bloques de 30/90 minutos motivan v2. `titular` y `rol` simulan una identidad autenticada. En producción se obtienen de credenciales verificadas, con autorización por recurso y alcance de clave por principal.

| Método | Ruta | Cuerpo o consulta | Respuestas | Idempotente |
|---|---|---|---|---|
| GET | /v1/disponibilidad, /v2/disponibilidad | recurso + F1/F2 | 200, 400, 404 | Sí |
| GET | /v1/reservas, /v2/reservas | titular | 200, 400 | Sí |
| GET | /v1/reservas/{id}, /v2/reservas/{id} | — | 200, 404 | Sí |
| POST | /v1/reservas | titular, recurso, F1; rol, equipo y observaciones opcionales | 201, 400, 404, 409 | No |
| POST | /v2/reservas | titular, recurso, F2; rol, equipo y observaciones opcionales; Idempotency-Key | 201, 400, 404, 409, 422 | Sí, con clave |
| POST | /v1/recurrentes, /v2/recurrentes | titular, recurso, F1/F2, rol=capitan, semanas; equipo y observaciones opcionales | 201, 400, 404, 409 | No |
| DELETE | /v1/reservas/{id}, /v2/reservas/{id} | titular; rol=administrador para anular | 200, 400, 403, 404 | Sí |
| POST | /v2/bloqueos | rol=administrador, motivo, asignaciones=[recurso+F2]; equipo opcional como metadato | 201, 400, 403, 404 | No |
| POST | /v2/lista-espera | titular, recurso, F2 | 201, 400, 404, 409 | Sí, por titular/franja pendiente |
| GET | /v2/ofertas | titular | 200, 400 | Sí |
| POST | /v2/ofertas/{id}/aceptar | titular | 201, 400, 403, 404, 409 | Sí; solo una aceptación cambia estado |
| POST | /v2/pagos | reserva_id, centavos; Idempotency-Key | 200, 400, 404, 409, 422, 503 de pasarela | Sí, con clave |

Sin API sana el balanceador devuelve 503; pérdida simulada de respuesta devuelve 504. La clave se combina con método y ruta, y el cuerpo se serializa en JSON canónico. La misma huella recupera código y cuerpo guardados. Un cuerpo distinto devuelve 422. Los errores terminales se guardan. Un 503 de pasarela conserva la huella de la solicitud y permite reintentar el mismo cuerpo. Un cuerpo distinto recibe 422 incluso si el cobro sigue pendiente. La clave financiera protege el cargo que haya alcanzado al proveedor. Las rutas internas `/_sim/reloj`, `/_sim/trabajador`, `/_sim/proveedor`, `/_sim/pasarela` y `/_sim/metricas` controlan o inspeccionan el entorno de prueba.

## Decisiones y trazabilidad

| Decisión | Requisito / caso | Alternativa descartada | Qué se rompe al omitirla | Clases y métodos | Verificación |
|---|---|---|---|---|---|
| Hexagonal | RNF-14, reservar y avisar | SQL y SMS en el caso de uso | Migrar persistencia o canal obliga a tocar políticas | puertos, `construir`, `RepositorioMemoria/SQLite.transaccion` | 6, 11 |
| Calendario | RF-26/27, RNF-02/08, reservar | Verificar cupo en la API | Solicitudes concurrentes pueden sumar tres o solaparse | `Calendario.validar/reservar` | 2, 3, 11 |
| Lista y oferta | RF-28, aceptar | Fila sin estado de oferta | Doble aceptación o aviso de cierre al ganador | `Oferta.cerrar`, `Reservas.revisar_fila/aceptar` | 4 |
| Garantía | RF-29/30, RNF-09, cobrar y cancelar | Almacenar la reserva completa en Pagos | Cambios en Reservas afectan contabilidad | `Garantia.resolver`, `Pagos.cobrar/resolver` | 7, 8, 10 |
| Composite | RF-24/25, buscar | Casos por nivel | Las alas exigirían reescribir búsqueda | `Espacio.disponibles` | 1 |
| Observer | RF-28/31, RNF-12, reservar y cancelar | Referencias directas al proveedor desde el calendario | Fallos externos afectan la confirmación y la lista queda desactualizada | `Reservas.publicar/invalidar/actualizar_filas` | 4, 5 |
| Caché | RNF-12/13, buscar | Consultar el calendario 50 veces o usar caché para confirmar | Carga repetida o decisión a partir de dato vencido | `Reservas.disponibilidad`, `CacheDisponibilidad` | 5 |
| Cola y DLQ | RF-20/30/31, RNF-10, confirmar y cancelar | Enviar SMS o reembolsar durante el HTTP | Dependencia externa interrumpe la confirmación o se pierde el trabajo | `Mensaje`, `Trabajador.ejecutar` | 6, 8 |
| Idempotencia | RF-32, RNF-09, pagar | Hash local por API | El failover vuelve a cobrar | `API.atender`, `PasarelaSimulada.cobrar` | 7, 10 |
| Versionado | RF-32, RNF-15, reservar | Cambiar el contrato de v1 | La app vieja deja de reservar | `franja`, `representar` | 9 |
| Balanceo | RNF-11, todo HTTP | Una API o afinidad obligatoria | Pérdida del servicio al caer una instancia | `Balanceador.solicitar`, `API.health` | 10 |
| Partición | RNF-16, buscar y reportar | Un shard por campus o hash por estudiante | Distribución desigual o exclusión dispersa | Router por calendario, decisión de producción | Arquitectura + análisis |
| Réplicas | RNF-11/16, lecturas | Réplica para validar escrituras | Se valida un horario anterior o desaparece una reserva recién creada | Primaria por shard y reportes en réplicas | Arquitectura + matriz |
| CDN | RF-33, detalles del recurso | Archivos desde las API | Fotos y mapas compiten por capacidad del pico | CDN y origen de objetos, decisión de producción | Arquitectura |
| Reglas heredadas | RF-04/13/16/17, reservar, cancelar y bloquear | Confirmar semanas de forma independiente | Serie parcial y pérdida de reglas de sede | `PrioridadAntes18`, estrategias, `PlantillaBloqueo`, `Reservas.reservar` | Regresión PSet #2 |

Referencias del [repositorio base del curso](https://github.com/ErickNaunay/system-design/tree/master/laboratorios). Semanas 7–10 para serialización, balanceo, particiones, caché, colas y REST. Semanas 11–12 para puertos, agregados, Observer y Composite. Semana 14 para recorrer recurrencias. ReservaU conserva el rechazo de toda la serie cuando una semana falla y cuenta reservas en lugar de horas.
