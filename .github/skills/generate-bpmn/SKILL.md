---
name: generate-bpmn
description: Guía la generación Python de BPMN 2 no ejecutable desde un ProcessModel aprobado y verificado.
---

1. Confirma la solicitud, el modelo aprobado, versión y destino. Python carga `approved-model.toon` o el JSON aprobado legado, valida `ProcessModel` y verifica el hash; si falta aprobación explícita o el contenido cambió, detén la generación y devuelve el modelo a revisión humana.
2. El generador actual crea un proceso `isExecutable="false"` con carriles, inicio, actividades secuenciales y fin. No dibuja gateways, ciclos, paralelismo, eventos/mensajes asíncronos ni aristas explícitas; campos adicionales o una descripción no crean esos elementos. Si la secuencia falsea el proceso, no la presentes como diagrama fiel.
3. Usa la CLI Python y los templates configurados; Copilot no produce ni modifica TOON aprobado, XML BPMN ni coordenadas. El generador comprueba IDs y referencias básicas de XML/DI, no sustituye validación semántica BPMN, interoperabilidad ni revisión visual. Informa los límites y solicita revisión humana del resultado.