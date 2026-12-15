"""Media retrieval.

Existing, well-maintained tools do the hard work:

* videos and reels -> ``yt-dlp`` (handles Facebook's DASH manifests and
  signed CDN URLs, and is updated when Facebook changes things)
* photos           -> direct CDN fetch of the URL already present in the feed
                      payload, with ``gallery-dl`` as a fallback for posts
                      whose images the feed did not inline
* links            -> metadata only; the external article itself is not fetched
"""

import logging
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .session import USER_AGENT
from .store import safe_name

log = logging.getLogger(__name__)

YTDLP = shutil.which('yt-dlp')
GALLERY_DL = shutil.which('gallery-dl')
FFMPEG = shutil.which('ffmpeg')

# Facebook serves reels as progressive `sd`/`hd` (audio included, ~720p) plus
# higher-resolution DASH video-only streams. Merging DASH video with its audio
# track needs ffmpeg; without it the progressive stream is the only option that
# yields a file with sound.
FORMAT_WITH_FFMPEG = 'bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/best'
FORMAT_NO_FFMPEG = 'best[ext=mp4]/best'


class Downloader:
    def __init__(self, vault, cookie_path, timeout=300, prefer_gallery_dl=False,
                 referer='https://www.facebook.com/'):
        self.vault = vault
        self.cookie_path = str(cookie_path)
        self.timeout = timeout
        self.prefer_gallery_dl = prefer_gallery_dl
        # CDN hosts reject media requests whose Referer is not the owning site.
        self.referer = referer

    # -- helpers ---------------------------------------------------------

    def _run(self, argv, label):
        """Run an external downloader. Cookie contents are never logged."""
        log.info('%s: %s', label, ' '.join(
            a if a != self.cookie_path else '<cookies.txt>' for a in argv[:6]))
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return False, f'{label} timed out after {self.timeout}s'
        except FileNotFoundError:
            return False, f'{label} is not installed'
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or '').strip().splitlines()
            tail = err[-1] if err else f'exit {proc.returncode}'
            return False, f'{label} failed: {tail[:220]}'
        return True, None

    @staticmethod
    def _sniff_ext(data, content_type=''):
        """Pick a file extension from the bytes themselves, not the URL.

        Facebook serves JPEG from URLs containing '.png', so trusting the URL
        produces files whose extension contradicts their content.
        """
        if data[:3] == b'\xff\xd8\xff':
            return '.jpg'
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            return '.png'
        if data[:6] in (b'GIF87a', b'GIF89a'):
            return '.gif'
        if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
            return '.webp'
        if data[4:8] == b'ftyp':
            return '.mp4'
        return {'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif',
                'image/webp': '.webp', 'video/mp4': '.mp4'}.get(
                    (content_type or '').split(';')[0].strip(), '.jpg')

    def _fetch(self, url):
        """Fetch bytes. Returns (data, content_type, error)."""
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Referer': self.referer,
        })
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                if resp.getcode() != 200:
                    return None, '', f'HTTP {resp.getcode()}'
                data = resp.read()
                ctype = resp.headers.get('Content-Type') or ''
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            return None, '', str(getattr(exc, 'reason', exc))[:160]
        if not data:
            return None, '', 'empty response'
        return data, ctype, None

    # -- per-type ---------------------------------------------------------

    def download_video(self, item, video):
        """Reels and videos via yt-dlp."""
        if not YTDLP:
            return {'ok': False, 'kind': 'video', 'error': 'yt-dlp not installed'}
        url = video.get('url') or item.get('permalink')
        if not url:
            return {'ok': False, 'kind': 'video', 'error': 'no video URL'}

        stem = f"{safe_name(item.get('post_id'), 'post')}_{safe_name(video.get('id'), 'vid')}"
        out_tmpl = str(self.vault.media_path(item, stem + '.%(ext)s'))
        argv = [
            YTDLP, '--cookies', self.cookie_path,
            '--no-warnings', '--no-progress', '--no-playlist',
            '--retries', '3', '--socket-timeout', '30',
            '-f', FORMAT_WITH_FFMPEG if FFMPEG else FORMAT_NO_FFMPEG,
        ]
        if FFMPEG:
            argv += ['--merge-output-format', 'mp4']
        argv += ['-o', out_tmpl, url]
        ok, err = self._run(argv, 'yt-dlp')
        if not ok:
            return {'ok': False, 'kind': 'video', 'url': url, 'error': err}

        produced = sorted(Path(out_tmpl).parent.glob(stem + '.*'))
        if not produced:
            return {'ok': False, 'kind': 'video', 'url': url,
                    'error': 'yt-dlp reported success but produced no file'}
        path = produced[0]
        return {'ok': True, 'kind': 'video', 'url': url, 'tool': 'yt-dlp',
                'path': str(path.relative_to(self.vault.root)), 'bytes': path.stat().st_size}

    def download_photo(self, item, photo, index=0):
        """Photos straight from the CDN URL already in the feed payload."""
        url = photo.get('image_url')
        if not url:
            return {'ok': False, 'kind': 'photo', 'error': 'no image URL'}
        data, ctype, err = self._fetch(url)
        if err:
            return {'ok': False, 'kind': 'photo', 'url': url, 'error': err}

        post = safe_name(item.get('post_id'), 'post')
        ext = self._sniff_ext(data, ctype)
        name = f"{post}_{index}_{safe_name(photo.get('id'), 'img')}{ext}"
        dest = self.vault.media_path(item, name)
        dest.write_bytes(data)
        return {'ok': True, 'kind': 'photo', 'tool': 'direct',
                'path': str(dest.relative_to(self.vault.root)), 'bytes': dest.stat().st_size}

    def download_video_cdn(self, item, video, index=0):
        """Fetch a video straight from its CDN URL.

        Used for carousel/album children: pointing yt-dlp at the post page would
        make it re-resolve the whole carousel for every child.
        """
        url = video.get('cdn_url')
        if not url:
            # No direct URL recorded (e.g. Facebook items) -- let yt-dlp try.
            return self.download_video(item, video)
        data, ctype, err = self._fetch(url)
        if err:
            return {'ok': False, 'kind': 'video', 'url': url, 'error': err}

        post = safe_name(item.get('post_id'), 'post')
        ext = self._sniff_ext(data, ctype)
        name = f"{post}_{index}_{safe_name(video.get('id'), 'vid')}{ext}"
        dest = self.vault.media_path(item, name)
        dest.write_bytes(data)
        return {'ok': True, 'kind': 'video', 'tool': 'direct', 'url': url,
                'path': str(dest.relative_to(self.vault.root)), 'bytes': dest.stat().st_size}

    def download_album_videos(self, item):
        """Fetch every video inside a carousel in one yt-dlp pass.

        The CDN URLs embedded in the feed payload are capped at the progressive
        rendition (commonly 720p); yt-dlp sees the higher-resolution DASH
        renditions. Photo children of the carousel have no video formats and are
        skipped via --ignore-errors.
        """
        if not YTDLP:
            return {'ok': False, 'kind': 'video', 'error': 'yt-dlp not installed'}
        url = item.get('permalink')
        if not url:
            return {'ok': False, 'kind': 'video', 'error': 'no permalink'}

        stem = f"{safe_name(item.get('post_id'), 'post')}_c"
        out_tmpl = str(self.vault.media_path(item, stem + '%(playlist_index)s.%(ext)s'))
        argv = [
            YTDLP, '--cookies', self.cookie_path,
            '--no-warnings', '--no-progress', '--ignore-errors', '--yes-playlist',
            '--retries', '3', '--socket-timeout', '30',
            '-f', FORMAT_WITH_FFMPEG if FFMPEG else FORMAT_NO_FFMPEG,
        ]
        if FFMPEG:
            argv += ['--merge-output-format', 'mp4']
        argv += ['-o', out_tmpl, url]
        # --ignore-errors makes yt-dlp exit non-zero when the photo children
        # fail, so judge success by what landed on disk instead.
        self._run(argv, 'yt-dlp')

        produced = sorted(p for p in Path(out_tmpl).parent.glob(stem + '*')
                          if p.is_file())
        if not produced:
            return {'ok': False, 'kind': 'video', 'url': url,
                    'error': 'yt-dlp produced no carousel video files'}
        return {'ok': True, 'kind': 'video', 'url': url, 'tool': 'yt-dlp',
                'path': str(produced[0].relative_to(self.vault.root)),
                'file_count': len(produced),
                'bytes': sum(p.stat().st_size for p in produced)}

    def download_via_gallery_dl(self, item):
        """Fallback/complement for photo posts and albums."""
        if not GALLERY_DL:
            return {'ok': False, 'kind': 'album', 'error': 'gallery-dl not installed'}
        url = item.get('permalink')
        if not url:
            return {'ok': False, 'kind': 'album', 'error': 'no permalink'}
        dest_dir = self.vault.media_path(item, safe_name(item.get('post_id'), 'post'))
        Path(dest_dir).mkdir(parents=True, exist_ok=True)
        argv = [
            GALLERY_DL, '--cookies', self.cookie_path,
            '--quiet', '--no-colors',
            '--dest', str(dest_dir), url,
        ]
        ok, err = self._run(argv, 'gallery-dl')
        if not ok:
            return {'ok': False, 'kind': 'album', 'url': url, 'error': err}
        files = [p for p in Path(dest_dir).rglob('*') if p.is_file()]
        if not files:
            return {'ok': False, 'kind': 'album', 'url': url, 'error': 'no files produced'}
        return {'ok': True, 'kind': 'album', 'tool': 'gallery-dl',
                'path': str(Path(dest_dir).relative_to(self.vault.root)),
                'file_count': len(files),
                'bytes': sum(p.stat().st_size for p in files)}

    # -- dispatch ---------------------------------------------------------

    def download_item(self, item):
        """Download everything retrievable for one feed item."""
        results = []
        itype = item.get('type')

        videos = item.get('videos') or []
        if itype == 'album' and videos:
            # One pass covers every video child at its best available rendition.
            result = self.download_album_videos(item)
            if not result.get('ok') and not YTDLP:
                result = None
                for i, video in enumerate(videos):
                    results.append(self.download_video_cdn(item, video, i))
            if result is not None:
                results.append(result)
        else:
            for video in videos:
                results.append(self.download_video(item, video))

        if itype in ('photo', 'album') and self.prefer_gallery_dl:
            results.append(self.download_via_gallery_dl(item))
        else:
            for i, photo in enumerate(item.get('photos') or []):
                results.append(self.download_photo(item, photo, i))

        if itype == 'link' and not results:
            results.append({'ok': False, 'kind': 'link',
                            'url': (item.get('links') or [{}])[0].get('url'),
                            'error': 'link posts are recorded as metadata only'})
        if itype == 'text' and not results:
            results.append({'ok': False, 'kind': 'text',
                            'error': 'text-only post; nothing to download'})
        return results
