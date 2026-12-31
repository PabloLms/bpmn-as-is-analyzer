---
name: approve-knowledge
description: Guía la aprobación humana explícita, el hash y la publicación versionada de un modelo AS-IS revisado.
---

1. Identifica el caso, modelo, versión, destino y resultado de la revisión. La aprobación requiere una decisión expresa del usuario sobre ese contenido; no la deduzcas de una solicitud de revisión o generación. No inventes la identidad de la persona aprobadora.
2. Valida el `ProcessModel` y comprueba que esté `IN_REVIEW`. Una validación estructural no confirma reglas de negocio ni corrige límites BPMN. Si hay secuencias engañosas, incertidumbres materiales o cambios pendientes, solicita resolución antes de aprobar.
3. Usa la CLI de aprobación sólo con autorización expresa y un aprobador indicado; la CLI cambia el estado, registra `content_sha256` y publica el modelo aprobado. Verifica versión, slug/destino y posibles conflictos antes de invocarla. No modifiques directamente el TOON aprobado ni su hash.
4. Cualquier modificación posterior del contenido invalida la aprobación y requiere una nueva revisión y aprobación. Conserva el historial; no sustituyas un modelo distinto ni reutilices una versión anterior para contenido cambiado. No ejecutes microservicios ni envíes requests durante la aprobación.