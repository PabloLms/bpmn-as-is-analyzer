# Arquitectura

Esta guía explica quién hace cada trabajo y dónde termina cada responsabilidad. El sistema es local: Python orquesta y valida, Copilot analiza evidencia de forma interactiva y el generador Python crea el XML BPMN.

## Flujo de componentes

```mermaid
flowchart LR
    GUI[GUI Tkinter] --> CASE[CaseRequest / CaseManifest]
    CATALOG[Catálogo local<br/>servicios + entornos] --> CASE
    HAR[HAR] --> RUNNER[Case runner Python]
    DT[Dynatrace CSV/JSON] --> RUNNER
    REPOS[Repositorios externos<br/>sólo lectura] --> JAVA[Tree-sitter / SootUp]
    CASE --> RUNNER
    CATALOG --> JAVA
    CATALOG --> FEIGN[Resolución Feign por entorno]
    RUNNER --> CGR[Code-Graph-RAG<br/>entorno aislado]
    CGR --> CACHE[Índices reutilizables<br/>por servicio y huella]
    CGR --> WORK
    RUNNER --> WORK[manifest.json<br/>evidence.*<br/>context.md]
    JAVA --> RUNNER
    FEIGN --> RUNNER
    WORK --> COPILOT[Copilot Chat interactivo]
    COPILOT --> CANDIDATE[candidate.toon]
    CANDIDATE --> VALIDATE[Pydantic + hash + revisión humana]
    VALIDATE --> APPROVED[approved-model.toon]
    APPROVED --> BPMN[Generador Python<br/>Camunda 7 BPMN 2.0]
    BPMN --> OUTPUT[output/bpmn]
```

## Límites de responsabilidad

| Componente | Responsabilidad | No hace |
|---|---|---|
| GUI `engine/src/as_is_analyzer/gui.py` | Selecciona escenario, entradas y entorno; sólo endpoint requiere elegir servicios. | No invoca Copilot ni ejecuta los servicios analizados. |
| `case_management.py` | Valida inputs y crea un manifiesto con rutas, tamaños y hashes. | No copia HAR, Dynatrace ni repositorios al proyecto. |
| `ingestion/` | Normaliza HAR y Dynatrace; reduce cuerpos HAR y captura formas, con payloads completos sensibles sólo en casos antiguos o capturas sintéticas de laboratorio. | No deduce actividades de negocio desde cada log. |
| Catálogo local | Declara rutas fuente/bytecode, aliases, entornos y repos de configuración externos. | No contiene el código fuente ni debe contener secretos. |
| Tree-sitter | Encuentra sintaxis Java, rutas REST, llamadas locales, ramas, catches, tablas anotadas y Feign. | No demuestra que una ruta se ejecutó. |
| SootUp 4 CHA | Calcula un call graph estático desde bytecode y classpath existentes. | No compila ni ejecuta microservicios; no resuelve por sí solo reflexión, proxies o valores de runtime. |
| Code-Graph-RAG | Indexa cada versión de servicio en un almacén independiente y consulta por caso los símbolos observados, a profundidad 4. | No demuestra ejecución ni correspondencia con el código desplegado. |
| Case runner | Combina entradas, código configurado, trazas, rutas y Feign; escribe evidencia/contexto. | No genera por sí solo el modelo funcional ni llama a Copilot. |
| Agentes Copilot | Interpretan los artefactos del caso y, tras revisión, crean un candidato `ProcessModel` TOON. | No generan XML ni aprueban en nombre de una persona. |
| Pydantic/review | Decodifica TOON, valida estructura/referencias/estado y registra aprobación con hash. | No comprueba si una interpretación de negocio es verdadera sin revisión humana. |
| Generador BPMN | Transforma el modelo aprobado y los templates en XML/DI determinista. | No completa semántica ausente del modelo ni inventa gateways. |

## Evidencias y certeza

Cada afirmación debe clasificarse como `OBSERVED`, `CODE_CONFIRMED`, `USER_CONFIRMED`, `INFERRED` o `UNKNOWN`. `traceId` es la clave primaria de correlación entre logs y requests; `spanId` es auxiliar. El código estático puede demostrar que existe una llamada, pero no que se ejecutó. Una rama `if` tampoco es automáticamente una regla de negocio.

## Artefactos del caso

Un caso queda en `data/work/<case-id>/`:

- `manifest.json`: escenario, entradas, hashes, servicios y configuración/entorno usados.
- `evidence.json` o `evidence.toon`: evidencia normalizada, sin `raw_fields` ni valores de payload HAR; en casos antiguos o capturas sintéticas de laboratorio puede contener payloads Feign mock completos y sensibles.
- `context.md`: resumen para persona/agentes, con hallazgos, rutas y limitaciones.
- `graph-context.toon`: llamadas estáticas del grafo, cuando el análisis pudo completarse o producir resultado parcial.
- `candidate.toon`: creado por `as-is-modeler` en Copilot Chat; no lo genera automáticamente la GUI.
- Otros resultados auxiliares de SootUp, si se necesita persistirlos en versiones futuras.

Los archivos originales y los repositorios permanecen en su ubicación. El caso guarda referencias y hashes para trazabilidad.

## Límite BPMN actual

El contrato y el diagramador actuales convierten la lista ordenada de actividades en una secuencia lineal con lanes. Gateways, ciclos, eventos de mensaje y compensaciones no están modelados todavía. Si aparecen en la evidencia, se deben marcar como limitación y pedir definición; no se deben dibujar como si estuvieran soportados.
