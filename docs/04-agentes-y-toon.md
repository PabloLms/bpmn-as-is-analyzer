# Agentes y revisión v2


Dynatrace, HAR con Dynatrace y endpoint con código abren **Revisar hallazgos** con un borrador local en `modeling/candidate.toon`. En **Trazabilidad** contrasta las conexiones con sus fuentes. Una llamada posible en Java y una recepción observada tienen distinto valor probatorio.

1. Abre la carpeta del caso en VS Code junto con este repositorio. Revisa el contenido de `analysis/copilot-input.json` antes de compartirlo.
2. En **Ajustar con Copilot**, escribe las observaciones que quieres resolver. Pulsa **Copiar solicitud para Copilot** y pégala en Copilot Chat con `as-is-coordinator`. El coordinador delega en los tres especialistas. Cada envío puede consumir cuota. También puedes continuar con la revisión local.
3. Abre **Comparar propuesta…**. Pega la respuesta JSON o carga la propuesta ya guardada y pulsa **Comparar propuesta**. La comparación es local y se puede cancelar sin escribir en el caso.

## Cómo leer la comparación

**Revisar selección guardada** abre los elementos que ya se importaron y siguen en el borrador. El símbolo ✓ indica coincidencia con el borrador actual, independientemente del respaldo de la evidencia. Si una nota conserva el texto pero cambia de estado, se muestra la transición. Para comparar una respuesta nueva, pega su JSON en el editor. Las diferencias de texto aparecen en dos columnas. Los informes anteriores están en **Historial**.


La etiqueta de una actividad, la nota que la acompaña y los tres resúmenes tienen decisiones independientes. Una etiqueta puede estar respaldada aunque la observación que la acompaña confunda recepción técnica con resultado de negocio.

| Contraste | Cómo decidir |
|---|---|
| Con respaldo | Contrasta el dato puntual con la fuente. Por ejemplo, la etiqueta HTTP coincide con el estado de respuesta. |
| Contradicción | Corrige o descarta. La aplicación bloquea la aceptación directa si detecta un estado HTTP incompatible o una negación de recepción técnica correlacionada. |
| Precisar alcance | Separa el enlace HTTP observado de la causalidad de la secuencia completa, y el código asociado de una rama ejecutada. |
| Criterio humano | Revisa las afirmaciones con las fuentes locales. El contraste automático usa reglas concretas para texto en español y no identifica todas las contradicciones posibles. |
| Referencia inválida | Revisa los IDs completos, el nodo y la procedencia. Una captura de otra versión impide abrir la comparación. |

**Pendientes del analizador** mantiene los vacíos que proceden de la evidencia. La opción de marcar una observación de Copilot como pendiente afecta a esa observación. No resuelve vacíos locales. Por ejemplo, una publicación sin recepción correlacionada continúa abierta aunque la respuesta del agente la omita. Una recepción confirmada permite dejar pendiente el procesamiento posterior.

En **Vista previa** revisa los cambios de etiqueta, los resúmenes, los elementos descartados y los que no se incluirán. Las propuestas se comparan con la evidencia original de la versión. **Aplicar selección** sustituye la propuesta previa y guarda el borrador anterior en Historial. El grafo conserva sus conexiones. Para incorporar algo ya guardado hay que seleccionarlo de nuevo. Si el borrador cambia mientras comparas, vuelve a abrir la pantalla. La aprobación humana sigue siendo independiente.

El analista identifica evidencias y vacíos. El modelador contrasta participantes, decisiones y mensajes. El revisor verifica la cobertura. El coordinador devuelve el JSON solicitado con la huella del paquete. Cada observación cita un evidence_id. Para modificar una etiqueta se requieren node_id y label vinculados a esa evidencia. La GUI guarda el resultado en `modeling/review.md` y los informes anteriores en `refinements/history/`.
