---
name: review-as-is
description: Revisa un candidato ProcessModel AS-IS, sus evidencias y limitaciones BPMN antes de la revisión humana.
---

1. Identifica caso y candidato; lee manifiesto, contexto y un único evidence del mismo caso, más `graph-context.toon` si existe. El contexto y los índices de observaciones duplican vistas de la evidencia, no la corroboran. DEV/UAT puede contener payloads mock completos y sensibles; no reproduzcas valores ni secretos.
2. Valida TOON/`ProcessModel` y referencias cuando la CLI esté disponible. Verifica IDs, estados, `evidence_ids`, participantes, artefactos y, si corresponde, hash de aprobación. La validación estructural no equivale a aprobación funcional.
3. Para cada actividad material verifica fuente, localizador y `confidence`; distingue `OBSERVED`, `CODE_CONFIRMED`, `USER_CONFIRMED`, `INFERRED` y `UNKNOWN`. Comprueba `traceId`, archivo/fila y límites de correlación; no derives causalidad de timestamps, spans o grafos estáticos. En `ENDPOINT_ONLY`, el endpoint indicado no es una ejecución observada.
4. Contrasta contratos Feign y versiones, callbacks, mensajería, persistencia, reglas y resultados. Las configuraciones alternativas no confirmadas, un HTTP 200 o la publicación de un mensaje no prueban destino efectivo, éxito funcional ni consumo. Revisa sólo repos y entorno del manifiesto.
5. Comprueba huellas, hash de evidence, `query_depth`, `case_source_status`, `source_revision_status`, `index_status`, errores y cobertura de cgr/SootUp. Un índice reutilizado o un anchor coincidente no prueba ejecución ni versión desplegada.
6. El generador sólo dibuja una secuencia lineal no ejecutable con carriles, inicio y fin; no gateways, ciclos, paralelismo ni message flows. Si la secuencia inventa causalidad o aplasta una decisión material, señálalo como bloqueante; campos extra y descripciones no agregan soporte gráfico.
7. Entrega hallazgos primero, por severidad, con consecuencia, referencia concreta y corrección o pregunta; después indica preguntas humanas, brechas y conclusión de preparación. Si no hay hallazgos, declara los límites de revisión. No edites el candidato ni cambies estados, no publiques, no apruebes ni generes XML; la aprobación debe ser expresa y aplicada por Python.

## Intercambio local de fase 7

El Reviewer contrasta candidate.toon con coverage.toon, el contexto consolidado y los IDs citados. Formula solicitudes con requested_by=reviewer antes de congelar la revisión. Comprueba exclusiones, tareas sin evidencia, callbacks y límites de entrega. La persona responsable decide cuándo enviar a revisión y si acepta las limitaciones. Nunca ejecutes la aprobación de un caso.

Usa el protocolo local de refinamiento y cobertura. El alcance se fija en el manifiesto del caso. Nunca decidas por la persona revisora ni publiques desde un rol de análisis, modelado o revisión.
