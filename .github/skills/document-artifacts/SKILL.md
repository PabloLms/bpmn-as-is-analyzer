---
name: document-artifacts
description: Documenta entidades y relaciones AS-IS respaldadas por evidencias y respeta el flujo de aprobación.
---

1. Verifica caso, alcance y evidencia; el contexto resumido y el grafo estático no son confirmaciones independientes. Distingue `OBSERVED`, `CODE_CONFIRMED`, `USER_CONFIRMED`, `INFERRED` y `UNKNOWN`, con localizadores verificables.
2. Antes de proponer una entidad, comprueba IDs estables, tipo y aliases existentes. Si varios candidatos coinciden, no los fusiones por similitud: presenta la ambigüedad a la persona responsable. Documenta las relaciones propuestas, servicios y entorno sin inferir ejecución ni causalidad.
3. Mantén borradores dentro del case-id y no modifiques conocimiento permanente antes de la aprobación humana. Tras la aprobación y una solicitud autorizada, usa las interfaces existentes para registrar sólo entidades/relaciones respaldadas por evidencia; no supongas que una operación de entidad también registra relaciones. Conserva las versiones anteriores y evita documentos vacíos.
4. Redacta en español y no incluyas payloads, credenciales, cuentas, tokens ni datos personales. No copies originales o código fuente a los documentos, no apruebes en nombre de la persona y no ejecutes servicios ni requests.