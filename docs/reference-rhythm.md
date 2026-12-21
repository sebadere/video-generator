# Ritmo de la referencia y comparación con el primer piloto

Referencia: [Reel indicado por el usuario](https://www.instagram.com/reels/DgvkecNSxtx/). Análisis local de 441 capturas del reproductor, de 396 × 706 px, con timestamps DOM antes y después de cada captura. Duración del reproductor: **42,048 s**. La secuencia cubre una vuelta completa y repite parte de otra; se eliminaron duplicados y el salto del loop para contar cortes.

## Resultado observado

| Medida | Reel de referencia | Piloto «La heladera renunció» |
|---|---:|---:|
| Duración | 42,048 s | 15,021 s |
| Cortes internos | 18 | 2 |
| Planos | 19 | 3 |
| Duración media de plano | 2,213 s | 5,000 s |
| Duración mediana de plano | 1,917 s | 5,000 s |
| Rango de duración | 1,000–5,929 s | 5,000 s |
| Planos de menos de 3 s | 16 de 19 (84%) | 0 de 3 |
| Cortes por minuto | 25,685 | 7,989 |
| Cortes en los primeros 10 s | 6 | 1 |

La referencia cambia de plano **3,21 veces más seguido** en promedio. Su mediana de plano es un **62% menor**. Alterna planos de diálogo y reacción de uno a tres segundos con algunas tomas más largas; no utiliza una cadencia uniforme. La toma más larga permanece sobre una laptop y los niños, con cambios dentro de la pantalla; esos cambios de contenido no se contaron como cortes de cámara.

## Tomas y límites aproximados

Los límites son estimaciones sobre capturas, no timecodes extraídos del archivo original. Cada corte tiene un intervalo conservador de 0,157–0,198 s entre la última captura del plano anterior y la primera del nuevo: **incertidumbre aproximada de ±0,08–0,10 s**. Las duraciones de plano heredan la incertidumbre de sus dos extremos.

| Plano | Intervalo (s) | Duración (s) | Observación visual |
|---:|---:|---:|---|
| 1 | 0.000–1.917 | 1.917 | Plano de entrada: adulto y niños en la puerta |
| 2 | 1.917–3.749 | 1.832 | Primer plano de reacción de la mujer |
| 3 | 3.749–4.749 | 1.000 | Plano medio del adulto con los niños |
| 4 | 4.749–6.260 | 1.512 | Plano general de regalos y movimiento doméstico |
| 5 | 6.260–7.290 | 1.029 | Primer plano del niño con llaves |
| 6 | 7.290–8.604 | 1.314 | Adulto sentado con laptop: plano medio lateral |
| 7 | 8.604–11.034 | 2.431 | Mujer con brazos cruzados: plano medio |
| 8 | 11.034–12.438 | 1.403 | Contraplano del adulto con laptop |
| 9 | 12.438–14.756 | 2.319 | Primer plano de niña preguntando |
| 10 | 14.756–16.054 | 1.298 | Primer plano de mujer señalando |
| 11 | 16.054–19.692 | 3.637 | Adulto y laptop: frontal medio |
| 12 | 19.692–25.620 | 5.929 | Sobre el hombro a laptop y niños; pantalla cambia dentro del plano |
| 13 | 25.620–28.515 | 2.895 | Grupo de mujer y niños |
| 14 | 28.515–31.117 | 2.602 | Adulto con carta: plano medio |
| 15 | 31.117–32.647 | 1.530 | Adulto con laptop: plano medio |
| 16 | 32.647–35.624 | 2.977 | Primer plano de niña |
| 17 | 35.624–36.817 | 1.193 | Primer plano de reacción de mujer |
| 18 | 36.817–39.888 | 3.070 | Salida por la puerta: seguimiento desde atrás |
| 19 | 39.888–42.048 | 2.160 | Encuadre desde automóvil; cierre promocional |

## Método y evidencia

Se calculó diferencia absoluta media de píxeles sobre una región visual de la imagen, excluyendo el área habitual de subtítulos y el icono de mute. Los cambios de plano tuvieron diferencias de 53,6–101,1 sobre 255; el mayor cambio no seleccionado fue de 19,7. Umbral usado: 35. Los **18 pares** fueron revisados visualmente: cambios de texto, movimientos de actores y contenido dentro de la laptop no se contaron como cortes. El detector sirve para proponer límites; la revisión de los pares decide su significado.

Artefactos locales reproducibles (ignorados por Git):

- `data/references/agentcinder-DgvkecNSxtx/rhythm/frames.json`: timestamps originales.
- `rhythm-observations.json` en esa misma carpeta: límites, intervalos de incertidumbre, duración y descripción de cada plano.
- `contact-1.jpg` y `contact-2.jpg`: vista general a intervalos de dos segundos.
- `cut-pairs-1.jpg`, `cut-pairs-2.jpg`, `cut-pairs-3.jpg`: antes y después de cada corte.
- `frame-differences.json`: diferencias por captura.

## Observaciones de subtítulos, sin inferir audio

Se aplicó Apple Vision localmente a 221 capturas, aproximadamente cinco por segundo; no se enviaron imágenes a APIs. El OCR no se usa como transcripción exhaustiva: la fuente pixelada produce errores de signos y puntuación.

Hay evidencia de **tres bloques de subtítulo distintos dentro del mismo plano de 8,604–11,034 s**. Por tanto, el cambio de texto ocurre más seguido que el cambio de cámara, aproximadamente tres bloques en 2,43 segundos en ese ejemplo. Los frames que lo sustentan y sus intervalos observados quedan en `subtitle_observations.within_shot_example` del JSON.

Los textos suelen tener una o dos líneas, centradas, con su borde superior cerca del 66% de la altura de la imagen. Algunos turnos usan ámbar y otros blanco, siempre con borde negro y sin placa; una respuesta aparece más arriba, cerca del 47% de la altura. La posición no es absolutamente fija. Estas son propiedades de texto visible, no pruebas de quién habla ni de la duración de cada palabra.

## Lo que sabemos del audio del piloto

El archivo del piloto sí se analizó localmente con FFmpeg. Los cortes están en 5,021 y 10,021 s. Su storyboard contiene **16 palabras** repartidas en tres frases (6 + 6 + 4), equivalente a **64 palabras de guion por minuto de video** si se pronuncian como se indicó. No se presenta esto como transcripción automática del audio.

Sus prompts asignan una sola frase a cada plano de cinco segundos, dejan 7,1 s fuera de las ventanas de voz previstas y piden una reacción lenta final. Eso equivale al 47% de la duración prevista fuera del diálogo, aunque ruedas y ambiente pueden seguir sonando.

En el mix terminado, `silencedetect` a −35 dB y al menos 120 ms encuentra 1,771 s de silencio (11,8%); a −30 dB encuentra 3,473 s (23,1%). WebRTC VAD local, modo 3 y banda 200–3400 Hz, da regiones aproximadas de probable voz de 0,57–5,04, 5,73–9,96 y 10,77–13,53 s. Los efectos y el ambiente pueden contaminar el detector: **no usar estas regiones para cortar palabras automáticamente**.

## Límites y aplicación

**No se obtuvo audio de la referencia.** No se midió su velocidad de habla, sílabas por segundo, entonación, timbre ni silencios verbales. El texto en pantalla puede ayudar a medir densidad editorial; no prueba sincronización ni ritmo de locución. Las imágenes tampoco permiten identificar el modelo generativo, prompt o procedimiento exacto del creador.

El diseño que produjo el piloto unía duración de generación y duración de montaje: `Scene` exigía al menos tres segundos, y el director pedía entre una y tres escenas. Eso impedía representar directamente la mayor parte de los planos observados. Se está corrigiendo esta separación entre clip generado y toma montada para permitir recortes y reencuadres con timestamps fraccionarios, además de subtítulos por fragmento en vez de una frase fija durante todo el clip.

La reedición local resultante, `data/live-pilot/exports/la-heladera-renuncio-ritmo-v2.mp4`, dura 10,36 s y contiene seis segmentos de montaje derivados de tres clips: dos cambios de escena y tres cambios de encuadre digital. Son cinco transiciones, equivalentes a 29,0 transiciones/min; los reencuadres no son tomas nuevas con cámara independiente. La voz se aceleró a 1,25× conservando el tono. Según el flujo de producción, pasó el control técnico y el crítico independiente. Esta aceleración es un ajuste creativo motivado por el feedback, **no una velocidad medida del audio de la referencia ni una replicación exacta**.
