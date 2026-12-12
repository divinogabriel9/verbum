-- Allow Mass leaflet PDFs in user-uploads (practice-leaflets/ + generated/).
update storage.buckets
set allowed_mime_types = array[
  'image/png',
  'image/jpeg',
  'image/webp',
  'image/gif',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  'application/zip',
  'audio/mpeg',
  'audio/mp3',
  'video/mp4',
  'application/json',
  'text/plain',
  'application/pdf'
]
where id = 'user-uploads';
