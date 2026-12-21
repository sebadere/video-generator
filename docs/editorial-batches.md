# Lotes editoriales explícitos

`scripts/generate_batch.py` produce el lote que el usuario pidió y conserva los controles del grafo ADK. No activa calendario ni publicación. Requiere el modo live y las credenciales existentes; no imprime claves.

```sh
uv run python scripts/generate_batch.py --batch-id caba-30-20261209 --prepare-only
uv run python scripts/generate_batch.py --batch-id caba-30-20261209 --limit 1
uv run python scripts/generate_batch.py --batch-id caba-30-20261209 --concurrency 2
uv run python scripts/generate_batch.py --batch-id caba-30-20261209 --report-only
```

El manifiesto predeterminado es `examples/caba-30-batch-20.json`, el perfil `config/styles/retro-caba-30.json`. Se pueden seleccionar con `--manifest` y `--style`. El manifiesto contiene exactamente 20 piezas, con índices consecutivos 0–19 o 1–20. También admite un objeto con una lista `items` o `videos`.

Desde la versión 2 de ese perfil, Dirección, Producción y Crítica reciben el mismo fotograma de Nora y Milo en *El arbolito*. Su SHA-256 queda en la ficha congelada de cada trabajo. Al retomar un lote existente sin indicar `--style`, se recupera su ficha original.

La preparación guarda los veinte IDs, el hash del manifiesto y el perfil congelado en una transacción. Repetir el comando reanuda las mismas piezas; cambiar manifiesto, estilo o presupuesto del lote ya creado se rechaza. Los descartes siguen ocupando su pieza y su gasto: no se crea un candidato nuevo para eludir un límite.

El presupuesto del lote es de hasta USD 80 y el de cada pieza de hasta USD 4. Estos límites quedan persistidos y se comprueban dentro de la reserva transaccional, además del presupuesto mensual configurado. Gastos y reservas ambiguas cuentan para el límite. Un importe real superior a su reserva mantiene la pausa general existente para revisar tarifas.

El ejecutor usa un lock local y otro de sesión PostgreSQL. Puede producir dos piezas a la vez, con un solo montaje concurrente. Las piezas empiezan en `batch_pending`; el worker periódico las excluye, incluso si quedaron `queued` o `running` tras una interrupción. Reiniciar el comando recupera checkpoints cuando vence cualquier lease previo. No reenvía operaciones de resultado incierto sin identificador.

`--resume-blocked` solo reintenta piezas con operaciones pendientes de imagen/video que tengan identificador recuperable. Las inferencias de texto ambiguas, bloqueos sin operaciones recuperables y rechazos quedan detenidos para revisión. El comando no modifica la pausa general.

Cuando el proveedor informa cuota o capacidad agotada (`RESOURCE_EXHAUSTED` o HTTP 429), el lote guarda un bloqueo persistente. La siguiente reserva de cualquiera de las dos producciones se detiene; las solicitudes ya enviadas pueden terminar y conservar sus archivos. No se cancelan ni vuelven a enviar automáticamente. El diagnóstico no distingue por sí solo entre límite por minuto y por día, ni prueba saldo agotado. Los errores terminales mantienen sus identificadores y reservas para reconciliación.

Reiniciar el ejecutor o usar `--resume-blocked` no elimina este bloqueo. Después de verificar cupo disponible y revisar las operaciones afectadas, el operador puede ejecutar únicamente:

```sh
uv run python scripts/generate_batch.py --batch-id caba-30-20261209 --clear-provider-hold
```

Este comando registra la revisión de los fallos existentes y no genera videos, libera reservas, reintenta operaciones fallidas ni quita la pausa general. Solo devuelve a `batch_pending` trabajos que se frenaron antes de una reserva nueva y no tienen operaciones ambiguas/fallidas. Los fallos reales siguen bloqueados. Una nueva respuesta de cuota vuelve a detener el lote, aunque se haya reconocido un incidente anterior. La reanudación de la producción siempre es una orden posterior; no hay temporizador que asuma cuándo se restablece el cupo.

El tono irreverente responde a esta solicitud editorial. Esas piezas llevan ordinal negativo, `exclude_from_learning=true` y fase `editorial`; no consumen posiciones del experimento inicial ni entran en sus decisiones estadísticas. `generation_only=true` impide su publicación también desde el servicio general.

Los resultados aparecen en `FACTORY_DATA_DIR/exports/<batch-id>/`: `01.mp4` a `20.mp4` únicamente cuando existe aprobación de calidad y técnica, `index.html` para revisar la tanda y `report.json` con estados, reservas y gastos. El informe distingue piezas pendientes, bloqueadas, descartadas y archivos aprobados; crear veinte trabajos no implica haber producido veinte videos.
