# Operación de casos

## Requisitos

- Windows con Python 3.11 o superior y Tkinter.
- Para call graph SootUp, además JDK 17 en `JAVA_HOME` y Maven en `PATH`.
- `.venv` instalada con `python -m pip install -e .` desde la raíz del analyzer.
- Para Code-Graph-RAG, instala el entorno aislado indicado en [Desarrollo y pruebas](07-desarrollo-y-pruebas.md) y ten `rg` disponible. En Windows, la aplicación también busca el `rg` incluido en VS Code.

## Abrir

Desde la raíz `bpmn-as-is-analyzer`:

```powershell
as-is-analyzer-gui
```

Para ejecutar el fuente directamente y ver errores en consola:

```powershell
.\.venv\Scripts\python.exe .\engine\src\as_is_analyzer\gui.py
```

La consola muestra por defecto mensajes `DEBUG`, `INFO`, `WARNING` y `ERROR`: fases de ingesta, servicios, rutas y avance del grafo. Mientras cgr trabaja en una etapa larga se informa cada 15 segundos que sigue activo. Para reducir el detalle en la sesión actual:

```powershell
$env:AS_IS_LOG_LEVEL = 'INFO'
.\.venv\Scripts\as-is-analyzer-gui.exe
```

También se aceptan `DEBUG`, `WARNING` y `ERROR`. Los mensajes no incluyen payloads ni consultas con valores. El reporte bruto de cgr puede contener rutas y salida técnica sensible; la consola registra su ubicación sólo en nivel `DEBUG`.

El launcher `.venv\Scripts\as-is-analyzer-gui.exe` se genera al instalar el paquete editable; sólo es un wrapper del intérprete. Al cerrar la ventana termina el event loop y vuelve el prompt.

## Cargar el proyecto

En **Abrir proyecto**, selecciona el directorio externo. Usa **Crear o abrir YAML** y completa los entornos según la [guía de repositorios](06-mantenimiento-de-repositorios.md). Pulsa **Validar y abrir proyecto**. Edita `context/project.md` si quieres dejar contexto común. Al preparar el caso se conserva una copia con su evidencia dentro de `cases/<case-id>/`.

Al abrir el proyecto, la GUI copia la carpeta `.github` del analizador si no existe. Si ya existe con contenido diferente, pregunta si debe conservarla o reemplazarla por completo, incluidos sus workflows. Conservar la configuración propia puede dejar los agentes del analizador sin instalar. La opción **No volver a preguntar para este proyecto** guarda la decisión en `config/github.yml`: `on_difference: keep` conserva la carpeta y `on_difference: replace` la reemplaza automáticamente ante diferencias posteriores. Para volver a preguntar, cambia el valor a `ask` o elimina ese archivo. Si las carpetas son idénticas, no se modifica ninguna.

## Elegir escenario

### HAR + Dynatrace

1. En **Escenario de análisis**, elige `HAR + Dynatrace`.
2. Selecciona un archivo HAR.
3. Agrega uno o más CSV/JSON Dynatrace.
4. Elige el entorno y pulsa **Preparar caso**. Los componentes se resuelven desde Dynatrace.

La correlación se hace sólo por `traceId`. El HAR debe tener ID compatible en headers, `traceparent` o body. Sin ID compartido, la relación queda pendiente.

### Sólo Dynatrace

1. Elige `Sólo Dynatrace`.
2. Agrega uno o varios CSV/JSON.
3. Elige el entorno; los servicios se detectan automáticamente del CSV/JSON.
4. Pulsa **Preparar caso**.

### Sólo endpoint y código

1. Elige `Sólo endpoint + código`.
2. Indica método y URL/path.
3. Selecciona servicio(s) del catálogo y entorno.
4. Pulsa **Preparar caso**.

No se envía request al endpoint. El motor busca la ruta en el código local y modela la ruta estática disponible; la ejecución no queda confirmada sin HAR/Dynatrace.

## Salida del caso

Cada caso crea `<ruta-del-caso>/` con:

- `manifest.json`: modo, hashes de entradas, repositorios seleccionados, entorno, perfiles y referencias/hashes de config/classpath.
- `evidence.toon`: evidencia detallada; en casos antiguos o capturas sintéticas de laboratorio puede conservar payloads mock completos y debe tratarse como sensible.
- `context.md`: resumen español para lectura y contexto de Copilot.
- `graph-context.toon`: resultado estático de las consultas propias del caso, si pudo adjuntarse. Registra profundidad 4, huella de fuente y si cada índice fue creado o reutilizado. El estado también queda en el manifiesto y en `context.md`; errores, dependencias ausentes y resultados parciales se muestran en la GUI. La primera indexación puede tardar varios minutos y la réplica y reporte bruto también son sensibles.
- `candidate.toon`: **no lo crea la GUI**; lo produce el agente `as-is-modeler` después de analizar la evidencia.

Pulsa **Abrir carpeta del caso** cuando finalice cgr para localizar los artefactos. Los originales permanecen en su ruta de origen. Una observación informativa puede indicar que un índice existe pero no se identificó una entrada HTTP/Feign para ese servicio; la mensajería requiere revisión. Errores de indexación y componentes sin resolver se muestran como advertencias.

El grafo sólo contiene llamadas posibles: no prueba ejecución ni confirma que el código local corresponda a la versión desplegada. Si falla la copia o indexación de un servicio, se conservan los resultados de los demás como grafo parcial. Si un componente no existe en el catálogo o tiene varios candidatos, queda pendiente sin analizar un repositorio por suposición. SQL registra operación, tablas y, cuando se puede parsear, columnas y operadores de filtros; no guarda el texto completo ni sus valores. Las consultas no parseadas se contabilizan como limitación.

## Revisar tiempos y registros auxiliares

En un análisis nuevo, el lector Dynatrace convierte los milisegundos Unix de 13 dígitos de `content.timestamp` a UTC. Consulta `timestamp_original` y `timestamp_source` en la evidencia. Si el reloj exportado carece de zona, `timestamp_wall_delta_ms` mide la diferencia entre relojes. Verifica la zona de exportación antes de interpretarla. Una discrepancia entre instantes con zona genera un pendiente. El orden temporal por sí solo deja abierta la causalidad.

En **Hallazgos**, selecciona una causa para consultar sus referencias. **Cobertura** conserva la decisión por evidencia. El informe permite desplegar cada grupo y ver sus filas. El contador indica hallazgos individuales. Una fila puede contribuir a varias causas.

Las solicitudes reúnen detalles Feign con servicio, operación e identificadores de traza y span compatibles y una única asignación válida. El cierre HTTP requiere una solicitud de servidor inequívoca del mismo servicio y span nativo. Una respuesta técnica puede respaldar la solicitud sin confirmar el resultado funcional. Los eventos ambiguos siguen disponibles para revisión. Para comparar versiones del motor crea un caso nuevo con las mismas entradas, catálogo y perfil.

Los detalles y cierres de cuerpo Feign sin solicitud inequívoca se consultan en **Hallazgos** y **Cobertura**. Despliega el grupo en el informe para localizar la fila original y las solicitudes candidatas por huella de archivo y fila. Estas evidencias cuentan como pendientes y quedan fuera del recorrido BPMN. Una respuesta HTTP sin pareja conserva su propia actividad y su aviso.

### Evidencia de aplicación y SOAP

En **Cobertura**, selecciona una evidencia agrupada para consultar las actividades vinculadas. En **Trazabilidad**, cada actividad muestra sus fuentes. El informe identifica cada evidencia por fila, huella del archivo e identificador. Cuando varias publicaciones o recepciones comparten el contexto, las referencias se muestran juntas. La atribución individual y el resultado de negocio requieren comprobación adicional.

Una solicitud y una respuesta SOAP forman una actividad si comparten servicio, traza y span nativos, con direcciones y tiempos inequívocos e identificadores compatibles. Las parejas ambiguas, los mensajes sin atribución funcional y las cargas estructuradas omitidas quedan en **Hallazgos**. Una cabecera de idempotencia ausente genera un aviso para revisar su efecto.

### Cruzar registros de aplicación con Java

En **Configuración**, asigna el nombre observado a un único servicio mediante su identificador, nombre o alias. Selecciona el entorno del caso, por ejemplo `uat`, y comprueba los repositorios de la revisión desplegada. El motor usa primero los perfiles explícitos de ese entorno. También puede leer `spring.profiles.active` de los YAML configurados. La huella verifica la estabilidad de las fuentes locales durante el análisis. Compara la revisión local con la versión desplegada.

En una nueva captura Dynatrace incluye componente, logger, nivel, mensaje, hora con zona o época Unix e identificadores de traza y span de la misma familia. El índice Java busca llamadas de `log` y `logger` por clase, nivel y texto literal. Admite parámetros SLF4J `{}` y concatenaciones con prefijo fijo. Los argumentos y las plantillas se comparan en memoria. La referencia Java conserva la clase, el método, el archivo relativo, la línea, la huella y los perfiles.

En **Cobertura** verás el registro agrupado si una entrada HTTP única de la misma traza y span alcanza el método en el grafo del perfil. Cuando falta la entrada, una solicitud Feign puede aportar contexto si hay un contrato único, un destino resuelto en el catálogo y una llamada directa desde el método. La asociación describe contexto técnico y requiere evidencia adicional para confirmar el resultado de negocio.

En **Hallazgos** y en el informe revisa los pendientes por motivo. Una sentencia única puede quedar pendiente si faltan el span o la ruta. Ante varias sentencias comprueba el logger completo, el nivel y la revisión desplegada. Ante varios intentos revisa el identificador de solicitud y el número de intento. En la evidencia del caso, `event.java_log` conserva el estado del cruce y `summary.java_logs_correlated` cuenta las vinculaciones inequívocas.

## Errores

Los errores de validación aparecen en el diálogo. Los errores del worker de análisis se muestran en la consola como mensaje saneado y traceback. Revisa primero `manifest.json`, el entorno elegido, las rutas del catálogo y el estado SootUp/Feign en `context.md`.
