# Fase 9 · Comprobaciones para Git y piloto autorizado

El árbol de desarrollo y el conjunto propuesto para publicar se revisan por separado. No publiques la carpeta de trabajo, la instalación de Python, una copia recursiva ni un comprimido generado directamente desde el proyecto. Trabaja con una copia mínima en un directorio nuevo y vacío, en el equipo autorizado. El conjunto admitido es el listado de [rutas públicas propuestas](../tools/public-files.txt). Esta lista necesita revisión humana. Modificarla por sí solo no autoriza un archivo.

## Revisión antes de crear el repositorio

Desde la raíz, con Python 3.11 o posterior y Git disponibles:

```bash
python3 tools/review_release.py --candidate
```

El programa simula una primera incorporación aplicando las reglas de exclusión con una base Git temporal. Contrasta las rutas con la lista exacta y lee los archivos admitidos. Bloquea enlaces, binarios, archivos de más de 1 MB y varias señales de secretos, datos personales, infraestructura y escenarios incrustados. Muestra categoría y línea para rutas ya admitidas. Las rutas ajenas a la lista se identifican por una huella corta. La simulación no comprueba el índice ni la historia y no crea un repositorio en el proyecto.

1. Revisa los archivos admitidos uno a uno, incluidos pruebas, fuentes Java auxiliares, diagramas, plantillas, instrucciones de agentes y este control. Inspecciona especialmente identificadores de negocio, dominios, rutas, consultas, metadata, claves YAML y trazas. Verifica que las fuentes y ejemplos sean propios o estén expresamente habilitados para distribución.
2. Si necesitas incluir un archivo nuevo, revisa el contenido y cambia la lista y las reglas por separado. Nunca regeneres la lista a partir de lo que aparezca en el directorio.
3. Conserva **fuera** los repositorios analizados y sus configuraciones activas, datos de observabilidad, mensajes, archivos HAR, evidencias, salidas, índices, conocimiento derivado, copias de seguridad, adaptadores de escenarios, escenarios de laboratorio y sus pruebas. Los ejemplos genéricos de modelado y las pruebas portables están enumerados. El analizador estático y la GUI funcionan sin el piloto local.
4. Comprueba los derechos de publicación del motor, los recursos de terceros y las dependencias. Una organización y un repositorio privados requieren la misma autorización de contenido.

## Revisión con Git disponible

En el repositorio real, antes de publicar, verifica el destino, su visibilidad, el índice y las referencias a entregar. Revisa en privado los mensajes, los autores, las etiquetas y las ramas. Ejecuta el comprobador desde una copia **de confianza**, pues también es código modificable.

```bash
git status --short --ignored
git diff --cached --stat
git diff --cached --check
git log --all --oneline
python3 tools/review_release.py
```

El modo normal examina los objetos preparados, las rutas de los árboles históricos y los mensajes de los commits locales alcanzables por referencias y reflogs. Falla ante un repositorio ausente, superficial o incompleto, archivos fuera de la lista, enlaces, cambios pendientes o alertas de contenido. Un archivo ya incorporado al índice sigue siendo visible aunque después se ignore. Código de salida 0 significa que pasaron las reglas automáticas. El 1 indica hallazgos y el 2, una comprobación incompleta. Ejecuta los dos modos antes de cada entrega.

Si aparece una credencial, detén la entrega y gestiona su revocación y rotación con el responsable. Si el problema está en la historia, detente y acuerda la remediación autorizada. La herramienta no borra, reescribe, confirma ni publica. La revisión por patrones puede omitir secretos, datos fragmentados, cuerpos cifrados o textos de dominio. Revisa por separado metadatos de autores, objetos no alcanzables, referencias remotas, anotaciones de etiquetas, LFS, artefactos, forks y configuración de integraciones. Activa las protecciones de secretos y de ramas disponibles en la organización.

## Prueba del candidato sin el laboratorio

En una carpeta aislada con los archivos admitidos y dependencias ya instaladas, apunta al código de esa copia. Desde Linux y con sesión gráfica:

```bash
export PYTHONPATH="$PWD/engine/src"
python -m pytest -q -rs
python -m as_is_analyzer.cli --help
```

Usa únicamente entradas inventadas. Comprueba que las tres entradas permiten generar borradores y que el resultado definitivo requiere decisión humana. Verifica que la CLI no ofrezca selectores del piloto. Un perfil de prueba local puede instalar módulos y datos adicionales. No empaquetes el directorio completo mediante setuptools ni adjuntes el entorno virtual al repositorio.

## Piloto en un entorno autorizado

- Antes de abrir datos, documenta propietario, alcance, equipos permitidos, clasificación, retención, repositorios y autorización para el uso de IA. Si falta autorización, limita el ensayo a datos sintéticos.
- Crea el proyecto de trabajo fuera del repositorio en la ubicación corporativa aprobada. Usa un catálogo mínimo, con acceso de lectura al alcance acordado. Deja desactivada la retención de valores de cuerpos. Los archivos de entrada, SQL, IDs, rutas y resultados todavía pueden identificar a personas o sistemas.
- Ejecuta primero el analizador local. Comprueba las fuentes, los límites externos, las parejas de mensajes, las llamadas sin pruebas de recepción y las ramas inferidas. Si hay restricciones para el chat, realiza toda la revisión localmente. Compartir un paquete requiere inspección de su contenido y permiso para el destino concreto.
- Compara el provisional con la evidencia y la validación funcional de la persona responsable. La aprobación requiere una decisión explícita. Conserva el informe, las correcciones y los resultados exclusivamente en el almacenamiento autorizado. Comunica únicamente métricas agregadas permitidas y registra los límites de la prueba.
- Antes de cualquier publicación, revisa otra vez el árbol y el historial, confirma el permiso de reutilización y documenta la autorización del destino. Las pruebas locales no certifican un despliegue empresarial.
