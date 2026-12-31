# Repositorios y entornos del proyecto

## Alta y selección

1. Crea una carpeta externa o abre una existente. Elige **Crear o abrir YAML** para editar `config/microservices.yml`. Una plantilla nueva incluye un microservicio de pedidos y dos entornos de ejemplo.
2. Completa el [catálogo](../config/microservices.example.yaml) con rutas de tu equipo. Puedes conservar los clones en otras ubicaciones. Las rutas relativas de los repositorios se interpretan desde la carpeta del YAML.
3. Usa **Validar y abrir proyecto**. La GUI comprueba los identificadores, las relaciones entre entornos, las carpetas de código y configuración, los ficheros declarados y el classpath indicado.
4. En **Repositorios**, despliega el servicio y selecciona el entorno para ver sus rutas. Tras editar el archivo pulsa **Recargar YAML**. El análisis se bloquea si el catálogo cambió desde la última carga.

## Cómo se selecciona la configuración

En `configuration_repositories` registra el identificador, el entorno y la ruta local de cada repositorio de configuración. Asocia cada bloque `services[].environments.<entorno>` con su `configuration_repository_id`. Dos servicios pueden compartir el mismo repositorio del mismo entorno. Un servicio también puede usar archivos propios mediante `config_files`. Las rutas de estos archivos se resuelven desde el servicio. Las entradas específicas de perfiles, classpath y Feign siguen las [reglas del catálogo](02-entradas-y-catalogo.md).

Ejemplo: si el endpoint de pedidos llama a almacén en UAT, revisa la configuración de UAT para cada servicio. El catálogo comprueba que las referencias correspondan al ambiente elegido. Para proyectos con varios módulos puedes declarar varias raíces de fuentes y bytecode. La versión Java documenta el servicio. El JDK de ejecución procede del entorno local.

## Control de versiones

La pestaña sólo lee el YAML y consulta las rutas locales. La selección de ramas, las descargas y las actualizaciones se realizan por separado. Se admite una carpeta de código sin `.git`. Los catálogos anteriores que contienen `target_branch` se leen ignorando ese campo. La GUI conserva el YAML del usuario durante la lectura y la recarga.
