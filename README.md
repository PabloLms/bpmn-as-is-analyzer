# BPMN AS-IS Analyzer

Herramienta local para analizar evidencia de Dynatrace/HAR y código de microservicios, preparar un modelo AS-IS TOON con GitHub Copilot Chat y generar BPMN 2.0 mediante Python. El código de los microservicios permanece en sus repositorios originales. No se ejecutan servicios ni se accede a producción.

Toda la documentación Markdown del proyecto se redacta en español. Los identificadores, nombres de campos, estados y formatos técnicos conservan su forma definida.

## Empieza aquí

1. Lee [Arquitectura](docs/01-arquitectura.md) para entender los componentes y límites.
2. Selecciona la carpeta de proyecto y valida el [catálogo de servicios](docs/02-entradas-y-catalogo.md).
3. Sigue [Operación de un caso](docs/03-operacion-de-casos.md) para abrir la GUI y preparar evidencias.
4. Usa los agentes y skills según [Agentes y TOON](docs/04-agentes-y-toon.md).
5. Revisa, aprueba y genera el diagrama siguiendo [Aprobación y BPMN](docs/05-aprobacion-y-bpmn.md).

## Documentación

| Guía | Contenido |
|---|---|
| [Arquitectura](docs/01-arquitectura.md) | Componentes, límites, artefactos y recorrido completo. |
| [Entradas y catálogo](docs/02-entradas-y-catalogo.md) | HAR/Dynatrace, repositorios Java, configuración por entorno, perfiles y Feign. |
| [Operación de casos](docs/03-operacion-de-casos.md) | GUI, escenarios, resultados en `Work` y manejo de errores. |
| [Agentes y TOON](docs/04-agentes-y-toon.md) | Responsabilidad de cada agente/skill y contrato de `candidate.toon`. |
| [Aprobación y BPMN](docs/05-aprobacion-y-bpmn.md) | Estados humanos, hash, publicación y generación Camunda 7. |
| [Repositorios](docs/06-mantenimiento-de-repositorios.md) | Servicios Java y configuración por entorno desde YAML. |
| [Desarrollo y pruebas](docs/07-desarrollo-y-pruebas.md) | `.venv`, launchers, propósito de scripts y comandos de pytest/Maven. |

## Abrir un proyecto de trabajo

Al iniciar la GUI, elige una carpeta externa. Puedes usar una por equipo o sistema. **Crear o abrir YAML** coloca una copia editable de [la plantilla](config/microservices.example.yaml) en `config/microservices.yml` si falta. Completa los nombres, descripciones, versión Java, rutas y entornos. Guarda el archivo y pulsa **Validar y abrir proyecto**. El análisis se habilita cuando el catálogo y las rutas son válidos.

```text
<proyecto>/
├── config/microservices.yml        Catálogo local
├── context/project.md             Alcance y vocabulario del proyecto
├── indices/                       Índices Java reutilizables
├── knowledge/                     Conocimiento publicado e historial
└── cases/case-<fecha>-<hora>-<id>/
    ├── manifest.json
    ├── context.md
    ├── project-context.md         Copia del contexto al preparar el caso
    ├── evidence.toon o evidence.json
    ├── graph-context.toon         Si se obtuvo el grafo
    ├── analysis/copilot-input.json
    ├── modeling/candidate.toon    Grafo v2
    ├── modeling/review.md         Informe y pendientes
    ├── refinements/history/       Borradores previos a los ajustes
    ├── preview/borrador-v<versión>.bpmn
    └── bpmn/v<versión>.bpmn
```

La GUI utiliza la carpeta elegida durante la sesión. Al preparar un nuevo análisis se crea automáticamente una subcarpeta en `cases/`. Para abrir un caso anterior usa **Mis análisis → Retomar análisis**. El contexto compartido aporta definiciones y alcance. La correlación y el modelo deben citar evidencia del caso.

Para que la CLI trabaje en el mismo proyecto, puedes definir la ruta antes de abrir la GUI. La variable también rellena el selector inicial. Cada proyecto usa sus propios índices al entrar desde la GUI.

```bash
export AS_IS_PROJECT_DIR="$HOME/Analisis/mi-proyecto"
mkdir -p "$AS_IS_PROJECT_DIR"
```

Si usas un catálogo anterior, copia su contenido en el nuevo YAML y revisa las rutas relativas. En la CLI se conserva la lectura del antiguo `microservices.local.yaml` si falta el archivo nuevo. La GUI conserva cada versión revisada dentro de su caso.

## Inicio rápido en Linux

Ejecuta los comandos en Bash desde la raíz del repositorio, donde está `pyproject.toml`. El analizador admite Python 3.11 o superior. El ejemplo usa Python 3.12 para ambos entornos porque Code-Graph-RAG requiere al menos esa versión.

En Ubuntu 24.04, instala las herramientas del sistema que te falten:

```bash
sudo apt update
sudo apt install python3.12 python3.12-venv python3-tk ripgrep openjdk-17-jdk maven
```

### Instalar el analizador

```bash
python3.12 -m venv .venv-analyzer
source .venv-analyzer/bin/activate
python -m pip install -e .
as-is-analyzer --help
```

En cada terminal nueva, ejecuta `source .venv-analyzer/bin/activate` desde la raíz para usar la CLI, la GUI y las pruebas.

### Preparar Code-Graph-RAG para analizar Java

```bash
python3.12 -m venv .venv-cgr-linux
.venv-cgr-linux/bin/python -m pip install -r requirements-cgr.txt
rg --version
javac -version
mvn -version
```

El analizador detecta Code-Graph-RAG por su ruta. Mantén activo `.venv-analyzer`.

### Abrir la interfaz gráfica

Desde una sesión de escritorio con Tk disponible, ejecuta:

```bash
as-is-analyzer-gui
```

### Revisar la configuración

**Repositorios** muestra los servicios, perfiles y carpetas de configuración de cada entorno. Usa **Abrir YAML…** y luego **Recargar YAML** para aplicar cambios. Puedes trabajar con fuentes locales sin metadatos Git. El análisis usa el contenido que encuentres en esas rutas y deja la gestión de versiones en manos de tu equipo. [Ejemplos y reglas del catálogo](docs/06-mantenimiento-de-repositorios.md).

### Cómo configurar `microservices.yml`

Para empezar, elige **una fuente de configuración por servicio y entorno**. Un servicio puede leer su archivo local y usar otra fuente en desarrollo. La lista `configuration_repositories` indica dónde se guarda la configuración de cada entorno. Cada servicio se vincula a la carpeta que le corresponde mediante `configuration_repository_id`.

| Situación | Qué escribir en el entorno |
|---|---|
| El repositorio del entorno contiene un YAML completo por servicio. | `configuration_repository_id`. Declara la carpeta una vez y reutiliza el ID en todos los servicios que la compartan. |
| Conoces la ruta exacta del archivo o tiene un nombre que el analizador no reconoce. | `config_files`. Puedes indicar una ruta absoluta o una ruta relativa al microservicio, incluso si apunta a otra carpeta. |
| El YAML externo contiene sólo los cambios respecto a una base común. | Ambos campos. Primero se leen los archivos de `config_files` en el orden declarado y después los del repositorio. Si una clave se repite, prevalece el último valor leído. |

#### Ejemplo con Productos

Supón que la carpeta de trabajo se llama `Case` y está al lado de `Productos` y `config-dev`. Para analizar este servicio en `local` y `dev`, guarda lo siguiente en `Case/config/microservices.yml`:

```yaml
version: 1

configuration_repositories:
  - repository_id: config-dev
    environment: dev
    repository_path: ../../config-dev

services:
  - service_id: products
    display_name: Productos
    description: Consulta y registro de productos
    java_version: 17
    repository_path: ../../Productos
    environments:
      local:
        config_files: [Productos-boot/src/main/resources/application.yml]
      dev:
        profiles: [dev]
        configuration_repository_id: config-dev
```

- Al elegir **local**, el analizador lee `Productos/Productos-boot/src/main/resources/application.yml`.
- Al elegir **dev**, busca en la raíz de `config-dev/` y selecciona `Productos.yml` por el nombre visible del servicio. Los demás servicios pueden apuntar a `config-dev` y cada uno resolverá sus propios archivos.
- Para añadir `uat`, `stg` o `prd`, declara cada repositorio una vez y enlázalo en los servicios que lo usen. La clave del entorno debe coincidir con `environment`.

**¿Y si quieres elegir el fichero exacto?** Sustituye el bloque `dev` del ejemplo por el siguiente. Elimina la entrada de `configuration_repositories` si ya ningún servicio la referencia. La ruta de `config_files` parte de `Productos/`.

```yaml
      dev:
        profiles: [dev]
        config_files: [../config-dev/Productos.yml]
```

El analizador busca en la raíz de la carpeta configurada archivos `.yml`, `.yaml` y `.properties` por ID, nombre visible o alias. Normaliza mayúsculas, separadores, sufijo de entorno y `-boot`. Si hay varias coincidencias, las procesa por nombre. Si ninguna coincide, la carpeta por sí sola no aporta propiedades. Para un archivo dentro de una subcarpeta usa la ruta explícita en `config_files`.

#### Diccionario del catálogo

| Campo | Cómo configurarlo |
|---|---|
| `version` | Versión del formato del catálogo. Usa `1`. |
| `configuration_repositories` | Lista de carpetas compartidas. Puedes omitirla si utilizas sólo archivos explícitos. |
| `repository_id`, `environment` | Identificador único de la carpeta y nombre del entorno al que pertenece, por ejemplo `config-dev` y `dev`. |
| `repository_path` | Carpeta del servicio o de la configuración. Se resuelve desde el directorio del catálogo. Admite rutas absolutas. |
| `services` | Lista de microservicios. Añade una entrada por cada servicio que analizarás. |
| `service_id`, `display_name` | ID único y estable para las referencias, y nombre que se muestra en la GUI. Ambos sirven para buscar el YAML. |
| `aliases` | Nombres alternativos, por ejemplo `[products-api, productos-api]`, para identificar el mismo servicio en telemetría, clientes o configuración. |
| `description`, `java_version` | Descripción funcional y versión Java declarada, por ejemplo `17`. La versión es informativa. El JDK se elige en el sistema. |
| `source_roots` | Arreglo de directorios con fuentes Java, relativos al servicio o absolutos. Al omitirlo se buscan módulos con `src/main/java`. |
| `bytecode_roots` | Arreglo de carpetas con clases ya compiladas, relativas al servicio o absolutas, por ejemplo `[Productos-boot/target/classes]`. Al omitirlo se usa `target/classes`. |
| `environments` | Entornos disponibles en la GUI. Incluye al menos uno por servicio. |
| `profiles` | Perfiles Spring que se suponen activos, por ejemplo `[dev]`. Si se omite, se consulta `spring.profiles.active` donde esté disponible. El perfil por sí solo no selecciona una carpeta. |
| `configuration_repository_id` | ID de una configuración declarada para ese mismo entorno. La sola existencia de `configuration_repositories` no establece el vínculo. |
| `config_files` | Archivos concretos en orden de lectura, relativos al servicio o absolutos. Cada uno debe existir. |
| `classpath_entries`, `classpath_file` | Rutas a dependencias Java o a un archivo con el classpath. Úsalos para análisis de bytecode con dependencias ya disponibles. |
| `feign_overrides` | Mapeo manual confirmado de nombre o `contextId` Feign a un `service_id` existente, por ejemplo `{userClient: users}` en el servicio que llama a Productos. |

Puedes omitir campos opcionales vacíos o con `null`, salvo que `source_roots: []` o `bytecode_roots: []` desactiva esas raíces y no equivale a omitirlas. Esos dos campos no aceptan `null` ni rutas vacías. Los identificadores, nombres visibles y rutas obligatorios tampoco pueden estar vacíos. En Windows, usa rutas nativas entre comillas simples, por ejemplo `'C:\proyectos\Productos'`, o rutas relativas con `/`. Al guardar, pulsa **Recargar YAML** y revisa el entorno en **Configuración → Repositorios**. Para verificar el archivo utilizado en un análisis, consulta las referencias de configuración del caso. Evita guardar credenciales en el catálogo.

### Seguridad antes de compartir

Lee la [guía de entrega y piloto autorizado](docs/09-entrega-git.md). Revisa las rutas admitidas, el índice y la historia en el repositorio real. Mantén fuera del árbol de código los catálogos activos, los ejemplos de dominio, los repositorios y los resultados de los análisis. Un repositorio privado también requiere autorización.

La captura de cuerpos Feign aplica por defecto **solo estructura** en todos los entornos. Únicamente para datos de laboratorio generados localmente, puedes activar la captura de valores de forma explícita con `AS_IS_SYNTHETIC_PAYLOADS=1` en DEV o UAT. El programa no comprueba la procedencia de los datos. Los contextos, referencias, nombres de campos e índices siguen siendo sensibles. No envíes a Copilot un paquete sin verificar antes todo su contenido.

## Prueba de un flujo

Esta guía parte de la GUI y termina en un modelo candidato revisado. La aprobación y generación BPMN son pasos posteriores, explícitos y opcionales. Ejecuta los comandos desde la carpeta `bpmn-as-is-analyzer`.

### 1. Ingresar datos

La GUI arranca en **modo oscuro**. Pulsa **Usar tema claro** en la pantalla de proyecto o en la barra lateral para alternar el tema durante la sesión. El cambio conserva el caso activo y los datos introducidos.


1. Instala las dependencias y abre la GUI como se indica en [Inicio rápido](#inicio-rápido). Para `javac`, instala además un JDK y verifica que `java` y `javac` estén disponibles en `PATH`.
2. Abre el proyecto y comprueba, en **Configuración → Repositorios**, las rutas de cada servicio y la configuración del entorno. Edita el catálogo y vuelve a cargarlo si corresponde.
3. Ten disponibles los archivos de entrada de la prueba, según el escenario. No copies credenciales, tokens ni datos personales a las instrucciones del chat; los casos DEV/UAT y los índices pueden contener información sensible.
4. Vuelve a **Nuevo análisis** y elige una de las siguientes opciones en **Escenario**.

#### Sólo Dynatrace

Usa este escenario cuando cuentas con uno o varios CSV/JSON de Dynatrace y no tienes HAR.

1. Elige **Sólo Dynatrace** y usa **Agregar…** para seleccionar los archivos de la prueba.
2. Selecciona el **Entorno** correspondiente, por ejemplo `uat`.
3. Los servicios se buscan automáticamente a partir de los componentes observados y sus aliases en el catálogo. Las coincidencias ambiguas o desconocidas quedan sin resolver; no se asigna un repositorio por suposición.
4. Continúa con [Preparar el caso](#3-preparar-el-caso).

Los registros se agrupan por `traceId`. Una fila de log es una observación técnica, no necesariamente una actividad de negocio.

#### HAR + Dynatrace

Usa este escenario cuando también tienes la captura HAR correspondiente a la prueba.

1. Elige **HAR + Dynatrace** y usa **Elegir…** para seleccionar un archivo HAR.
2. En **Dynatrace CSV / JSON**, usa **Agregar…** para seleccionar uno o varios archivos.
3. Selecciona el **Entorno** correspondiente. Los servicios se resuelven desde los componentes Dynatrace, igual que en el escenario anterior.
4. Continúa con [Preparar el caso](#3-preparar-el-caso).

HAR y Dynatrace se correlacionan únicamente cuando comparten el mismo `traceId`. Si falta o no coincide, revisa la limitación en la evidencia; no se emparejan por hora o URL.

#### Sólo endpoint + código

Usa este escenario para examinar una ruta del código local sin archivos HAR o Dynatrace.

1. Elige **Sólo endpoint + código**.
2. En **Endpoint y método**, selecciona el método HTTP y escribe la ruta, por ejemplo `POST` y `/api/ejemplo`.
3. En **Microservicios**, selecciona uno o varios servicios del catálogo y elige un **Entorno** configurado para todos ellos.
4. Continúa con [Preparar el caso](#3-preparar-el-caso).

La herramienta no envía una petición: la ruta y las llamadas encontradas son evidencia estática y no prueban que el flujo se haya ejecutado.

En **Frontend Java** puedes elegir `heuristic` o `javac`. Pulsa **Preparar caso** una sola vez. El caso queda en `cases/` dentro del proyecto activo. Para retomar un caso anterior, entra en **Mis análisis** y haz doble clic en su fila. **Abrir otra carpeta…** permite elegir un caso externo.

### 2. Ejecutar análisis

El programa extrae y relaciona las evidencias, indexa el código y prepara el grafo v2. La ejecución es local y pasa automáticamente a los hallazgos. El resumen de fuentes está en `context.md`. El manifiesto `manifest.json` indica los archivos de evidencia. Los repositorios e índices están en **Configuración**.

### 3. Revisar hallazgos

Selecciona un hallazgo para ver sus fuentes. Consulta **Cobertura** para identificar pendientes, **Trazabilidad** para inspeccionar actividades y conexiones e **Historial** para leer informes anteriores. **Informe** abre `modeling/review.md`.

**Abrir borrador en VS Code** reconstruye `preview/borrador-v1.bpmn` desde `modeling/candidate.toon` en la primera versión. Instala una extensión BPMN en VS Code y habilita el comando `code` o `code-insiders` en el PATH. El diagrama provisional está identificado como BORRADOR. Los cambios manuales en el BPMN provisional se pierden al regenerarlo. La aprobación utiliza el candidato validado.

En **Ajustar con Copilot → Comparar propuesta…**, pega el JSON de [Copilot Chat](docs/04-agentes-y-toon.md) o pulsa **Revisar selección guardada** si ya la importaste. La comparación se ejecuta en tu equipo sin enviar mensajes al chat. Cada etiqueta, nota y resumen se decide por separado.

1. Selecciona una fila para ver la propuesta, el contenido actual y las evidencias citadas. Revisa también **Pendientes del analizador**.
2. Elige **Aceptar**, **Editar…** o **Descartar**. Las contradicciones detectadas deben corregirse o excluirse. Si una referencia es inválida, corrige el JSON o descarta la fila afectada.
3. En **Vista previa**, compara el resumen, el informe actual y el resultante. **Aplicar selección** sustituye la propuesta guardada por lo aceptado o corregido. Las filas sin decidir quedan fuera, aunque hubieran sido importadas anteriormente. El borrador previo se conserva en `refinements/history/`.

Cerrar la comparación antes de aplicar deja el caso intacto. Si aplicas ajustes, vuelve a abrir el borrador en VS Code para ver las etiquetas actualizadas.

### 4. Aprobar

Pulsa **Ir a aprobación** y revisa el informe. **Volver a revisar** permite seguir ajustando el borrador. Al aprobar, confirma los pendientes si la cobertura es parcial y verifica el usuario local. Solo la confirmación de **Aprobar versión** fija el paquete y registra tu decisión.

### 5. Generar resultado

**Generar BPMN** comprueba la aprobación y crea `bpmn/v1.bpmn` para la versión 1. **Abrir en VS Code** abre ese resultado. **Nueva versión…** permite corregir el caso desde la evidencia original y conserva la versión aprobada. Consulta la [guía de aprobación](docs/05-aprobacion-y-bpmn.md).

## Límites importantes

- `traceId` es la clave primaria para correlacionar HAR y Dynatrace; `spanId` es auxiliar.
- Tree-sitter analiza fuentes Java. SootUp CHA se usa sólo cuando ya existe bytecode y classpath configurados; no compila microservicios.
- Las llamadas o destinos Feign sin evidencia/configuración se marcan como no resueltos.
- Code-Graph-RAG reutiliza índices por servicio y versión de fuente; cada caso consulta su flujo a profundidad 4. **Configuración → Índices** permite localizar el almacén local.
- Python construye el grafo y valida la propuesta de Copilot. La decisión de aprobación corresponde a una persona.
- Las rutas sin respaldo suficiente quedan pendientes en el informe.
- `$AS_IS_PROJECT_DIR/config/microservices.yml`, entradas, payloads y resultados temporales están excluidos de Git. No guardes secretos en el catálogo ni en los casos.

## Archivos locales antes de publicar

El archivo histórico `engine/code.zip` está excluido de Git. La fuente mantenida está en `engine/src/` y `engine/java/`. Para revisar los archivos nuevos desde un repositorio inicializado, ejecuta `git ls-files --others --exclude-standard`. Para comprobar si el ZIP ya estaba bajo seguimiento, ejecuta `git ls-files -- engine/code.zip`.

## Validación en Linux

Con `.venv-analyzer` activo, ejecuta la suite habitual:

```bash
python -m pytest -q
```

Las integraciones específicas del laboratorio se mantienen de forma local. Para comprobar el motor sin incorporar esos escenarios, sigue la [guía de entrega](docs/09-entrega-git.md).

## Licencia

La [licencia MIT](LICENSE) permite usar, modificar, distribuir y vender el software. Conserva el aviso de derechos de autor y el permiso de la licencia en las copias o partes sustanciales del software.
