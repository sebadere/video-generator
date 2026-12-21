# Feedback editorial por video

La galería del lote y la sección Producción del panel incluyen un campo **Tu opinión**. Al pulsar **Guardar feedback**, el comentario queda en PostgreSQL junto a la versión visible del guion, el intento de montaje y la huella del archivo. El historial conserva los comentarios anteriores.

Si el video cambió mientras escribías, el guardado pide revisar la versión actual y conserva el borrador local. Guardar funciona con la fábrica pausada y no inicia llamadas de IA, generación ni publicación.

## Estados y revisión

- **Pendiente:** guardado, todavía no incorporado a un guion nuevo.
- **Aplicado al guion:** el director recibió el comentario y se persistió una revisión nueva. El crítico también lo recibe; este estado no acredita que el video terminado haya aprobado calidad.
- **Bloqueado:** la revisión no puede continuar y se muestra el motivo. El límite de revisiones, regeneraciones y costo por candidato sigue vigente.

Al ejecutar nuevamente una pieza, el sistema toma un conjunto acotado de comentarios pendientes y registra sus identificadores. Los que llegan después quedan para otra revisión. Un lote se retoma con su ejecutor explícito; el worker del calendario no toma sus piezas. El ejecutor también considera piezas aprobadas que tengan comentarios pendientes.

La versión aprobada previa permanece disponible mientras se revisa la pieza. La nueva revisión usa archivos e identificadores de operación distintos, conservando el historial y los costos acumulados del mismo candidato. La pausa general y el bloqueo por cupo impiden nuevos gastos. Los comentarios no pueden flexibilizar políticas, presupuestos ni controles de publicación.

## Galería local

```sh
uv run python scripts/serve_batch_gallery.py --batch-id caba-30-20261209
```

Abrir [la galería local](http://127.0.0.1:8766/). La ruta `/` redirige al lote configurado y `/dashboard` permite acceder al panel general. La galería y su API comparten origen y el token local del panel, cuando esté configurado. El ZIP y el HTML exportados son copias estáticas: el feedback se guarda desde la galería servida por la aplicación.

## Criterio editorial

El [análisis de referencias](reference-humor-caba.md) alimenta una guía editorial versionada para el lote CABA: situación reconocible, motivación, contradicción y remate conectado al conflicto. Permite variar la cantidad de turnos y reformular metáforas que necesiten explicación. Conserva personajes y estética originales, el manifiesto inicial y la trazabilidad de cada revisión.

Esta guía y los comentarios son señales editoriales. No son métricas de audiencia ni demuestran viralidad. Los experimentos de alcance, compartidos y retención siguen separados.

Al escribir un guion nuevo, el director puede consultar las seis opiniones más recientes de otras piezas del mismo lote editorial. Cada observación conserva el original de procedencia. Así, un comentario sobre una pieza que agotó sus revisiones todavía puede orientar los próximos guiones. El crítico comprueba en el audio del montaje que se escuchen las oraciones completas, incluido el remate.
