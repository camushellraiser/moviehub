# MovieHub — análisis detallado de tiempos (V2)

El agente analiza una sola vez la actividad de voz del audio con FFmpeg/WebRTC VAD local. Compara el ajuste general, ventanas superpuestas de 30 s cada 15 s y cada bloque SRT medible. Busca indicios de desfases locales, bloques con poca coincidencia de voz y huecos con posible voz. Un resultado verde requiere suficiente cobertura y ausencia de anomalías claras; no certifica la traducción, el texto, la presencia de todos los diálogos ni la pista reproducida en Plex. Ruido, música, subtítulos de letreros y otras pistas de audio pueden producir alertas. Los tiempos de los tramos son aproximados.

La solicitud manual puede aplicar un ajuste general o local si varias ventanas independientes concuerdan, el candidato no degrada los bloques y supera una segunda comprobación con la misma actividad de voz. No se adivinan correcciones de bloques aislados. Ante dudas se conserva el original. Las comprobaciones automáticas de películas futuras siguen siendo de solo lectura. El agente conserva respaldos, valida la identidad HP/NAS y no altera tareas activas de BitComet ni textos o archivos de video.

Instalación sobre el agente de sincronización V1 mediante install-subtitle-sync-v2.ps1: comprueba los hashes de la instalación, utiliza las dependencias ya instaladas, ejecuta pruebas, respalda el módulo y reinicia la tarea con reversión si no permanece activa. Las películas comprobadas con V1 pueden reanalizarse desde Historial; sus resultados antiguos no se presentan como comprobación detallada.

Pruebas: python -m unittest test_subtitle_sync test_moviehub_subsync. Incluyen desfase fijo, deriva, desfase subsegundo, anomalía breve, bloques aislados, posibles omisiones, silencio, preservación de texto y respaldo. Las pruebas son sintetizadas; no sustituyen una evaluación con la película real.


## V3 — integridad y reconstrucción desde un respaldo verificado

MovieHub compara tiempos exteriores, cadenas contiguas, proporción de bloques y compresión de palabras antes de aceptar un SRT español nativo. No presupone correspondencia uno a uno: subtítulos SDH o traducciones con divisiones distintas pueden ser válidos. Las anomalías sin referencia suficiente quedan en revisión. Solo la evidencia repetida de colapso, en una referencia con tiempos compatibles, habilita regeneración.

Si hay un SRT inglés seleccionado para una descarga nueva, un español corrupto se aparta del flujo normal: se traduce el original inglés, se verifica cada bloque y tiempo, y el diario de retiro conserva el español defectuoso antes de reemplazarlo. El video nunca se modifica. Si la película ya está en el historial, «Verificar y reparar subtítulos» usa el ZIP exacto del NAS, validado por identidad de video y SHA-256. La traducción se prepara en estado privado, comparte el traductor y los checkpoints existentes y deja intactos los archivos hasta completar el control de calidad. Las comprobaciones automáticas del historial siguen siendo de solo lectura. Una reparación explícita puede reconstruir todo el SRT; preserva el original inglés, el SRT defectuoso, el historial y la integridad del NAS. Si la traducción o la comprobación falla, queda en revisión y se puede reintentar sin perder progreso.

Esta validación no certifica que cada frase corresponda semánticamente al audio ni que un SRT alternativo de distinta edición sea compatible. No se descargan subtítulos nuevos ni se usan modelos/APIs adicionales al traductor existente.
