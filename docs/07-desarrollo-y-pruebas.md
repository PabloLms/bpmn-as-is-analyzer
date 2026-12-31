# Desarrollo y pruebas

## Entorno Python

Desde la raíz del proyecto:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

La instalación editable agrega `engine/src` al paquete y registra `as-is-analyzer` y `as-is-analyzer-gui` desde `[project.scripts]` en `pyproject.toml`. No compiles Python: el intérprete ejecuta los módulos directamente.

Si cambian dependencias o entrypoints, vuelve a ejecutar `python -m pip install -e .`. El launcher `.exe` dentro de `.venv\Scripts` es generado por pip/setuptools; no lo copies ni lo trates como un ejecutable autónomo.

Code-Graph-RAG requiere Python 3.12 o superior y otra versión de Tree-sitter. Crea su entorno separado, usando una versión de Python instalada:

```powershell
py -3.14 -m venv .venv-cgr
.\.venv-cgr\Scripts\python.exe -m pip install -r requirements-cgr.txt
```

Además requiere `rg` en `PATH`; en Windows la GUI puede usar el incluido en VS Code. `CGR_WORK_ROOT` permite elegir una raíz corta; por defecto es `$AS_IS_PROJECT_DIR/indices`.

- `i/<hash>-<id>/` contiene índices, réplicas y estado persistentes por servicio y huella de fuente. Se reutilizan sólo tras validar fuente, réplica, versión del motor y SQLite; cambios de contenido, archivos nuevos o eliminados y cambios de herramientas generan otro índice. Dos casos se coordinan mediante bloqueo. La pestaña **Índices** permite localizarlos.
- `c-<hash>/graph-report.json` es un reporte separado por caso. Cada caso consulta de nuevo sus propios símbolos a profundidad 4 y recibe su propio `graph-context.toon`.
- Los índices anteriores y los intentos incompletos no se borran automáticamente; ocupan espacio y pueden contener código sensible. No los elimines mientras haya análisis en curso.

La huella compara el código local incluido en la réplica; no confirma que sea la versión desplegada. Los cambios de configuración excluida no requieren reindexar el grafo, pero sí se releen en cada caso. Cambiar la profundidad modifica la consulta, no el índice.

## Entorno Java opcional

Para el runner SootUp se requiere JDK 17 y Maven. En Windows comprueba `JAVA_HOME` y agrega `%JAVA_HOME%\bin` a `PATH`. SootUp compila el helper `engine/java/sootup-runner`; no compila los servicios analizados.

La integración SootUp de tests compila exclusivamente fixtures Java temporales. No ejecuta microservicios ni contacta servicios externos.

## Ejecutar pruebas

Suite completa:

```powershell
python -m pytest -q
```

Sólo unitarias o integración:

```powershell
python -m pytest engine/tests/unit -q
python -m pytest engine/tests/integration -q
```

Pruebas puntuales útiles:

```powershell
python -m pytest engine/tests/unit/test_microservice_catalog.py -q
python -m pytest engine/tests/unit/test_project_setup.py -q
python -m pytest engine/tests/integration/test_case_runner.py -q
python -m pytest engine/tests/integration/test_sootup_integration.py -q
```

Las pruebas de apertura usan proyectos temporales y catálogos YAML. Las integraciones generan entradas sintéticas y fuentes Java locales.

Para probar explícitamente la GUI con Code-Graph-RAG real, instala primero el entorno aislado y `rg`, y ejecuta:

```powershell
$env:RUN_CGR_INTEGRATION = '1'
python -m pytest engine/tests/unit/test_gui.py::test_gui_runs_actual_isolated_graph -q
Remove-Item Env:RUN_CGR_INTEGRATION
```

Esta prueba crea un repositorio Java sintético temporal; no analiza ni ejecuta los servicios analizados. En la suite normal queda omitida.

## Mapa de módulos Python

| Módulo | Función |
|---|---|
| `gui.py` | GUI Tkinter con ttkbootstrap; entrada preferida para casos. |
| `graph_enrichment.py` | Ejecuta cgr en su entorno aislado y comunica estados parciales o fallidos. |
| `cgr_cache.py` | Calcula huellas, valida índices y coordina su reutilización entre casos. |
| `cgr_worker.py` | Prepara réplicas, indexa y genera el contexto estático para el caso. |
| `cli.py` | CLI, validación TOON/JSON, aprobación y generación BPMN. |
| `case_management.py` | Tipos de escenario, validación de entradas y manifiesto/hashes. |
| `case_runner.py` | Pipeline HAR/Dynatrace/catálogo, recorrido, Feign y escritura de `evidence.*`/`context.md`. |
| `microservice_catalog.py` | Esquema local, descubrimiento de servicios Java, merge no destructivo y asociación de repositorios de configuración por prefijo. |
| `project_setup.py` | Preparación del catálogo y validación de la carpeta externa. |
| `ingestion/har.py` | Exchanges HAR, trace headers/body y forma de payload sin valores. |
| `ingestion/dynatrace.py` | CSV/JSON, normalización, redacción y correlación exclusivamente por `traceId`. |
| `code_analysis/java.py` | REST/Spring y dependencias Maven/Gradle. |
| `code_analysis/java_graph.py` | Tree-sitter: entrypoints, métodos, llamadas, condiciones, exceptions, tablas/Feign. |
| `code_analysis/sootup.py` | Invoca helper SootUp cuando existe bytecode/classpath configurado. |
| `feign_resolution.py` | Resuelve interfaces Feign por override, properties y aliases del entorno. |
| `models/process.py` | Contrato unificado `ProcessModel`, referencias y gate de aprobación. |
| `toon/codec.py` | Serializa evidencia, decodifica TOON y convierte a/desde Pydantic. |
| `review/approval.py` | Transiciones `DRAFT`→`IN_REVIEW`→`APPROVED`, hash y publicación. |
| `bpmn/generator.py` | XML BPMN determinista y BPMN DI desde modelo aprobado. |

## Errores y depuración

Para ver errores de arranque de la GUI, ejecuta el `.py` directamente con la `.venv`; las excepciones del worker imprimen traceback saneado en `stderr`. Para SootUp revisa `JAVA_HOME`, `mvn -version`, bytecode roots y el classpath configurado por entorno.

## Linux

Para usar el entorno preparado en este equipo, ejecuta desde la raíz

```bash
source .venv-analyzer/bin/activate
as-is-analyzer --help
RUN_CGR_INTEGRATION=1 python -m pytest -q
```

Conserva también `.venv-linux/`, que contiene el intérprete de Python 3.12
de este entorno. La interfaz requiere Tk y una pantalla accesible. La prueba
de SootUp utiliza JDK 21 y Maven. La primera compilación puede descargar
dependencias. CGR necesita ripgrep (`rg`) en el PATH.

En una instalación nueva con uv disponible puedes crear ambos entornos así

```bash
uv venv --python 3.12 --seed .venv-analyzer
uv pip install --python .venv-analyzer/bin/python -e .
uv venv --python 3.14 .venv-cgr-linux
uv pip install --python .venv-cgr-linux/bin/python -r requirements-cgr.txt
```

En Linux se busca primero `.venv-cgr/bin/` y después `.venv-cgr-linux/bin/`.
La segunda ruta permite conservar un entorno de Windows en la misma carpeta
de proyecto. La instalación de CGR 0.9.1 fija cgr-graph-rs 0.1.70 porque
0.1.74 devuelve cinco valores a go_records() y el adaptador espera cuatro.
