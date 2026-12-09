# Granja sin Claude: Vigilante, Cierre diario y Radar en GitHub Actions

Decisión de Kevin: «Migra y apaga» (5 dic 2026) y «sí migra y apaga, cuidado no quiebres algo importante» (7 dic). El plan Max vence el 9 dic: las 3 tareas programadas de Claude de la Granja pasan a GitHub Actions, con scripts sin modelo y Gemini gratis sólo donde hace falta lenguaje.

| Tarea de Claude (Sonnet) | Workflow nuevo | Script | Cuándo corre |
|---|---|---|---|
| Clips · Vigilante cada 3 h (6 al día) | `.github/workflows/vigilante.yml` | `fabrica/sin_claude/vigilante.py` | al terminar cada corrida de `fabrica` (cada hora) + cron de respaldo 09:47, 12:47, 15:47, 18:47, 21:47 GT |
| Clips · Cierre diario (23:41) | `.github/workflows/cierre-diario.yml` | `fabrica/sin_claude/cierre.py` | al terminar la corrida de las 23:00 GT (si ya cerró, sale en segundos) + respaldos 23:50 y 07:50 GT (minuto 50: la corrida de la fábrica de esa hora ya terminó) |
| Clips · Radar diario (10:13) | `.github/workflows/radar.yml` | `fabrica/sin_claude/radar.py` | al terminar la primera corrida desde las 10:00 GT, una vez al día + respaldo 11:13 GT |

Nada crítico depende sólo del cron de GitHub: los tres se enganchan al final de cada corrida de la fábrica, que dispara cron-job.org cada hora. Los crons de GitHub son respaldo. **No hace falta crear ningún disparo nuevo en cron-job.org.**

## Interruptor y ensayo

`config/granja-sin-claude.yml` trae `activo: false` arriba y en cada flujo. Un flujo sólo actúa con los dos en `true`. Con cualquier otra cosa (o en una PR, en otra rama, o con «ensayo» marcado al lanzarlo a mano) corre en **ensayo**: lee todo y muestra en el log y en el resumen del job lo que haría, con el diff exacto de cada archivo, pero no escribe, no hace commit, no relanza la fábrica y no abre issues. Fusionar la PR no cambia nada. Lo prueba `pruebas/test_sin_claude.py::test_con_activo_false_ningún_flujo_escribe_ni_relanza_ni_abre_issues`.

Apagados, los disparos automáticos no gastan cuota: el cierre no lee nada y el radar lee las páginas (en su hora, 10 GT) pero no llama a Gemini. Para comparar con la tarea de Claude se lanza a mano con «ensayo» marcado: ese sí lee Buffer, YouTube y Gemini. El vigilante en ensayo corre cada hora (sólo lee GitHub). En una PR los tres corren en ensayo **sin secretos**: no gastan la cuota de Buffer, YouTube ni Gemini que usa la fábrica (salen «sin lectura»); el ensayo completo es el de `main` (automático o a mano).

## Qué hace cada uno

**Vigilante** (sin modelo). Lee las corridas de `fabrica.yml`, los issues abiertos con `alerta-roja`, `PAUSA`, el marcador y el registro. Si entre las 09:00 y las 22:00 GT van más de 3 h sin una toma publicada o programada (contando desde las 09:00 si la última es de anoche), mira el log de la última corrida (trabajo, descartes por motivo, errores) y relanza la fábrica **una vez**: nunca con `PAUSA`, nunca con otra corrida en curso y nunca dos veces en menos de 170 min (cuentan como relanzadas las de `github-actions[bot]`, las anotadas en `estado/vigilante.json` y cualquier `workflow_dispatch` después del minuto 5, que no es el de cron-job.org). Dos corridas seguidas en rojo = fallo de código: se anota, no se parchea. Nunca toca `PAUSA` ni publica. Anota relanzadas y problemas (sin repetir el mismo en el día) en `estado/vigilante.json`.

**Cierre diario** (sin modelo, salvo la propuesta). Completa en `marcador.csv` las métricas de las tomas de las últimas 96 h (así la toma de hace 3 días llega a su lectura de 72 h; los números del día salen de las últimas 72 h): Buffer (TikTok, Reels y los Shorts viejos) con una consulta GraphQL (1 o 2 llamadas) y los Shorts directos con la API de YouTube (al día, sin el retraso de Buffer). Una lectura de menos de 12 h no toca la fila (la recoge el cierre siguiente; así nunca cambia las filas que la fábrica tiene al lado de lo que agrega); 12-24 h va a `vistas_12h`, 24-72 h a `vistas_24h` y más a `vistas_72h`; una lectura en 0 o anterior a la publicación no se escribe y las vistas nunca bajan. Con una corrida de la fábrica en curso no escribe y cierra al terminar la siguiente. Escribe 3 líneas fechadas en `aprendizajes.md` (gancho y pilar, red y ritmo, hora y streamer) con números del marcador, y Gemini redacta la lección y la propuesta (no aplicada, al final de «Seguimiento»); sin cupo: «sin lectura hoy» y termina en verde. Deja el resumen del día en `estado/cierre-diario.md`.

**Radar** (código, y Gemini sólo si hace falta). Lee el tablero de OpenClip de GTA 6 (markdown, con código) y las páginas públicas de Content Rewards (`/c/discover/gtavi` y `/c/discover/clipping`) y de Clipeamos: ids, títulos y cifras de cada tarjeta con código; si faltan, los completa Gemini (sin cupo: «sin lectura hoy» para esa página). Campaña nueva = no está en `fuentes-candidatas.md`, `fuentes.yml` ni en lo ya visto (`estado/radar.json`); cerrada = dos días sin aparecer en una fuente que sí se leyó. Streamers nuevos: los que agrega el buscador T a `estado/fichas-t.yml`. Escribe el Top 5 (tarifa × presupuesto que queda, GTA 6 arriba a igualdad, sólo juegos y sin las que chocan con la marca: por el título, por pedir otro idioma, por la plataforma o por estar en `radar.descartadas` del interruptor, la lista de las que se descartaron a mano leyendo el brief) y la sección del día en `fuentes-candidatas.md`. Lo que sólo vio Gemini (sin un enlace de campaña en la página, como Clipeamos) entra al Top 5 marcado «sin verificar», nunca al aviso. Si una campaña nueva encaja (GTA 6, o US$1/mil o más con US$500 o más de presupuesto), abre un issue con la etiqueta `radar` (uno al día como mucho; la primera corrida es línea base y no avisa). Si no se pudo leer ninguna fuente (una página sin campañas legibles cuenta como no leída), no escribe nada y reintenta en la próxima corrida (hasta las 18:00 GT). El issue se abre después de guardar el día: si no se pudo guardar, no avisa y la corrida siguiente lo intenta de nuevo (nunca dos avisos el mismo día); si GitHub falla justo al abrir el issue, la corrida termina en rojo (GitHub te avisa por correo) con el aviso entero en el log, y la campaña sigue en el Top 5. Los títulos de páginas ajenas van al issue sin menciones (`@` partido) para no notificar a nadie.

## Activación (cada paso con el «Sí» de Kevin)

1. **Fusionar la PR** (toca `.github/`, así que la auto-fusión la deja para Kevin). No cambia nada: todo queda en ensayo.
2. **Ensayo y comparación con la tarea de Claude del mismo día.** Los ensayos automáticos corren solos; también a mano: Actions → vigilante / cierre-diario / radar → Run workflow (con «ensayo» marcado). Se compara:
   - vigilante: su línea final y el diagnóstico contra la respuesta de la tarea de Claude y sus notas en `procedimientos/plan-noche-2026-11-19.md`;
   - cierre: el diff que mostraría en `marcador.csv` y `aprendizajes.md` contra el commit «cierre <fecha>» de Claude de esa noche;
   - radar: su Top 5 y sus campañas nuevas contra el commit «Radar <fecha>» de Claude en `fuentes-candidatas.md`.
3. **Encender de a uno**, empezando por el vigilante: en `config/granja-sin-claude.yml`, `activo: true` arriba y `vigilante.activo: true` (después `cierre` y `radar`). Ese archivo está protegido en el revisor de la auto-fusión: la PR que lo cambia la fusiona Kevin, así que su fusión es su «Sí».
4. Con **2 corridas reales en verde** de un flujo, Kevin **pausa (no borra)** su tarea de Claude en claude.ai (Tareas programadas → la tarea → desactivar). Mientras se solapan (1 o 2 días) las dos escriben: las líneas del cierre sin Claude llevan «(cierre sin Claude)» y las del radar «(sin Claude)» para distinguirlas. Ojo: hay un solo «Top 5 de hoy» en `fuentes-candidatas.md`, así que el que corre después pisa el del otro; las secciones del día quedan las dos.

Apagar un flujo: su `activo: false` (o el de arriba para los tres). Volver a la tarea de Claude: reactivarla.

**Verde y rojo.** Termina en verde lo que se arregla solo: Gemini sin cupo («sin lectura hoy»), una fuente caída, un push rechazado porque otro flujo subió antes (5 intentos; si no, se reintenta en la corrida siguiente, con un `::warning::`). Termina en **rojo** (GitHub te avisa por correo) lo que no se arregla solo: un push sin permiso (rama protegida, token sin escritura) y un aviso del radar que no se pudo abrir.

## Alertas y avisos

- Las alertas rojas (retiro, strike, aviso de cuenta, clave expuesta) las sigue abriendo la fábrica como issue `alerta-roja`: llegan por correo o por la app de GitHub, ya no como notificación de Claude.
- El radar avisa con un issue `radar`. El vigilante y el cierre no abren issues.
- El Cuartel General lee el cierre en `estado/cierre-diario.md` de este repo (público): desde Actions no se escribe en `cuartel-general`.

## Costos

- GitHub Actions: ~1 minuto por corrida de cada flujo (unas 75 corridas al día, casi todas salen en segundos). El repo es público: sin tope. **Si vuelve a ser privado**, cuentan (unos 2,250 minutos al mes, más que todo el tope gratis de 2,000): sumados a la fábrica, el contador de la fábrica pondría `PAUSA` sola al pasar 2,400. Antes de volverlo privado hay que espaciar estos flujos (o apagarlos).
- Buffer: el cierre hace 1 o 2 llamadas al día con la clave de la fábrica (tope de 6). El vigilante y el radar no llaman a Buffer.
- Gemini: hasta 4 llamadas al día (1 del cierre, hasta 3 del radar), primero los modelos -lite (500 al día).
- YouTube: 2 llamadas al día (token y estadísticas), de una cuota de 10,000 unidades.

## Qué se pierde frente a las tareas de Claude

- **Vigilante:** los arreglos chicos a criterio (un archivo de estado, una fuente gastada sin razón): ahora sólo relanza y anota el porqué; el arreglo queda para una sesión del Project. Ya no mira la cola de Buffer (la fábrica la revisa en cada ciclo).
- **Cierre:** el análisis fino de las 3 líneas (ahora son números con plantilla; la interpretación sólo viene en la lección y la propuesta de Gemini, que pueden salir «sin lectura hoy») y la actualización de `estado/proyectos/clips.md` en `cuartel-general`.
- **Radar:** las búsquedas web (artículos, blogs, TwitchMetrics), la lectura del brief de cada campaña (idioma, logo, música, audiencia): el Top 5 sólo filtra por el título; y la búsqueda de reclamos de derechos (Gemini gratis ya no busca en Google), así que `config/vetados.yml` ya no se actualiza solo: los reclamos sobre nuestras publicaciones los sigue vetando la fábrica (`fabrica/retiros.py`).
