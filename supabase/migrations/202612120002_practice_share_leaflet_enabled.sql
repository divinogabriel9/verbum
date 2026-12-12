-- Leader on/off for sharing the A4 Mass leaflet on a practice link.

alter table public.choir_practice_shares
  add column if not exists leaflet_enabled boolean not null default true;

comment on column public.choir_practice_shares.leaflet_enabled is
  'When false, choir guests do not see/open the attached A4 leaflet; leaders can still toggle it back on.';
