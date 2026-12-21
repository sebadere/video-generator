# Operación local de la fábrica

Este procedimiento corresponde a los comandos y adaptadores implementados. La aplicación funciona sin servicios externos en `demo`; el modo `live` requiere PostgreSQL y las cuentas configuradas. No hay un asistente OAuth integrado: el alta de las cuentas y la obtención de credenciales se hacen en las consolas oficiales.

## 1. Primera ejecución sin consumir créditos

Desde la raíz del repositorio, con `uv`, Python 3.12 y FFmpeg disponibles:

```sh
uv sync --frozen
uv run factory init
uv run factory doctor
uv run factory demo
uv run factory serve
```

En una copia limpia la demo usa los valores predeterminados. Si ya existe un `.env` de producción, usá otra copia del repo para esta prueba. En macOS, FFmpeg puede instalarse con `brew install ffmpeg`. `doctor` comprueba que `ffmpeg` y `ffprobe` estén en el PATH.

Abrí [el panel local](http://127.0.0.1:8765). En el modo predeterminado, la base SQLite y los archivos viven dentro de `data/`. `factory demo` crea un MP4 real, con una pieza sintética de demostración, evaluación creativa simulada y confirmación de publicación simulada. No llama a Gemini ni envía contenido a una red social. Los controles técnicos de FFmpeg sí se ejecutan.

Con SQLite en modo demo, `factory serve` incluye el ciclo de trabajo local. No hace falta ejecutar otro worker. El botón **Crear video** encola una pieza y el panel actualiza su recorrido. El contenido visual del demo es fijo; no representa la calidad creativa de los modelos ni una generación libre del tema escrito.

Las referencias se pueden cargar desde el panel o mediante:

```sh
uv run factory import-reference /ruta/al/video.mp4 https://ejemplo.com/origen nombre-del-creador
uv run factory analyze
```

El comando de importación está pensado para archivos propios o habilitados para el análisis: copia el archivo a `data/references`, registra su origen y lo deduplica por contenido. En el panel se requiere una URL de origen, incluso si también se proporciona un archivo local. El archivo tiene que estar dentro del directorio de referencias y debe marcarse la disponibilidad para el análisis previsto. Se admiten MP4, MOV, WebM, PNG, JPG, JPEG y WebP desde el comando de importación.

## 2. Configurar servicios externos

Si todavía no tenés un archivo de configuración, ejecutá `cp -n .env.example .env` en la raíz. Editá `.env` localmente. No pegues claves en chats, capturas, issues ni archivos versionados. `.env` y `data/` están excluidos de Git. Los valores se leen al arrancar cada proceso; reiniciá API y worker después de cambiarlos.

### Gemini API y créditos

1. Elegí el proyecto correcto en Google AI Studio y verificá saldo, vencimiento y facturación habilitada para los modelos de video.
2. Creá una clave para ese proyecto y guardala como `FACTORY_GEMINI_API_KEY`.
3. Conservá inicialmente los cuatro modelos de `.env.example`.
4. Ejecutá `uv run factory doctor --remote` con la configuración de base de datos operativa.

`--remote` realiza consultas de lectura: lista los modelos accesibles y consulta la cuenta/cuota de Instagram si hay token. **No consulta el saldo de créditos, no genera video y no demuestra que todos los parámetros de generación estén habilitados para la cuenta.** Un resultado `false` para un modelo impide dar por lista esa capacidad. No reemplaces el modelo por otro nombre sin comprobar compatibilidad y costos reservados en el código.

Los créditos de una suscripción de Flow no se transfieren por el hecho de configurar esta clave. La fuente de verdad del saldo y los cargos es la [facturación de Gemini API](https://aistudio.google.com/docs/billing). La aplicación conserva su propio registro económico para limitar sus operaciones; no reemplaza la factura del proveedor.

### Instagram profesional y Unified Login

El adaptador usa `graph.facebook.com`, con la versión configurada en `FACTORY_INSTAGRAM_API_VERSION`. Está preparado para **Unified Login**, no para intercambiar libremente tokens de otros flujos de Instagram.

1. Prepará una cuenta de Instagram profesional, un business portfolio y una app de Meta propia.
2. Configurá Facebook Login for Business / Unified Login en la consola de Meta. Seleccioná los activos y permisos de lectura de cuenta, publicación e insights pertinentes a la integración.
3. Completá el flujo oficial y obtené un **Business Integration System User Access Token** asociado al portfolio y a la cuenta. Conservá también en tu registro operativo el business ID, el `config_id` y su vencimiento.
4. Guardá el ID numérico de la cuenta como `FACTORY_INSTAGRAM_ACCOUNT_ID` y el token como `FACTORY_INSTAGRAM_TOKEN`.
5. Verificá la configuración con `doctor --remote`. La consulta devuelve información de la cuenta y su cuota de publicación; tener variables cargadas en el panel no equivale a permisos verificados.

Unified Login requiere business portfolio y no requiere vincular una Facebook Page. Los detalles de permisos, Standard/Advanced Access y App Review dependen de los activos que gestione la app: seguí el [overview oficial](https://developers.facebook.com/documentation/instagram-platform/overview) y la [guía de autenticación](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/authentication). La aplicación no renueva tokens automáticamente; cuando expiren o se revoquen, actualizá la credencial y reiniciá ambos procesos.

Para descubrimiento por hashtags, solicitá **Instagram Public Content Access** y, cuando esté habilitado, configurá:

```dotenv
FACTORY_INSTAGRAM_DISCOVERY_ENABLED=true
FACTORY_HASHTAGS=["humorabsurdo","videosia","surrealhumor"]
```

La lista admite entre uno y diez hashtags, sin `#` ni espacios. El adaptador consulta resultados populares y recientes, con hasta 100 candidatos por ejecución. No rota automáticamente una lista ilimitada de hashtags.

```sh
uv run factory discover
uv run factory analyze
```

`discover` almacena referencias, metadatos y el enlace de archivo cuando la API lo ofrece. `analyze` procesa hasta el límite diario pendiente, cinco por defecto. La cobertura solo pasa a video o imagen después de obtener y validar el archivo. Hashtag Search no proporciona el nombre del creador en este adaptador: para comprobar el objetivo inicial de cinco creadores, complementá con referencias curadas que sí lo identifiquen. Una referencia sin archivo no permite inferir movimiento o audio.

### R2 para entregar los videos finales

1. Creá un bucket privado de Cloudflare R2.
2. Creá credenciales S3 con lectura y escritura de objetos limitadas a ese bucket.
3. Cargá `FACTORY_R2_ENDPOINT`, `FACTORY_R2_ACCESS_KEY`, `FACTORY_R2_SECRET_KEY` y `FACTORY_R2_BUCKET`.

El endpoint tiene la forma `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`. Usá el endpoint correspondiente si el bucket tiene una jurisdicción específica. La [documentación de credenciales R2](https://developers.cloudflare.com/r2/api/tokens/) explica cómo obtener Access Key ID y Secret Access Key.

No es necesario hacer público todo el bucket. La aplicación sube el master y genera un enlace firmado de lectura que dura **seis horas**. Meta necesita poder descargarlo para preparar la publicación. `doctor` comprueba si están presentes las variables de R2, pero no prueba una subida real ni la accesibilidad del enlace desde Meta.

No hay limpieza automática de objetos R2 ni de los renders locales en esta versión. Controlá su tamaño y conservá los masters y el registro asociado antes de eliminar archivos de trabajo.

## 3. Ejecutar con PostgreSQL

### Todos los servicios en Docker Compose

Esta es la forma más directa de mantener API, worker y PostgreSQL juntos en la Mac. Docker debe estar en ejecución.

1. Configurá `.env`, reemplazá `POSTGRES_PASSWORD=local-dev-only` por una contraseña propia y dejá ambas automatizaciones desactivadas para la comprobación inicial.
2. Para usar proveedores reales, establecé `FACTORY_MODE=live`.
3. Iniciá los servicios:

```sh
docker compose up --build -d
docker compose ps
docker compose exec api factory doctor --remote
docker compose logs --tail=100 worker
```

Compose inicia PostgreSQL, aplica el esquema inicial y arranca API y worker. Sobrescribe `FACTORY_DATABASE_URL` con la conexión interna al servicio `db`, y `FACTORY_DATA_DIR` con `/app/data`. La carpeta `./data` del host queda montada allí. El panel se expone solo en `127.0.0.1:8765`; PostgreSQL, en `127.0.0.1:55432`.

Con PostgreSQL, el panel **no incluye el worker**. El servicio `worker` es necesario para procesar la cola y el calendario. Procrastinate ejecuta el ciclo periódico cada minuto con una única concurrencia y un lock compartido.

### API y worker nativos; PostgreSQL en Docker

Si preferís ejecutar Python directamente en tu Mac:

```sh
docker compose up -d db
```

Configurá en `.env` una conexión al puerto del host, usando la misma contraseña de `POSTGRES_PASSWORD`:

```dotenv
FACTORY_MODE=live
FACTORY_DATABASE_URL=postgresql+psycopg://factory:REEMPLAZAR_PASSWORD@127.0.0.1:55432/factory
FACTORY_DATA_DIR=data
```

Si la contraseña contiene caracteres reservados para URL, codificalos en la conexión. No incluyas una contraseña real en comandos que vayas a compartir.

```sh
uv run factory init
uv run factory doctor --remote
uv run factory serve
```

En otra terminal:

```sh
uv run factory worker
```

El modo `live` rechaza SQLite. No mantengas al mismo tiempo el worker nativo y el de Compose para la misma instalación. Los demos y la operación real se distinguen por modo en el registro; los archivos demo no se convierten automáticamente en publicaciones reales al cambiar de modo.

## 4. Publicación, calendario y presupuesto

Hay dos interruptores independientes:

| Variable | Qué habilita |
|---|---|
| `FACTORY_AUTOMATION_ENABLED=true` | Investigación diaria y creación automática de candidatos de lunes a viernes, hasta la meta mensual. |
| `FACTORY_PUBLISHING_ENABLED=true` | Publicación en Instagram de piezas aprobadas, dentro del horario y límite diario. |

Con ambos en `false`, se pueden encolar piezas manualmente desde el panel o con `factory create`; en modo `live` esas piezas consumen presupuesto al procesarse. Desactivar la programación autónoma no desactiva el worker ni las generaciones solicitadas manualmente.

Para una primera prueba real, mantené publicación y programación desactivadas y encolá una pieza:

```sh
uv run factory create --topic "Un objeto cotidiano intenta tomarse vacaciones"
```

Revisá el master, los controles y los costos. Cuando las integraciones estén listas, activá los interruptores deseados en `.env` y reiniciá los procesos. En Compose:

```sh
docker compose up -d --force-recreate api worker
```

El calendario usa `FACTORY_TIMEZONE`, inicialmente Argentina. Por defecto publica a partir de las 19:00, de lunes a viernes. El ciclo procesa la pieza aprobada más antigua y limita los intentos a una publicación por cuenta y día. La creación autónoma busca 20 originales mensuales; la calidad y el presupuesto pueden reducir el resultado final.

Los valores iniciales son USD 150 mensuales, USD 4 por candidato y USD 5 de provisión para almacenamiento. Se reserva costo antes de llamadas de IA y se conservan los intentos fallidos o inciertos. Cuando el proveedor no entrega un costo calculable, se registra una **cota conservadora**, no una medición exacta de su factura. El corte mensual del registro de costos usa UTC; el calendario editorial usa la zona configurada.

La provisión de almacenamiento reduce el disponible, pero no mide cargos de R2. Los límites tampoco incluyen cargos ajenos a esta aplicación, impuestos ni cambios de precio no incorporados al código. Revisá la facturación de los servicios y las cotas de costo antes de cambiar modelos.

### Cómo se aplica el aprendizaje

El ciclo actualiza las hipótesis de formato a partir de referencias analizadas y las incorpora al contexto de las siguientes piezas. Los recuentos describen el corpus recolectado: no representan el feed completo ni una predicción de viralidad.

Cuando los primeros 20 originales tienen observaciones válidas de siete días, se congela su referencia por plataforma, cuenta y definición de métrica. Las etiquetas posteriores de alto rendimiento usan esa copia fija. Los siguientes 40 originales forman el experimento de aperturas A/B. Si la mejora y todos sus controles se cumplen para una única cuenta real, el sistema adopta B desde la pieza 61; si no, conserva la mezcla equilibrada. La promoción no cambia los límites de calidad, política ni presupuesto.

En **Resultados**, las hipótesis muestran sus recuentos y evidencia, junto con recomendaciones e incertidumbre. El cambio de seguidores en siete días corresponde a la cuenta completa, sin atribución a un video. Los datos simulados no habilitan promoción de una estrategia real.

### Pausa y suspensión de la Mac

```sh
uv run factory pause
uv run factory resume
```

Con Compose, los equivalentes son `docker compose exec api factory pause` y `docker compose exec api factory resume`. El botón del panel utiliza el mismo estado persistente.

La pausa detiene nuevas generaciones y publicaciones; la recolección de métricas continúa. Una petición ya enviada a un proveedor puede terminar y cobrar aunque se pause después. Para detener todos los procesos de Compose, usá `docker compose stop api worker`.

La Mac suspendida, apagada o sin Internet no produce ni recoge métricas. Al volver, se procesa el trabajo pendiente disponible sin publicar todas las piezas atrasadas de golpe. Las lecturas tardías guardan la hora real: no reconstruyen retrospectivamente la métrica de siete días. Si quedan fuera de ±12 horas de esa ventana, no cuentan para la comparación principal.

## 5. Fallos y recuperación

| Situación | Acción |
|---|---|
| Falta un modelo, token o permiso | Corregir configuración; ejecutar `doctor --remote`; reiniciar API y worker. |
| Presupuesto agotado | Revisar consumido, reservado y provisión. Las métricas continúan; no borrar reservas para forzar nuevas llamadas. |
| Pieza `blocked` o `failed` | Leer su recorrido y causa. El reintento disponible conserva límites y revisiones; no reinicia el presupuesto del candidato. |
| Pieza `rejected` | Terminó sin aprobar dentro de sus límites. No se publica ni ofrece reintento ilimitado. |
| Operación `unknown` | Conservar su ID, estado y reserva. Comprobar el resultado existente antes de repetir cualquier envío. |
| Contenedor de Instagram pendiente | Esperar su procesamiento; el ciclo vuelve a consultar antes de publicar. |

Una operación de Gemini con ID persistido puede recuperarse consultando esa interacción. Si el envío perdió la respuesta y no hay un ID recuperable, el sistema bloquea la repetición automática. Las operaciones de texto con resultado incierto también se bloquean para evitar gastar otra vez sin conocer el primer resultado.

En Instagram, un contenedor `PUBLISHED` confirma que ya hubo publicación, pero no entrega por sí solo un ID de media confiable para asociarla. El ciclo registra la reconciliación de lectura y mantiene el bloqueo si no puede resolver la identidad. **No hay un comando de resolución manual de `unknown` en esta versión.** Requiere investigar el proveedor y corregir el registro con evidencia; crear otra pieza o pulsar reintentar no es un mecanismo de reconciliación.

La aplicación usa IDs de operaciones y checkpoints para continuar después de una interrupción. No edites esos IDs, los contadores de revisiones ni el registro económico durante un reintento. Si un trabajo sigue detenido tras reiniciar, revisá la causa persistida y los logs del worker antes de actuar.

## 6. Acceso al panel y copias de seguridad

El panel está pensado para `localhost`. Configurá `FACTORY_ADMIN_TOKEN` si querés proteger también las lecturas y acciones de su API. Ingresá ese token en **Configuración**: se conserva únicamente en `sessionStorage`, no en la URL. Es un token del panel, distinto de las claves de Google, Meta o R2.

No expongas esta instalación directamente a Internet: no implementa cuentas multiusuario ni inicio de sesión público. Compose publica sus puertos solo en loopback.

Guardá juntos el registro de base de datos y los archivos de `data/`: la base contiene las reservas, operaciones externas y relaciones que impiden repetir publicaciones. Para una copia consistente:

1. Pausá la fábrica y esperá a que no haya una operación activa.
2. Detené API y worker, conservando PostgreSQL en ejecución.
3. Hacé un `pg_dump` y una copia de los archivos locales. Usá nombres de respaldo distintos para conservar versiones.

Ejemplo para Compose, una vez detenidos API y worker:

```sh
docker compose exec -T db pg_dump -U factory -d factory -Fc > data/backups/factory-01.dump
tar --exclude='data/backups' -czf data/backups/artifacts-01.tar.gz data
```

Con SQLite, cerrá todos los procesos antes de respaldar `data/`, incluyendo la base y cualquier archivo WAL existente. El directorio `data/backups` se crea al inicializar la aplicación, pero **no hay backups programados automáticamente**.

Respaldá `.env` por separado en un almacén cifrado o gestor de secretos. No lo incorpores al repositorio ni a un archivo de respaldo que se comparta. Conservá también la configuración externa de las apps y el vencimiento de tokens. R2 necesita su propia política de conservación; una copia local no duplica automáticamente sus objetos remotos.

Probá la restauración en una base y carpeta nuevas, con publicación desactivada. No vuelvas a publicar desde un respaldo antiguo sin reconciliar las operaciones que pudieron completarse después de esa copia. Evitá `docker compose down -v` durante mantenimiento: elimina el volumen persistente de PostgreSQL.

## 7. Verificación y estado de TikTok

Las comprobaciones locales no requieren credenciales:

```sh
uv run pytest
uv run ruff check .
node --check src/video_factory/static/app.js
```

Las pruebas cubren presupuesto, recuperación, contratos, calidad, métricas, adaptadores con respuestas simuladas y límites HTTP. El demo añade un montaje real con FFmpeg. Estos resultados no sustituyen una prueba real de la cuenta de Instagram, los permisos de descubrimiento, R2 y los modelos habilitados en tu proyecto.

**TikTok todavía no publica desde esta versión.** Hay un adaptador de lectura de métricas de Organic Accounts, condicionado a acceso aprobado, pero no está conectado al calendario de publicaciones/medición. `FACTORY_TIKTOK_ENABLED=true` no habilita publicaciones. Quedan pendientes verificar el contrato de publicación para la app aprobada, la propiedad de la URL de origen, las unidades de algunas métricas y conectar ese adaptador al ciclo completo. No hay fallback a Direct Post de consumidores, scraping ni automatización del navegador. Instagram puede operar de forma independiente.

## Docker sin redes disponibles

Si el arranque falla con `all predefined address pools have been fully subnetted`, podés asignar una subred solo a este proyecto. Primero revisá las redes de Docker y las rutas de tu equipo o VPN. Evitá borrar redes de otros proyectos.

```sh
docker network inspect $(docker network ls -q) --format '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'
```

En una instalación nueva, agregá la siguiente sección a `compose.override.yaml` en la raíz. Reemplazá el ejemplo por una subred privada disponible en tu equipo. El archivo es local y Git lo ignora.

```yaml
networks:
  default:
    ipam:
      config:
        - subnet: 10.239.88.64/27
```

Validá con `docker compose config --quiet` y retomá el paso de arranque. Si ya existe una red para el proyecto, revisá primero los procesos conectados antes de modificarla.
