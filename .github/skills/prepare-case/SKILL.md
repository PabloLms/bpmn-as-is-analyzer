---
name: prepare-case
description: Verifica alcance, procedencia, privacidad y disponibilidad de artefactos de un caso HAR/Dynatrace AS-IS.
---

1. Confirma la ruta completa del caso, case-id, modo, entorno, entradas y `service_id` del `manifest.json`; usa los nombres de artefactos indicados por el manifiesto. En Dynatrace, comprueba los componentes observados y sus coincidencias únicas en el catálogo. Registra componentes ambiguos/desconocidos, servicios o entornos faltantes y registros sin componente sin asignar repositorios por suposición.
2. Lee `context.md` como resumen y un solo evidence del mismo caso; prefiere TOON y usa JSON como fallback heredado. Comprueba que las fuentes de entrada/configuración tengan referencias y hashes cuando correspondan, sin exponer valores. No copies originales ni código fuente a la salida del agente.
3. Trata todos los artefactos como sensibles. HAR conserva formas sin valores; en casos antiguos o capturas sintéticas de laboratorio, `body_observed_payloads` puede conservar payloads mock parseados completos, incluso secretos y datos personales. En PRD/sin entorno se espera shape-only. No reproduzcas payloads, credenciales ni datos personales en informes o logs; si aparecen datos sensibles, advierte sobre el manejo sin modificarlos ni revelar su contenido.
4. Comprueba que HAR y Dynatrace sólo se relacionen por `traceId`; `spanId` es auxiliar. Conserva archivo/fila, trazas sin correlación y registros repetidos sin convertirlos en ejecuciones independientes.
5. Si existe `graph-context.toon`, verifica case-id, entorno, `evidence_sha256`, `report_evidence_status`, `case_source_status`, `source_revision_status`, profundidad y errores. El índice reutilizado es estático y no prueba ejecución ni versión desplegada. Si el grafo falta o falla, continúa con la evidencia disponible y comunica la cobertura; no lo simules.
6. Revisa `source_snapshot_status`, configuración y estado real de SootUp. Si bytecode o classpath faltan, conserva Tree-sitter y documenta el límite; tampoco declares ejecutado SootUp sólo porque exista bytecode. No compiles ni ejecutes microservicios, no envíes requests y no busques repositorios fuera del alcance.

## Intercambio local de fase 7

El Analista selecciona un flujo del índice de evidencia y una revisión de conocimiento. Atiende una solicitud pendiente por vez. Consulta únicamente los IDs admitidos por su ámbito. Guarda los hallazgos, referencias y limitaciones mediante respond. Solicita un especialista local únicamente cuando sea pertinente. Nunca incluyas registros completos, valores sensibles o secretos en las respuestas.

Usa el protocolo local de refinamiento y cobertura. El alcance se fija en el manifiesto del caso. Nunca decidas por la persona revisora ni publiques desde un rol de análisis, modelado o revisión.
