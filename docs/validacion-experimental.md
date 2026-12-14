# Validacion experimental

La validacion utiliza datos y algoritmos del proyecto y genera artefactos
auditables. Para generar un paquete integral nuevo, sin reemplazar el
relevamiento historico, se utiliza:

```powershell
cd backend
uv run python scripts/run_experimental_validation.py `
  --benchmark-csv reports/tesis_benchmark_4_cadenas_20260826.csv `
  --output-dir reports/experimental_validation_wsm_v2_repeticion_integral
```

El benchmark indicado conserva su captura original; la cobertura se consulta
desde la base configurada al ejecutar. Una repeticion no garantiza reproducir
su estado historico. Los resultados de rendimiento, cobertura y matching que
siguen corresponden al relevamiento inicial, mientras que la sensibilidad
vigente se identifica en su propia seccion.

## Rendimiento concurrente

El benchmark real incluyo Carrefour, Jumbo, La Anonima y La Coope. Se utilizaron
las consultas `coca cola` y `leche`, limite de cinco resultados, una vuelta de
calentamiento y cinco repeticiones emparejadas por modo. El orden
secuencial/concurrente se alterno para reducir el sesgo temporal.

| Modo | Media | Mediana | Desvio | P95 | Throughput | Exito |
|---|---:|---:|---:|---:|---:|---:|
| Secuencial | 6427,6 ms | 6441 ms | 368,2 ms | 6837 ms | 6,08 items/s | 100% |
| Concurrente | 3855,6 ms | 4050 ms | 391,8 ms | 4239 ms | 10,20 items/s | 100% |

La concurrencia obtuvo un speedup de `1,67x` y una reduccion media de duracion
del `40,0%`, procesando los mismos 39 items por ejecucion. La Anonima fue el
camino critico: su adaptador Playwright promedio 3618 ms en modo concurrente,
frente a 1268 ms para Carrefour, 568 ms para Jumbo y 455 ms para La Coope.

## Cobertura por cadena

La cobertura se calcula desde SQLite y distingue sucursales, fuentes reales,
publicaciones canonicas, precios disponibles y resultados ETL. El indicador de
cobertura sucursal-producto usa observaciones disponibles del historial; no
afirma stock actual simultaneo en todas las sucursales.

| Cadena | Sucursales | Fuentes | Productos publicados | Con precio | Exito de corridas |
|---|---:|---:|---:|---:|---:|
| Carrefour | 2 | 1 | 72 | 72 | 100,0% |
| Chango Mas | 2 | 1 | 9 | 9 | 100,0% |
| Diarco | 1 | 0 | 5 | 0 | Sin corridas |
| Jumbo | 1 | 1 | 104 | 100 | 98,4% |
| La Anonima | 8 | 1 | 74 | 74 | 85,5% |
| La Coope | 6 | 1 | 99 | 95 | 98,9% |
| Maxiconsumo | 1 | 1 | 23 | 18 | 100,0% |

Esta medicion muestra que sumar sucursales no equivale a tener cobertura de
precios. Chango Mas y Maxiconsumo ya incorporan fuentes reales con historial;
Diarco conserva geografia configurada, pero aun no tiene adaptador ni precios.

## Calidad del matching

El conjunto versionado contiene diez productos canonicos y 36 casos etiquetados:
22 positivos y 14 negativos. Incluye equivalencias de unidades, descriptores,
variantes, marcas incompatibles y tamanos distintos.

| Metrica | Resultado |
|---|---:|
| Precision | 1,0000 |
| Recall | 0,8636 |
| F1 | 0,9268 |
| Accuracy | 0,9167 |
| Falsos positivos | 0 |
| Falsos negativos | 3 |

Los tres falsos negativos corresponden a `sin azucar`, `parcialmente descremada`
y el orden alternativo `Gancia Americano`. El comportamiento confirma la regla
conservadora: ante evidencia semantica insuficiente el sistema se abstiene y no
fusiona identidades incorrectas.

## Sensibilidad de pesos: modelo vigente de dos criterios

El WSM utiliza costo total de la canasta y distancia. Los pesos iniciales
`0,70/0,30` conservan la ponderacion economica efectiva anterior; no se presentan
como preferencias de usuarios validadas. El ahorro se deriva del costo maximo
de las alternativas completas y no recibe una ponderacion propia.

El barrido recorre pares complementarios sin duplicados: 21 configuraciones
con paso `0,05`, u 11 con paso `0,10`. El escenario vigente
`backend/experiments/ranking_sensitivity_chains.csv` incluye La Anonima Alem,
Carrefour y Chango Mas, una alternativa por cadena, en correspondencia con la
seleccion operativa de la sucursal mas cercana. El ahorro se calcula desde
los costos, no se acepta como un criterio independiente del CSV.

Se registra el conjunto de alternativas con el primer puesto. Si hay `k`
ganadores empatados, cada uno recibe `1/k` del credito del escenario. La
estabilidad respecto de la base es la proporcion de escenarios cuyo conjunto
de primeros puestos coincide con el conjunto base. Spearman utiliza rangos
promedio y correlacion de Pearson sobre esos rangos. Si falta variacion, la
correlacion se informa como no definida; el promedio omite esos casos y declara
el numero de comparaciones validas.

Los puntajes se canonizan a doce decimales, con redondeo de mitades hacia
arriba, antes de ordenar o identificar empates. Las posiciones son compartidas
(1, 1, 3); el identificador de sucursal solo establece orden visual estable.

La ejecucion del 3 de noviembre de 2026 genero
`backend/reports/experimental_validation_wsm_v2_20261103/`, con modelo
`wsm-cost-distance-v2`, tres cadenas y 21 pares:

| Ganador | Credito de escenarios | Participacion |
|---|---:|---:|
| Carrefour - Pellegrini | 7 | 33,333% |
| Chango Mas - Hiper Enrique Girolamo | 7 | 33,333% |
| La Anonima - Alem | 7 | 33,333% |

El conjunto base contiene Chango Mas y se conserva en 7 de 21 escenarios
(`33,333%`). No hubo empates en primer puesto en este conjunto concreto. Las
21 correlaciones fueron definidas; Spearman medio fue `0,0000` y el minimo
`-1,0000`. El barrido completo representa cambios amplios de preferencia,
incluidos ambos extremos: estas cifras son descriptivas de un escenario
controlado y no proporciones de usuarios ni validacion de los pesos base.

Para reproducir solo esta sensibilidad, sin consultar la base ni supermercados,
ejecutar desde `backend` y elegir un directorio nuevo para la repeticion:

```powershell
uv run python scripts/run_experimental_validation.py `
  --sensitivity-only `
  --ranking-scenario experiments/ranking_sensitivity_chains.csv `
  --weight-step 0.05 `
  --output-dir reports/experimental_validation_wsm_v2_repeticion
```

El directorio incluye `weight_sensitivity.csv`, `weight_winner_summary.csv`,
`validation_summary.json` y `report.md`. Los informes originales se conservan;
una repeticion debe usar otra ruta de salida.

### Evidencia historica: tres pesos y cuatro sucursales

El informe `backend/reports/experimental_validation_20260826/` conserva el
barrido anterior de 231 tripletas con base precio `0,6`, distancia `0,3` y ahorro
`0,1`, sobre cuatro sucursales. Sus resultados historicos fueron:

| Ganador | Escenarios | Participacion |
|---|---:|---:|
| Chango Mas - Hiper Enrique Girolamo | 140 | 60,6% |
| Carrefour - Pellegrini | 63 | 27,3% |
| La Anonima - Alem | 28 | 12,1% |

La correlacion media informada por aquel procedimiento fue `0,8017`. Estas
cifras no describen el modelo vigente. El costo y el ahorro normalizados eran
equivalentes: las 231 tripletas repetian 21 pares efectivos con distinta
frecuencia, dando mayor representacion a pesos economicos altos.

El CSV de cuatro sucursales se conserva para regresion de equivalencia entre
formulaciones, usando `nuevoCosto = precioAnterior + ahorroAnterior`. El
escenario vigente de tres cadenas cambia ademas los extremos de normalizacion
y la referencia del ahorro. Las diferencias de cifras deben atribuirse por
separado a la ecuacion, al muestreo y al conjunto de alternativas, sin
interpretarlas automaticamente como una mejora o perdida de calidad.
## Amenazas de validez

- Los tiempos dependen de red, disponibilidad y cambios de los sitios externos.
- Cinco repeticiones permiten estadistica descriptiva, no inferencia poblacional.
- El matching se evalua sobre un conjunto curado; debe ampliarse con revision
  humana de mas categorias y cadenas.
- La sensibilidad utiliza un escenario controlado para aislar los pesos; no
  representa todas las canastas posibles.
- Las mediciones locales usan SQLite. PostgreSQL requiere una repeticion
  equivalente antes del despliegue productivo.

Los CSV individuales, el resumen JSON y el informe del relevamiento inicial se
conservan en `backend/reports/experimental_validation_20260826/`. La sensibilidad
del modelo vigente se encuentra en
`backend/reports/experimental_validation_wsm_v2_20261103/`.
