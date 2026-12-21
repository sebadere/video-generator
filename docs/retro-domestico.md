# Dirección visual: comedia 3D retro

Perfil construido a partir de la referencia que eligió el usuario: [Reel de agentcinder](https://www.instagram.com/reels/DgvkecNSxtx/), observado el 9 de diciembre de 2026.

La estética observada combina personajes humanos estilizados, pelo facetado, texturas simples, interiores cálidos y subtítulos blancos monoespaciados con borde negro. Se inspeccionaron fotogramas del reproductor, incluida una imagen pausada a 29,062 segundos. La cobertura es **visual parcial**, no un análisis audiovisual completo. No se verificaron audio, ritmo completo, técnica de generación ni desempeño viral. El reproductor mostró 42,048 segundos y 1080 × 1920; nuestra adaptación conserva el objetivo de 10–20 segundos.

El perfil versionado está en `config/styles/retro-domestico.json`. Define dos personajes adultos propios —Nora y Milo—, encuadres, materiales, iluminación, guías sonoras originales y controles de calidad. El grafo congela este perfil por trabajo y lo usa para dirigir, generar la ficha de personajes, montar captions y evaluar el resultado. Editarlo no cambia trabajos que ya empezaron.

Activación local:

```dotenv
FACTORY_STYLE_PROFILE_PATH=config/styles/retro-domestico.json
```

Reiniciar procesos después de cambiar `.env`. Los controles de presupuesto, políticas y publicación siguen siendo independientes del estilo.

## Primera pieza preparada

`examples/retro-domestico-storyboard.json` contiene un **borrador editorial validado por esquema**, todavía sin render ni aprobación del crítico. Dura 15 segundos:

| Tiempo | Imagen | Diálogo |
|---|---|---|
| 0–5 s | Una heladera se va de la cocina arrastrando una valija; Nora la observa. | «¿Por qué se va la heladera?» |
| 5–10 s | Milo responde confiado, plano medio. | «Le pedí que bajara el consumo.» |
| 10–15 s | La heladera sale; ambos se miran sin expresión. | Heladera: «Ahora consumo cero.» |

Es una propuesta original para probar la dirección visual. La fase de calibración y sus asignaciones siguen controladas por el sistema; este archivo de ejemplo no crea un trabajo, no gasta créditos y no publica automáticamente. Cualquier producción debe pasar por revisión editorial, reserva de presupuesto, generación y crítica independiente.

Los captions se aproximan con una fuente monoespaciada gruesa local, borde negro, sin placa y en mayúsculas. No se identificó la tipografía exacta de la referencia. Las capturas conservadas en `data/references/agentcinder-DgvkecNSxtx/` son evidencia local; no se reutilizan como personajes o escenas de nuestros originales.

El [primer piloto real](adk-youtube/placas/01-piloto.png) ya produjo una adaptación irreverente de esta idea y superó los controles de calidad. El JSON de ejemplo conserva el borrador original; los prompts, versiones y reportes de la ejecución están en la base de datos.
