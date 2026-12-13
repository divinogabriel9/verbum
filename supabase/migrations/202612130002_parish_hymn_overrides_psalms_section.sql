-- Allow Psalms as a parish hymn override / parish-original section.
-- App catalog already includes psalms; the old check rejected those saves.

alter table public.parish_hymn_overrides
  drop constraint if exists parish_hymn_overrides_section_check;

alter table public.parish_hymn_overrides
  add constraint parish_hymn_overrides_section_check
    check (section in (
      'entrance',
      'offertory',
      'communion',
      'recessional',
      'meditation',
      'psalms'
    ));
