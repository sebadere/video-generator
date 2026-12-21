# Personalizar el estilo y el montaje

El perfil define personajes, tratamiento visual, instrucciones de dirección y criterios que usará el crítico. Para probar otra estética, partí de [Retro doméstico](../config/styles/retro-domestico.json) o de [CABA](../config/styles/retro-caba-30.json). El [ejemplo de tres escenas](retro-domestico.md) muestra cómo se traducen esas decisiones a un guion.

## Crear un perfil

1. Copiá un JSON a `config/styles/mi-estilo.json`. Cambiá `style_id`, `name` y `version`. Usá un identificador en minúsculas con letras, números, guiones o guiones bajos.
2. Describí los personajes en `original_characters` y su ficha visual en `character_reference_prompt`. Si cambiás los personajes, quitá el campo opcional `character_reference_sha256` heredado. Cuando existe, el sistema comprueba la imagen correspondiente en `src/video_factory/character_references/`. Generar una referencia nueva en live puede consumir créditos.
3. Especificá cómo dirigir y evaluar la escena en `direction` y `quality_checks`. Separá lo observado en referencias de las decisiones creativas en `evidence_notes`.
4. Validá el perfil y la imagen, si corresponde, sin acceder a proveedores.

```sh
uv run python - <<'PY'
from pathlib import Path
from video_factory.contracts import StyleProfile
from video_factory.style import character_reference

profile = StyleProfile.model_validate_json(Path("config/styles/mi-estilo.json").read_bytes())
character_reference(profile)
print(profile.style_id, profile.version)
PY
```

Seleccioná el archivo en `.env` con `FACTORY_STYLE_PROFILE_PATH=config/styles/mi-estilo.json`. Reiniciá los procesos. Compose incluye `config/` en la imagen, así que reconstruí API y worker si cambiaste esos archivos. Antes de arrancar el worker revisá la cola y los permisos de gasto.

La fábrica congela una copia y su huella SHA-256 al iniciar la pieza. El director y el crítico reciben esa misma versión. Un cambio de perfil afecta las piezas que aún no iniciaron su guion. Los presupuestos, la política y la asignación experimental se controlan aparte. La demo conserva el guion fijo.

## Subtítulos y cortes

`caption_style` controla los subtítulos que FFmpeg incorpora al montaje de 720 × 1280.

| Campo | Valores |
|---|---|
| `font_family` | `sans_bold` o `mono_bold`. El montaje usa Arial o Courier New en macOS y DejaVu en Docker. |
| `font_size` y `stroke_width` | Tamaño de 28 a 60 px y borde negro de 1 a 6 px. |
| `background` y `uppercase` | `plate` o `none`, con mayúsculas opcionales. |
| `max_lines` y `bottom_y` | De 1 a 4 líneas, con la base vertical entre 900 y 1040 px. |

El [storyboard](../src/video_factory/contracts.py) distingue las escenas fuente de los planos finales. Sin `edit_shots` se montan los clips completos. Con esa lista, cada plano selecciona una escena y un intervalo, permite velocidad de 1 a 1,35× y admite encuadre `full` o `punch_in`.

Por ejemplo, este plano usa los primeros 2,5 segundos de la escena 0. A velocidad 1,25× ocupa 2 segundos en pantalla. Los tiempos de los subtítulos se cuentan desde el comienzo del plano ya acelerado.

```json
{
  "source_scene_index": 0,
  "source_start_seconds": 0,
  "source_end_seconds": 2.5,
  "playback_rate": 1.25,
  "framing": "punch_in",
  "caption_cues": [
    {"text": "¿Por qué se va?", "start_seconds": 0.2, "end_seconds": 1.9}
  ]
}
```

La lista completa debe sumar entre 10 y 20 segundos. Los intervalos de una misma fuente no pueden superponerse. Verificá en el archivo final que los cortes conserven las palabras completas. El [análisis de ritmo](reference-rhythm.md) explica cómo elegir los intervalos usando una referencia visual.
