"""Media retrieval shared by every adapter.

Division of labour, unchanged from the CLI POC because it is the part that was
verified to work:

* video  -> ``yt-dlp`` pointed at the **post permalink**, never at a CDN URL
            from the payload. Payload URLs are the progressive rendition, or
            video-only, or empty, on every platform tested.
* photo  -> a direct fetch of the CDN URL the payload already carries, with a
            Referer the CDN will accept.

Every file is then identified by its magic bytes and deleted if the content
does not match the media kind that was requested.
"""

import json
import logging
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from .cookies import redact
from .sniff import extension_for, matches_kind, sniff_bytes, sniff_file
from .types import DownloadedFile

log = logging.getLogger(__name__)

YTDLP = shutil.which('yt-dlp')
FFMPEG = shutil.which('ffmpeg')
FFPROBE = shutil.which('ffprobe')

# Platforms serve video as progressive sd/hd (audio included, ~720p) plus
# higher-resolution DASH video-only streams. Merging DASH video with its audio
# needs ffmpeg; without it the progressive stream is the only option that
# yields a file with sound, which is why ffmpeg is a hard requirement.
FORMAT_WITH_FFMPEG = 'bestvideo[ext=mp4]+bestaudio/best[ext=mp4]/best'
FORMAT_NO_FFMPEG = 'best[ext=mp4]/best'

UNSAFE_RE = re.compile(r'[^A-Za-z0-9._-]+')

USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Safari/537.36')

MAX_PHOTO_BYTES = 64 * 1024 * 1024


class DownloadError(RuntimeError):
    """One media file could not be retrieved, or arrived as the wrong thing."""


def safe_name(value, fallback='item', maxlen=60):
    cleaned = UNSAFE_RE.sub('_', str(value or '')).strip('_')
    return (cleaned or fallback)[:maxlen]


def probe(path):
    """Best-effort (width, height, duration) for a video via ffprobe."""
    if not FFPROBE:
        return None, None, None
    argv = [FFPROBE, '-v', 'error', '-print_format', 'json',
            '-show_entries', 'format=duration:stream=width,height,codec_type', str(path)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        data = json.loads(proc.stdout or '{}')
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return None, None, None
    width = height = None
    for stream in data.get('streams') or []:
        if stream.get('codec_type') == 'video':
            width, height = stream.get('width'), stream.get('height')
            break
    duration = (data.get('format') or {}).get('duration')
    try:
        duration = round(float(duration), 3) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    return width, height, duration


class MediaFetcher:
    """Downloads one item's media into a per-item directory.

    ``vault_root`` is the directory stored paths are relative to; ``dest_dir``
    must live underneath it.
    """

    def __init__(self, vault_root, cookie_path, referer, timeout=300,
                 max_video_mb=300, max_video_seconds=1200, max_height=None):
        self.vault_root = Path(vault_root)
        self.cookie_path = str(cookie_path)
        # CDN hosts reject media requests whose Referer is not the owning site.
        self.referer = referer
        self.timeout = timeout
        self.max_video_mb = max_video_mb
        # None lifts the duration cap entirely -- see _ytdlp_argv.
        self.max_video_seconds = max_video_seconds
        self.max_height = max_height

    @property
    def format_selector(self):
        if not self.max_height:
            return FORMAT_WITH_FFMPEG if FFMPEG else FORMAT_NO_FFMPEG
        # A height cap is the difference between a watchable few hundred MB and
        # a 4K upload nobody asked for; for long video it matters more than the
        # size cap, which only ever truncates.
        cap = f'[height<=?{self.max_height}]'
        if FFMPEG:
            return (f'bestvideo{cap}[ext=mp4]+bestaudio/'
                    f'best{cap}[ext=mp4]/best{cap}/best')
        return f'best{cap}[ext=mp4]/best{cap}/best'

    # -- helpers ---------------------------------------------------------

    def _rel(self, path):
        return str(Path(path).relative_to(self.vault_root))

    def _run(self, argv, label):
        """Run an external downloader. Returns (ok, error, output).

        Cookie paths are redacted from everything this logs or returns.
        """
        log.info('%s %s', label, redact(' '.join(argv[:8]), self.cookie_path))
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return False, f'{label} timed out after {self.timeout}s', ''
        except FileNotFoundError:
            return False, f'{label} is not installed', ''
        output = redact(f'{proc.stdout}\n{proc.stderr}', self.cookie_path)
        if proc.returncode != 0:
            lines = (proc.stderr or proc.stdout or '').strip().splitlines()
            tail = lines[-1] if lines else f'exit {proc.returncode}'
            return False, f'{label} failed: {redact(tail, self.cookie_path)[:220]}', output
        return True, None, output

    def _verify(self, path, kind):
        """Keep the file only if its bytes are the kind we asked for."""
        size = path.stat().st_size
        if size == 0:
            path.unlink(missing_ok=True)
            raise DownloadError(f'{path.name} came back empty')
        mime = sniff_file(path)
        if not matches_kind(mime, kind):
            path.unlink(missing_ok=True)
            raise DownloadError(
                f'expected {kind} but the downloaded bytes are {mime}; '
                'the post probably has no such stream')
        return mime, size

    def _ytdlp_argv(self, out_tmpl, playlist):
        argv = [
            YTDLP, '--cookies', self.cookie_path,
            '--no-warnings', '--no-progress',
            '--retries', '3', '--socket-timeout', '30',
            '--referer', self.referer,
            # Reddit and Facebook both carry posts that merely *link* to an
            # hour-long upload elsewhere; yt-dlp follows them happily.
            '--max-filesize', f'{self.max_video_mb}M',
            '-f', self.format_selector,
        ]
        if self.max_video_seconds:
            # Absent on an on-demand fetch: somebody asked for this exact
            # video, so its length is the point rather than a mistake.
            argv += ['--match-filter', f'duration<?{self.max_video_seconds}']
        if FFMPEG:
            argv += ['--merge-output-format', 'mp4']
        argv += ['--yes-playlist', '--ignore-errors'] if playlist else ['--no-playlist']
        return argv + ['-o', out_tmpl]

    def _explain_empty(self, output):
        """Say *why* yt-dlp exited cleanly without writing anything.

        It exits 0 when a download is skipped by --max-filesize or
        --match-filter, so "no file" is a normal outcome that deserves an
        honest message rather than a mystery failure.
        """
        lowered = (output or '').lower()
        if 'max-filesize' in lowered or 'larger than' in lowered:
            return f'video is larger than the {self.max_video_mb} MB per-file cap'
        if 'does not pass filter' in lowered or 'skipping' in lowered:
            cap = (f'{self.max_video_seconds // 60} minute'
                   if self.max_video_seconds >= 60 else f'{self.max_video_seconds} second')
            return f'video is longer than the {cap} cap, or had no downloadable format'
        return 'yt-dlp reported success but produced no file'

    # -- public ----------------------------------------------------------

    def fetch_video(self, page_url, dest_dir, stem, ref=None):
        """One video, via yt-dlp against the post page."""
        if not YTDLP:
            raise DownloadError('yt-dlp is not installed')
        if not page_url:
            raise DownloadError('no page URL for this video')
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_tmpl = str(dest_dir / f'{stem}.%(ext)s')

        ok, err, output = self._run(
            self._ytdlp_argv(out_tmpl, playlist=False) + [page_url], 'yt-dlp')
        if not ok:
            raise DownloadError(err)
        produced = sorted(p for p in dest_dir.glob(f'{stem}.*') if p.is_file())
        if not produced:
            raise DownloadError(self._explain_empty(output))
        path = produced[0]
        mime, size = self._verify(path, 'video')
        width, height, duration = probe(path)
        return DownloadedFile(
            kind='video', path=self._rel(path), bytes=size, mime=mime,
            width=width or (ref.width if ref else None),
            height=height or (ref.height if ref else None),
            duration=duration if duration is not None else (ref.duration if ref else None),
            position=ref.position if ref else 0,
        )

    def fetch_album_videos(self, page_url, dest_dir, stem, start_position=0):
        """Every video inside a carousel, in one yt-dlp pass.

        A per-child pass would make yt-dlp re-resolve the whole carousel each
        time; photo children have no video formats and are skipped by
        --ignore-errors, which also means the exit code cannot be trusted here.
        """
        if not YTDLP:
            raise DownloadError('yt-dlp is not installed')
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_tmpl = str(dest_dir / f'{stem}_%(playlist_index)s.%(ext)s')
        _, _, output = self._run(
            self._ytdlp_argv(out_tmpl, playlist=True) + [page_url], 'yt-dlp')

        produced = sorted(p for p in dest_dir.glob(f'{stem}_*') if p.is_file())
        if not produced:
            raise DownloadError(self._explain_empty(output))
        files = []
        for offset, path in enumerate(produced):
            mime, size = self._verify(path, 'video')
            width, height, duration = probe(path)
            files.append(DownloadedFile(
                kind='video', path=self._rel(path), bytes=size, mime=mime,
                width=width, height=height, duration=duration,
                position=start_position + offset,
            ))
        return files

    def fetch_photo(self, url, dest_dir, stem, ref=None):
        """One photo, straight from the CDN URL in the payload."""
        if not url:
            raise DownloadError('no image URL for this photo')
        req = urllib.request.Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Referer': self.referer,
        })
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                if resp.getcode() != 200:
                    raise DownloadError(f'HTTP {resp.getcode()} fetching a photo')
                data = resp.read(MAX_PHOTO_BYTES + 1)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            raise DownloadError(str(getattr(exc, 'reason', exc))[:160]) from exc
        if not data:
            raise DownloadError('the CDN returned an empty photo')
        if len(data) > MAX_PHOTO_BYTES:
            raise DownloadError('photo exceeds the 64 MB sanity limit')

        mime = sniff_bytes(data)
        if not matches_kind(mime, 'photo'):
            raise DownloadError(
                f'expected an image but the CDN returned {mime}')
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = dest_dir / f'{stem}{extension_for(mime)}'
        path.write_bytes(data)
        return DownloadedFile(
            kind='photo', path=self._rel(path), bytes=len(data), mime=mime,
            width=ref.width if ref else None, height=ref.height if ref else None,
            # An image has no duration of its own; a poster carries the one its
            # video was discovered with, so keep whatever the ref brought.
            duration=ref.duration if ref else None,
            position=ref.position if ref else 0,
        )
