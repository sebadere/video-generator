# Medición y experimentos

La unidad experimental es el **original**, no una reproducción ni una cuenta
alcanzada. Publicar el mismo original en Instagram y TikTok produce resultados
separados por plataforma y cuenta; nunca duplica la muestra dentro de un análisis.

## Asignación

`assignment_for(index, seed=42)` recibe un índice global de original desde cero.
Los primeros 20 cubren cuatro celdas: dos tonos por dos familias, con cinco piezas
en cada celda. Después, cada bloque de ocho cubre las cuatro celdas con ambos
hooks, A y B. El primer experimento son los originales 20–59: 20 por hook.

La asignación queda persistida al crear el original y no se cambia durante sus
revisiones creativas ni por su desempeño. Si una pieza se descarta definitivamente,
su reemplazo ocupa el mismo ordinal experimental y conserva tono, familia y hook.
Un original descartado antes de publicar no es una publicación evaluable; el
informe de operación debe mostrar los descartes por brazo. La consulta del experimento debe incluir todas sus publicaciones, incluso
si todavía no tienen snapshot. Los bloques posteriores sirven para replicaciones
separadas; no se suman indefinidamente al mismo experimento para buscar un ganador.

## Indicadores

La métrica primaria es `1.000 × compartidos / alcance` a siete días. Al agregar
varios originales se usa `1.000 × suma(compartidos) / suma(alcance)`. Son eventos
de compartir por cada mil cuentas alcanzadas en cada publicación. Una misma
persona puede aparecer en el alcance de varias piezas; no representa personas
únicas de toda la campaña ni una probabilidad de compartir.

`average_watch_seconds / duration_seconds` es una razón descriptiva: puede
superar 1 por repeticiones. No se recorta a 100% y no se presenta como porcentaje
de personas que terminaron el video. El guardrail usa la media por original.

Un cero informado por el proveedor permanece cero. Un valor ausente permanece
`null`. Con alcance cero, la tasa individual es indefinida; una pieza con alcance
y compartidos iguales a cero sigue contando en cobertura y alcance medio.

## Ventanas y cobertura

La ventana principal exige `target_hours=168` y una consulta realizada entre 156
y 180 horas después de publicar. Se preserva `provider_as_of`, cuando existe:
la hora de consulta no garantiza que la plataforma haya actualizado su dato hasta
ese instante. No se reconstruye una ventana perdida mientras la Mac estaba
apagada. Los snapshots de 72 horas son preliminares y no sustituyen los de siete
días.

Se elige la observación completa más cercana a la hora objetivo dentro de la
ventana, nunca la de mejores resultados. Una consulta posterior dentro de la
ventana puede completar datos que el proveedor aún no entregaba. Repetir
consultas no aumenta el número de originales. Si se republica
un original, el experimento usa su primera publicación en esa cuenta.

## Promoción automática

`evaluate_experiment(records)` analiza un experimento predefinido. Cada registro
contiene `original_id`, `tone`, `family`, `hook_variant`, `platform`, `account_id`,
`published_at` y `snapshot` (un `MetricSnapshot` serializado o `null`). Es necesario
incluir registros sin snapshot para medir la cobertura.

La variante B solo se promueve si se cumplen todas las condiciones:

- Al menos 20 originales asignados/publicados por brazo.
- Cobertura de alcance y compartidos de al menos 80% por brazo, con diferencia
  máxima de diez puntos porcentuales.
- Tasa primaria al menos 20% superior a A.
- Intervalo bootstrap del 95% del incremento relativo enteramente mayor que cero.
- Alcance medio y razón media de visionado sin deterioro superior al 10%.
- Retención disponible para todas las piezas con métrica primaria evaluable.
- Asignaciones compatibles por tono/familia, sin identidades contradictorias,
  cambios mezclados de definición de métricas ni datos simulados.

El bootstrap remuestrea originales dentro de cada tono/familia, con semilla fija.
No remuestrea espectadores ni considera cada reproducción una observación
independiente. Un control sin compartidos no permite un incremento relativo
definido: el resultado permanece inconcluso. El intervalo mide incertidumbre de
esta muestra; no elimina sesgos de distribución, dependencia temporal o selección.
Una cobertura suficiente tampoco garantiza ausencia de sesgo por datos faltantes.

## Alto rendimiento relativo

La referencia son los primeros 20 originales anteriores, maduros, con ventana
válida y misma cuenta/plataforma/definición. Sus identificadores deben congelarse
al cerrar la calibración. Un original recibe la etiqueta interna
`alto_rendimiento_relativo` si su alcance es al menos tres veces la mediana de esa
referencia y su tasa de compartidos no cae por debajo de la tasa agregada de la
referencia. No es una predicción de viralidad ni una garantía de éxito futuro.

## Interpretación del piloto

Las funciones devuelven razones de bloqueo explícitas. Una decisión inconclusa
mantiene la mezcla editorial y no detiene la producción. Para interpretar el
crecimiento de seguidores se usan cambios absolutos semanales de la cuenta,
acompañados del número de publicaciones; no se atribuyen a un original sin una
métrica del proveedor que permita esa atribución.

`follower_growth(snapshots)` entrega ese cambio semanal por cuenta, plataforma,
versión de métricas y modo real/simulado. Usa la última observación y la más
cercana a siete días antes, con tolerancia de doce horas. Repeticiones del mismo
conteo en varias piezas al mismo instante no se suman. Conteos contradictorios
en el mismo instante quedan desconocidos. Una lectura actual ausente no se
reemplaza silenciosamente con cero ni con una lectura anterior; el resultado
es `null` con un motivo. Se informa el intervalo real observado y cuántas
publicaciones del período están representadas en los snapshots, sin atribuirles
individualmente el crecimiento ni afirmar que ese recuento cubre toda la cuenta.

## Patrones observados y realimentación de producción

`pattern_report(references, at)` normaliza los descriptores extraídos y cuenta una
característica una sola vez por referencia. Exige evidencia y confianza declarada
de al menos 0,7; los atributos temporales requieren timestamps y archivo de video.
Una miniatura no demuestra animación ni sonido. Las familias de formato agrupan
descriptores normalizados iguales de formato, estructura, estilo y animación;
no se presenta este agrupamiento simple como reconocimiento semántico infalible.

Las proporciones de la última semana se comparan con la anterior solo cuando hay
al menos cinco referencias que observan ese atributo en ambas ventanas. El
denominador es el número de referencias con el atributo observado en cada ventana,
no el total de observaciones ni el volumen de la plataforma. La fecha utilizada
es la de **recolección** (`created_at`), por lo que el resultado describe cambios
del corpus, no el momento en que comenzó un trend ni una aceleración de vistas.

`learning_context(runs, publications, snapshots)` produce una referencia
congelable, resultados del experimento, piezas de alto rendimiento y recomendaciones
con evidencia. La referencia exige métricas maduras para cada ordinal 0–19:
no rellena los faltantes con piezas posteriores que salieron bien. Sus IDs y
snapshots deben persistirse cuando `ready_to_freeze` pasa a `true`.

El experimento usa exclusivamente los ordinales 20–59. Los resultados posteriores
a adoptar un formato no se agregan retrospectivamente al experimento que decidió
adoptarlo. Una recomendación `adopt_hook` se aplica desde el ordinal 60 y conserva
el balance de tonos/familias y todos los límites editoriales, técnicos y de gasto.
Los resultados simulados no pueden congelar una referencia real ni promover un
hook. Si se mezclan varias cuentas/plataformas, se ofrecen recomendaciones por
grupo y no se devuelve un ganador global.
