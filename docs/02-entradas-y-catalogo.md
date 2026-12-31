# Entradas y catálogo de microservicios

## Escenarios de entrada

| Escenario | Datos obligatorios | Código fuente |
|---|---|---|
| HAR + Dynatrace | Un HAR y uno o más CSV/JSON Dynatrace. | Se buscan automáticamente en el catálogo los componentes observados. |
| Sólo Dynatrace | Uno o más CSV/JSON Dynatrace. | Se buscan automáticamente en el catálogo los componentes observados. |
| Sólo endpoint | Método, endpoint, microservicio(s) y entorno. | Obligatorio: ruta local declarada en el catálogo. No se ejecuta ni consulta el endpoint. |

## Regla de correlación

Para los CSV Dynatrace del workspace y los HAR, `traceId` es la clave primaria y única. Se lee de `content.traceId`, `dt.trace_id`, `traceparent` u otros headers/campos reconocidos. El `spanId`/`dt.span_id` aporta granularidad y puede faltar; nunca sustituye a `traceId` para agrupar el flujo.

HAR y Dynatrace se vinculan cuando comparten `traceId`. Si no existe ese identificador común, el caso queda sin correlación. No se inventa un enlace por similitud de URL, orden o tiempo.

El campo `componente` tiene prioridad sobre nombres genéricos de servicio. Se compara, sin distinguir mayúsculas, con IDs, nombres y aliases del catálogo; si no coincide se intenta retirar el sufijo `-boot`. Las coincidencias múltiples y los nombres desconocidos se registran sin asignar un repositorio. Se incluyen componentes de todos los traces de entrada, que permanecen separados por `traceId`.

## Archivos HAR

El lector procesa `log.entries` y extrae método, URL sanitizada, status, timestamp, duración, nombres de parámetros y nombres/tipos de campos de request/response. No guarda los valores del body ni headers de autenticación. UUIDs e IDs numéricos largos en el path se sustituyen por `{id}`. `traceId` y `spanId` pueden venir de headers o de JSON anidado.

## Repositorios del proyecto

Al abrir la GUI elige una carpeta externa y valida su archivo `config/microservices.yml`. Las rutas de cada servicio y de los repositorios de configuración se declaran en el catálogo. La pestaña **Repositorios** lee esas entradas y permite consultar las rutas por entorno. Consulta [Repositorios y entornos](06-mantenimiento-de-repositorios.md).

## Catálogo local

La GUI copia [la plantilla](../config/microservices.example.yaml) si falta el catálogo. Edita el YAML y guárdalo antes de validar. Cada servicio declara:

- `service_id`, `display_name`, `description`, `java_version`, aliases y `repository_path`.
- `source_roots` (por defecto `src/main/java`) y `bytecode_roots` (por defecto `target/classes`).
- Un bloque `environments` por entorno con perfiles Spring, config files locales opcionales, classpath y `configuration_repository_id`.

La colección `configuration_repositories` guarda por separado cada repositorio de configuración, su entorno y su ruta local.

Los campos `service_id`, `display_name` y `repository_path` de cada servicio son obligatorios y no pueden estar vacíos. También lo son `repository_id`, `environment` y `repository_path` de cada repositorio de configuración. Se pueden omitir campos opcionales sin valor.

`source_roots` y `bytecode_roots` son arreglos de rutas relativas a `repository_path` o rutas absolutas. Si se omite `source_roots`, se descubren módulos Java y, si no se encuentran, se usa `src/main/java`; si se omite `bytecode_roots`, se usa `target/classes`. Una lista explícita `[]` desactiva las raíces correspondientes y no equivale a omitir el campo. No se admiten `null` ni elementos vacíos en estos arreglos. Al guardar mediante el catálogo, las raíces dentro del repositorio se escriben como rutas relativas y se omiten valores opcionales predeterminados.

En Windows se admiten rutas nativas, por ejemplo `repository_path: 'C:\proyectos\Pedidos'`; usa comillas simples con barras invertidas en YAML. Las rutas relativas con `/` funcionan tanto en Windows como en Linux. Una ruta absoluta debe corresponder al sistema operativo donde se ejecuta el analizador.

Para verificar la carga y el guardado con rutas del sistema anfitrión, ejecuta `python -m pytest -q engine/tests/unit/test_catalog_paths.py` en Linux y en Windows. El caso específico de rutas nativas de Windows se omite en otros sistemas.

No guardes secretos, tokens ni contraseñas en el catálogo. Los archivos de configuración se leen en la ruta local seleccionada; el manifiesto registra referencia y hash, no sus valores.

## Cómo se asocia el YAML de config a un microservicio

Para cada entorno usa `config_files` si quieres declarar archivos concretos o `configuration_repository_id` si quieres buscarlos por nombre en una carpeta compartida. Las rutas de archivos dependen de la raíz del servicio. Las rutas de los repositorios dependen de la ubicación del catálogo. Puedes combinar ambos campos para completar una base local con valores específicos del entorno.

Para la búsqueda por nombre se compara el nombre normalizado del archivo con el ID, nombre visible y aliases del servicio. Se consideran los ficheros `.yml`, `.yaml` y `.properties` de la raíz. Se normalizan el prefijo de servicio configurado, los separadores y los sufijos del entorno y de arranque. Si el repositorio contiene varios archivos coincidentes, se cargan por nombre después de los archivos explícitos, evitando rutas repetidas. El último valor de cada propiedad prevalece. Una carpeta válida puede no aportar archivos si los nombres no coinciden. Revisa las fuentes del caso.

Consulta el [ejemplo de Productos y la tabla de campos](../README.md#cómo-configurar-microservicesyml).

## Resolución Feign

El análisis lee `@FeignClient` desde Java, luego intenta resolver el destino en este orden:

1. `feign_overrides` explícito del servicio/entorno, declarado como nombre/contextId → `service_id`.
2. Hostname de la URL referenciada por la anotación, comparado con IDs, nombres visibles y aliases del catálogo. Se admiten el prefijo de servicio configurado, el sufijo `-boot` y nombres de servicio Kubernetes; debe existir una coincidencia única (`configured_hostname`). Los gateways y dominios externos no se atribuyen por fragmentos de texto.
3. `name`/`value` de Feign expandido y comparado con IDs, nombres visibles y aliases del catálogo (`catalog_alias` o `environment_property`).

Si nombre y hostname apuntan a servicios distintos, o existen varios candidatos, no se elige uno por suposición. Un override manual conserva prioridad, pero se advierte si contradice el hostname. La URL y la propiedad efectiva se registran con el archivo de configuración que aportó el valor; esto confirma configuración local, no ejecución ni destino desplegado.

Si existe otra propiedad `rest.clients.<nombre>.config.url` que la anotación no referencia, se muestra en `configured_alternatives` con su archivo y candidatos de hostname. Su `usage_status: UNCONFIRMED` significa que no se ha demostrado que ese cliente la utilice; no reemplaza la URL efectiva ni confirma una relación.

Si no hay resolución verificable, el target queda `unresolved`. Los archivos seleccionados y la certeza se registran en evidencia/contexto.

## Java y entornos

Tree-sitter analiza fuentes sin compilarlas. SootUp CHA sólo se invoca si hay bytecode y classpath existentes configurados para el servicio/entorno. La configuración puede declarar directorios de clases y un `classpath_file` (por ejemplo, una salida generada previamente por Maven). El analyzer no ejecuta Maven/Gradle del microservicio.

Code-Graph-RAG permite elegir en la GUI el frontend Java `heuristic` (predeterminado) o `javac`. `javac` atribuye llamadas entre fuentes y sobrecargas usando el Compiler Tree API; compila sólo el helper de CGR, analiza sin el classpath del proyecto y no compila ni ejecuta el microservicio. Requiere un JDK funcional en `PATH`; si no está disponible, CGR degrada a `heuristic`. El modo elegido forma parte de la identidad del índice.
