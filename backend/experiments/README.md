# Escenarios de sensibilidad

`ranking_sensitivity_chains.csv` describe un escenario controlado con una alternativa por cadena. La Anónima está representada por Alem (0,45 km), la sucursal más cercana del escenario previo. Los costos y distancias son datos fijos del experimento y no mediciones actuales ni una ejecución de la API sobre stock físico.

La función experimental deriva el ahorro de `max(total_cost) - total_cost`; el CSV vigente no recibe un criterio de ahorro. El ranking utiliza solo costo y distancia, con baseline 0,70/0,30. Estos pesos conservan la preferencia efectiva del modelo previo, no representan preferencias poblacionales validadas.

El barrido toma cada par complementario una sola vez: 21 configuraciones con paso 0,05 o 11 con paso 0,10. Si el primer puesto tiene `k` alternativas empatadas, el CSV registra el conjunto completo y cada alternativa recibe `1/k` del crédito del escenario. La robustez top-1 exige igualdad del conjunto ganador con el baseline. Spearman utiliza Pearson sobre rangos promedio; los casos constantes o con menos de dos alternativas quedan indefinidos y se omiten de la media, informando el número de casos válidos.

`ranking_sensitivity_scenario.csv` conserva sin cambios las cuatro filas anteriores, incluida una segunda sucursal de La Anónima y sus ahorros históricos. Es una referencia para pruebas de equivalencia del modelo anterior; no se acepta como escenario vigente de sensibilidad por contener dos alternativas de una misma cadena. Eliminar esa segunda sucursal también cambia los extremos de normalización y la referencia del ahorro: las métricas nuevas no son directamente comparables con las históricas como si solo cambiara el número de pesos.

Para generar evidencia de sensibilidad sin consultar bases de datos ni ejecutar scrapers:

```powershell
uv run python scripts/run_experimental_validation.py --sensitivity-only
```

Los directorios de salida se crean con fecha y versión del modelo. Los reportes anteriores se conservan.
