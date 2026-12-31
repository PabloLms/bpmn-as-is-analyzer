# Aprobación y generación BPMN

## Desde la GUI

Al terminar el análisis, contrasta el informe con las evidencias en **Revisar hallazgos**. **Abrir borrador en VS Code** genera un archivo provisional en `preview/`. Puedes inspeccionarlo y volver a ajustar el caso. Los cambios hechos con la extensión de VS Code afectan solo a la copia provisional.

**Ir a aprobación** permite leer la versión y volver al borrador. Al confirmar **Aprobar versión**, la GUI comprueba la huella del candidato y sus fuentes, registra la revisión y tu decisión con el usuario local. Para cobertura parcial se exige una aceptación explícita. Todo ocurre en el equipo del analista.

Una vez aprobada, **Generar BPMN** verifica la decisión y guarda el archivo definitivo en `bpmn/v<versión>.bpmn`. La opción **Nueva versión…** requiere un motivo y reconstruye un borrador desde las fuentes originales en una carpeta de revisión independiente. Consulta los resultados anteriores en **Mis análisis**.

## Grafos v2 desde la CLI

Usa una carpeta por revisión. Los comandos siguientes suponen Bash, el entorno
activo y archivos del caso en la carpeta indicada. El paquete de evidencias
debe contener las fuentes pertinentes. La revisión humana debe comprobar la
correspondencia de esas fuentes con las referencias del candidato.

```bash
caso="$HOME/Analisis/cases/case-ejemplo"
entradas=(--model "$caso/candidate.toon" --context "$caso/context.md"
          --evidence "$caso/evidence.toon" --template-dir templates/camunda7)
as-is-analyzer submit-model "${entradas[@]}"
as-is-analyzer validate-model "${entradas[@]}"
```

Tras la revisión, la persona que decide aprobar ejecuta explícitamente

```bash
as-is-analyzer approve-model "${entradas[@]}" --approver "Nombre de la persona"
as-is-analyzer validate-model "${entradas[@]}" --require-approved
```

También funciona con JSON. El envío crea `candidate.toon.review.json` con
fecha, versión y huellas SHA-256 del candidato, contexto, evidencia y árbol
de plantilla. La aprobación crea `candidate.toon.approval.json` con persona,
fecha, huella de la revisión y suma de comprobación de la decisión. Estos
archivos no se sobrescriben. Los hashes permiten detectar cambios accidentales,
pero no autentican la identidad ni impiden falsificar los registros.

El estado externo avanza de DRAFT a IN_REVIEW y APPROVED sin editar el
candidato ni cambiar PARTIAL a COMPLETE. Incluso un cambio de formato exige
otra revisión. Conserva la carpeta anterior y crea una nueva con la revisión
incrementada y sin copiar sus registros de aprobación. El verificador necesita
las mismas entradas. Usa siempre `--require-approved` cuando se requiera una
aprobación válida. La aprobación v2 no publica conocimiento ni genera BPMN automáticamente.

### Exportar un grafo v2 aprobado

Desde la raíz del proyecto, con el entorno activo y el mismo caso de la revisión,
ejecuta el siguiente comando. Ajusta la versión a la del candidato.

```bash
as-is-analyzer generate-bpmn --flow "$caso/candidate.toon" --version 1 \
  --context "$caso/context.md" --evidence "$caso/evidence.toon" \
  --template-dir templates/camunda7 --output-dir "$caso/bpmn"
```

El archivo resultante es `"$caso/bpmn"/candidate/v1.bpmn`. Elige un
directorio por caso para distinguir candidatos con el mismo nombre. Si existe
el destino, v2 lo conserva y rechaza la escritura. Se verifican las entradas
aprobadas antes de generar y de nuevo antes de escribir el archivo.

Cada participante tiene un pool y un proceso con `isExecutable=false`. El
generador conserva las conexiones explícitas del grafo y las condiciones como
texto documental. No despliegues este modelo en un motor de ejecución.
La documentación JSON mantiene las referencias originales, los metadatos
técnicos y la cobertura. Se omiten los extractos de evidencia. Revisa siempre
nombres, descripciones y referencias antes de compartir un archivo.

El trazado horizontal v2 usa las dimensiones y convenciones de la plantilla
aprobada. Organiza las ramas por columnas, reserva espacio superior para
retornos y alinea los inicios por mensaje con su emisor cuando es posible.
Revisa etiquetas largas, ramas densas y cruces entre pools en Camunda Modeler.


## Publicar conocimiento

La publicación del modelo de flujo no equivale a documentar automáticamente todos los servicios, tablas y reglas. Tras aprobar, usa `document-artifacts` para incorporar sólo conocimiento respaldado a `knowledge/`, reutilizando IDs/aliases y manteniendo historial. No actualices conocimiento permanente desde un candidato `DRAFT` o `IN_REVIEW`.
