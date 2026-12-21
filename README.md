# Video Generator · Fábrica de reels con Google ADK

Pasá de una idea a un **MP4 vertical de 10 a 20 segundos** con guion, escenas, audio y subtítulos. Podés trabajar desde el panel local, la terminal o con un agente como Codex. La demo funciona sin claves y sin gastar créditos de generación.

[Probar la demo](#probar-la-demo) · [Trabajar con Codex](#trabajar-con-codex) · [Producir con Gemini](#producir-con-gemini) · [Resolver problemas](#resolver-problemas)

![Tres escenas del piloto La heladera renunció, desde la salida de la heladera hasta el remate](docs/adk-youtube/placas/01-piloto.png)

*Piloto producido con Gemini. El [guion de ejemplo](examples/retro-domestico-storyboard.json) muestra cómo se describen los planos, las voces y los subtítulos. La demo local usa otra historia fija.*

## Probar la demo

Necesitás acceso al repo privado, [uv](https://docs.astral.sh/uv/), Python 3.12 y FFmpeg con `ffprobe`. En macOS con Homebrew podés instalar las herramientas con `brew install uv ffmpeg`. En Linux instalá también las fuentes DejaVu, por ejemplo `fonts-dejavu-core` en Debian o Ubuntu.

Desde una **copia limpia**, sin `.env` ni variables `FACTORY_*` heredadas, ejecutá los comandos en orden. Si ya tenés una instalación con credenciales, cloná en otra carpeta para probar.

```sh
git clone https://github.com/sebadere/video-generator.git
cd video-generator
uv sync --frozen
uv run factory init
uv run factory doctor
```

Comprobá que `mode` sea `demo` y que `ffmpeg` y `ffprobe` estén en `true`. Es normal que las integraciones externas aparezcan deshabilitadas. Después ejecutá lo siguiente.

```sh
uv run factory demo
uv run factory serve
```

1. **Buscá el MP4.** El primer comando imprime un JSON con `id`, `status`, `video` y `error`. Abrí la ruta de `video`, por ejemplo `data/runs/<id>/master-0.mp4`. En demo, **`published` indica una publicación simulada**. FFmpeg sí generó y comprobó el archivo.
2. **Abrí el [panel local](http://127.0.0.1:8765/)** y entrá en **Producción**. Podés reproducir la pieza, revisar sus controles y guardar comentarios. **Crear video** prueba la cola con el mismo material sintético, aunque cambies el tema.
3. **Seguí el [monitor de agentes](http://127.0.0.1:8765/live)**. Elegí **Simulación** para explorar el recorrido o **Actividad real** para ver eventos registrados por la aplicación. La ruta `/live` funciona también en demo.
4. Cerrá el servidor con `Ctrl+C`. Los archivos y la base SQLite quedan en `data/`. Para volver a entrar basta con `uv run factory serve`.

![Monitor local en modo simulación con agentes, estado de cada etapa y bitácora](docs/adk-youtube/capturas/01-simulacion-produccion.png)

## Trabajar con Codex

Abrí la carpeta `video-generator` como proyecto en Codex. Si ya usás la CLI de Codex, también podés ejecutar `codex` desde la raíz. El archivo [AGENTS.md](AGENTS.md) reúne las instrucciones de trabajo del repo. Si usás otro agente, pedile que lo lea primero.

**Codex opera el proyecto** desde la terminal y puede editar archivos, preparar guiones y comprobar resultados. **Los agentes de Google ADK** forman parte de la aplicación y se encargan del guion, la revisión y la crítica. Podés ejecutar la fábrica sin Codex. Para generar imágenes y clips con Gemini necesitás configurar el proveedor por separado.

### Prompts para copiar

**Probar la instalación**

> Leé AGENTS.md y ejecutá la demo en una copia limpia y aislada. Verificá con ffprobe la resolución, la duración y las pistas de audio y video. Dejá el panel abierto en un puerto local libre y pasame el enlace y la ruta del MP4. No uses servicios externos de generación ni publiques.

**Pasar de una idea a un guion sin gastar créditos de video**

> Escribí un reel de 15 segundos sobre un ascensor que pide vacaciones. Usá tres escenas de cinco segundos, humor rioplatense y un remate que se entienda sin voz. Tomá examples/retro-domestico-storyboard.json como guía. Guardá una versión nueva en data/borradores/ascensor.json, validala con Storyboard y mostrame una tabla con tiempo, imagen, diálogo y subtítulos. Frená antes de generar clips.

**Revisar un corte sin modificar el original**

> Revisá el MP4 que te indico. Compará la duración con el guion, verificá las pistas con ffprobe y revisá cortes, continuidad, subtítulos y si se escucha el remate completo. Entregame observaciones con tiempos y aclarame qué pudiste ver o escuchar. No cambies archivos ni vuelvas a generar escenas.

**Preparar una producción real en dos pasos**

> Revisá la configuración con factory doctor sin mostrar claves. Quiero una sola pieza sobre el ascensor, con un límite de USD 4 por candidato y publicación desactivada. Comprobá el modo, la cola pendiente, el estilo y los límites. Mostrame el comando y esperá mi aprobación antes de encolar o gastar.

> Con el plan aprobado, encolá una sola pieza y seguí ese mismo ID hasta que termine o se bloquee. Informá estado, costo registrado, reservas pendientes y ubicación del master si existe. No actives el calendario ni publiques en redes.

El segundo mensaje autoriza una generación real. Usalo solo después de revisar el plan. Si el proveedor devuelve un resultado incierto, conservá el ID para investigar antes de pedir otro intento.

### Validar un guion sin generar video

Este ejemplo se puede ejecutar desde la raíz después de `uv sync --frozen`. Cambiá la ruta para validar un borrador de Codex.

```sh
uv run python - <<'PY'
from pathlib import Path
from video_factory.contracts import Storyboard

path = Path("examples/retro-domestico-storyboard.json")
board = Storyboard.model_validate_json(path.read_bytes())
print(board.brief.title, len(board.scenes), board.output_duration_seconds)
PY
```

El ejemplo imprime `La heladera renunció 3 15`. El contrato admite de una a cinco escenas numeradas desde cero. Con `edit_shots` podés recortar y reordenar planos y definir subtítulos por intervalo. [Ver los contratos](src/video_factory/contracts.py).

**Validar el JSON solo comprueba la estructura y los tiempos.** `factory create --topic` recibe una idea y el director genera su propio guion. La CLI actual no importa ese JSON como guion definitivo.

## Producir con Gemini

| | Demo local | Producción con `FACTORY_MODE=live` |
|---|---|---|
| Guion y escenas | Ejemplo fijo | Gemini y el perfil editorial elegido |
| Montaje | FFmpeg local | FFmpeg local |
| Base y procesamiento | SQLite con worker integrado en `serve` | PostgreSQL y worker separado |
| Costo de generación | Cero | Según el proveedor y los límites configurados |
| Publicación | Simulada | Instagram, solo si se configura y habilita |

### Primera pieza desde el panel o la terminal

1. Cerrá el servidor de la demo si usa el puerto 8765. Con Docker Compose disponible, creá la configuración con `cp -n .env.example .env`. Si ya existe, conservá el archivo y revisá los valores localmente.
2. Elegí una contraseña propia para `POSTGRES_PASSWORD` antes de crear la base. Completá `FACTORY_GEMINI_API_KEY` y `FACTORY_ADMIN_TOKEN` en `.env`. No pegues credenciales en el chat. Para esta primera pieza dejá estos valores.

   ```dotenv
   FACTORY_MODE=live
   FACTORY_AUTOMATION_ENABLED=false
   FACTORY_PUBLISHING_ENABLED=false
   FACTORY_INSTAGRAM_DISCOVERY_ENABLED=false
   FACTORY_CANDIDATE_BUDGET=4
   FACTORY_MONTHLY_BUDGET=150
   FACTORY_STYLE_PROFILE_PATH=config/styles/retro-domestico.json
   ```

3. En una instalación nueva, iniciá la base y el panel. Compose configura la conexión a PostgreSQL dentro de los contenedores. `doctor --remote` consulta los modelos y accesos configurados. No comprueba saldo ni garantiza que una generación vaya a completarse.

   ```sh
   docker compose up --build -d api
   docker compose exec api factory doctor --remote
   ```

4. Verificá el modo, los modelos disponibles y la cola en el [panel](http://127.0.0.1:8765/). **El worker puede procesar trabajos pendientes y consumir créditos incluso con el calendario desactivado.** Cuando estés listo, arrancalo y elegí **Crear video** en el panel o ejecutá el segundo comando una vez. Usá una sola de las dos vías para evitar duplicados.

   ```sh
   docker compose up --build -d worker
   docker compose exec api factory create --topic "Un ascensor de oficina pide vacaciones"
   ```

5. Seguí el ID en **Producción**. `ready` indica que pasó los controles. Reproducí el master completo antes de compartirlo. En Compose, `/app/data/` corresponde a `./data/` en tu equipo. Para detener los servicios conservando los datos usá `docker compose stop`.

Para ejecutar Python en tu equipo con PostgreSQL en Docker, seguí la [guía de operación](docs/operations.md). Los comandos `uv run factory …` leen el entorno del equipo. Si usás Compose, usá `docker compose exec api factory …` para trabajar sobre la misma base que el panel.

### Estilo, tandas y publicación

- **Estilo.** Sin perfil, la fábrica usa Cactino y Cubo. Podés partir de [Retro doméstico](config/styles/retro-domestico.json) o [CABA](config/styles/retro-caba-30.json). Cada trabajo guarda una copia del perfil al empezar. [Cómo editar estilos y planos](docs/estilos.md).
- **Tandas.** El [manifiesto de ejemplo](examples/caba-30-batch-20.json) tiene 20 piezas. El [ejecutor de lotes](docs/editorial-batches.md) permite preparar, producir de a una y retomar el mismo lote. Los lotes quedan fuera de la publicación automática. La [galería local](docs/feedback.md) guarda feedback por versión.
- **Instagram.** Requiere cuenta profesional, permisos de Meta y almacenamiento R2. `FACTORY_PUBLISHING_ENABLED` habilita la publicación programada de piezas aprobadas. `FACTORY_AUTOMATION_ENABLED` controla la investigación y creación periódicas. Son independientes. TikTok todavía no admite publicación.
- **Medición.** Las observaciones se programan a 1, 6, 24, 72 y 168 horas. La [metodología](docs/measurement.md) describe cómo se comparan aperturas y se tratan los datos faltantes.

## Resolver problemas

| Síntoma | Qué revisar |
|---|---|
| El puerto 8765 está ocupado | En modo local usá `uv run factory serve --port 8767` y abrí `http://127.0.0.1:8767/`. |
| La demo falla al montar | Comprobá `ffmpeg`, `ffprobe` y la [fuente local](src/video_factory/media.py). En Linux instalá DejaVu Sans Bold y Mono Bold. |
| El panel pide un token | Usá el valor local de `FACTORY_ADMIN_TOKEN`. No lo compartas ni expongas el panel en Internet. |
| Docker muestra `all predefined address pools have been fully subnetted` | [Asigná una subred libre al proyecto](docs/operations.md#docker-sin-redes-disponibles). |
| Una pieza queda en `queued` | Revisá si hay una pausa. En Compose verificá `docker compose ps` y `docker compose logs --tail=50 worker`. |
| Aparece `blocked` o un error de cuota | Conservá el ID y revisá los intentos y reservas. Consultá la [recuperación de lotes](docs/editorial-batches.md) antes de reintentar. |

## Desarrollo

El [grafo ADK](src/video_factory/workflow.py) coordina los [agentes](src/video_factory/agents.py). La [base](src/video_factory/db.py) guarda avances y reservas. El [montador](src/video_factory/media.py) produce H.264/AAC en 720 × 1280. El [servicio](src/video_factory/service.py) procesa la cola y gestiona publicación y métricas. Para explorar el diagrama, abrí [arquitectura-agentes.html](docs/arquitectura-agentes.html) localmente en el navegador.

```sh
uv run pytest -q
uv run ruff check src tests scripts
# Comprobaciones adicionales con Node.js y Docker Compose
for file in src/video_factory/static/*.js; do node --check "$file" || exit 1; done
docker compose config --quiet
```

Las pruebas locales usan dobles de los proveedores. `factory evaluate` ejecuta el revisor real en modo live y consume presupuesto. Los secretos, las bases, los videos y las bitácoras locales de producción quedan fuera del repositorio.
