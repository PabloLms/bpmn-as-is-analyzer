# Esquemas JSON

`process-model.schema.json` se genera desde el contrato Pydantic para evitar diferencias entre el modelo y su esquema:

```powershell
python -m as_is_analyzer.cli export-schema
```

## Grafo v2

El campo entero `schema_version: 2` selecciona el contrato del grafo. El campo
`version` indica la revisión del flujo. La CLI detecta el formato JSON o TOON
por la extensión. Desde la raíz y con el entorno activo se puede ejecutar

```bash
as-is-analyzer export-schema --schema-version 2
as-is-analyzer validate-model --model examples/process-v2.json
```

El esquema generado es `process-model-v2.schema.json`. Las referencias entre
objetos, las direcciones y los identificadores únicos se comprueban en Python.
Cada participante representa un pool. Las secuencias conectan nodos del mismo
pool y los mensajes cruzan pools. En esta primera versión solo las salidas de
un gateway exclusivo admiten condición o una salida por defecto sin condición.
Cada nodo y conexión exige al menos una referencia de evidencia.

### Migración manual desde v1

1. Conserva el original y crea otro candidato en DRAFT con cobertura PARTIAL.
   Identifica los participantes y revisa si representan pools independientes.
2. Convierte actividades en nodos con tipo, propietario y evidencia explícitos.
   Registra los artefactos en `artifacts` con identificador, tipo, nombre y
   evidencias. Usa `artifact_ids` en nodos y conexiones para reutilizarlos.
   Los tipos admitidos son `api`, `java`, `data`, `message`, `integration` y
   `configuration`. Usa referencias a recursos y esquemas sin credenciales
   ni datos transaccionales. Conserva el original para detalles sin equivalente.
3. Declara `sequence_flows` y `message_flows`. Justifica las conexiones con
   evidencia. El orden de los nodos no determina los caminos.
4. Revisa el [ejemplo](../examples/process-v2.json) y valida el nuevo archivo.
   El lector v1 rechaza los campos del grafo para evitar pérdidas silenciosas.
   Las aprobaciones de v1 no se transfieren.

### Alcance de las comprobaciones

Cada pool necesita inicio y fin. Todo nodo debe ser alcanzable desde un inicio
y tener algún camino hasta un fin por secuencias de su pool. Se admiten ciclos
con salida. Los inicios por mensaje requieren un mensaje entrante y un camino
de activación desde un inicio ordinario. Los gateways dividen o unen caminos.
Las ramas exclusivas requieren condiciones o una única salida por defecto.

Estas comprobaciones estructurales no demuestran terminación para todos los
datos ni ausencia de bloqueos entre ramas paralelas. No se evalúan condiciones.
La cobertura es declarativa. El candidato permanece en DRAFT y el estado de
revisión se obtiene de los [registros externos](../docs/05-aprobacion-y-bpmn.md).

### Datos, subprocesos y comentarios

Los [cinco ejemplos sintéticos](../examples/bpmn-data/) muestran las extensiones
opcionales del contrato. Cada referencia, enlace y comentario exige evidencia.

- Un nodo `subProcess` contiene los nodos cuyo `parent_id` lo identifica.
  El generador lo muestra expandido. Se admite un nivel de anidación con
  inicio y fin propios. Las secuencias externas se conectan al subproceso.
  No se permiten mensajes directamente a nodos internos en esta versión.
- `data_references` identifica almacenes persistentes (`dataStore`) y objetos
  de trabajo (`dataObject`). `data_links` conecta `data_id` con `activity_id`.
  La dirección `input` consume o consulta y `output` produce o escribe.
  Un objeto puede ser salida de una tarea y entrada de otra en el mismo
  ámbito. Cada ámbito necesita sus propias referencias.
- `annotations` contiene comentarios con `node_id` y `text`. Se representan
  mediante `textAnnotation` y una asociación sin dirección. No añaden pasos
  de proceso ni determinan el orden de las tareas.

Los ejemplos son ficticios. Las aprobaciones simuladas de las pruebas se crean
en carpetas temporales y no se transfieren a los candidatos JSON.
