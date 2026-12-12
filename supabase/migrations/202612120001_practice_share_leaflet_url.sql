-- Optional A4 leaflet link for practice shares created from Mass Builder.

alter table public.choir_practice_shares
  add column if not exists leaflet_url text not null default '';

comment on column public.choir_practice_shares.leaflet_url is
  'Optional Mass leaflet (A4) URL when this practice share was created from a Mass Builder generation.';
