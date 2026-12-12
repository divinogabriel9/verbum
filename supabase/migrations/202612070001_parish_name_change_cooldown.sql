-- Track last parish name *change* (not the initial submit lock) for a 30-day cooldown.

alter table public.parishes
  add column if not exists community_name_changed_at timestamptz;

alter table public.church_profiles
  add column if not exists community_name_changed_at timestamptz;

comment on column public.parishes.community_name_changed_at is
  'Set when the parish name is changed after approval; used for the 30-day rename cooldown.';
