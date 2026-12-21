-- Supabase SQL Editor: only inventory; filesystem work is performed by HP.
-- Includes all MovieHub history records, even if HP no longer has the movie.
select
    h.title,
    h.quality,
    h.subtitle_status,
    h.subtitle_done,
    h.subtitle_total,
    h.processed_at,
    s.sync_status as nas_status,
    h.device_id,
    h.history_id,
    case
      when h.subtitle_status in ('spanish', 'replaced')
        then 'CANDIDATA: verificar espanol real en NAS y archivar ingles'
      else 'VERIFICAR: conservar ingles si falta espanol valido'
    end as archivo_ingles
from public.moviehub_history h
left join public.moviehub_sync s
  on s.device_id = h.device_id
 and s.history_id = h.history_id
order by h.processed_at desc nulls last, h.title;
