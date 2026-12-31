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

## Errores

Los errores de validación aparecen en el diálogo. Los errores del worker de análisis se muestran en la consola como mensaje saneado y traceback. Revisa primero `manifest.json`, el entorno elegido, las rutas del catálogo y el estado SootUp/Feign en `context.md`.
