"""File-type detection from magic bytes.

A zero exit code proves nothing. The CLI POC hit this three times: Facebook
served JPEG from URLs ending ``.png``, and TikTok wrote an ``.mp3`` after a
"successful" yt-dlp run because the post had no video stream at all. So every
downloaded file is identified by its first bytes and rejected if the content
does not match the media kind that was asked for.
"""

from pathlib import Path

# (offset, signature, mime). Checked in order.
SIGNATURES = (
    (0, b'\xff\xd8\xff', 'image/jpeg'),
    (0, b'\x89PNG\r\n\x1a\n', 'image/png'),
    (0, b'GIF87a', 'image/gif'),
    (0, b'GIF89a', 'image/gif'),
    (0, b'BM', 'image/bmp'),
    (0, b'\x1a\x45\xdf\xa3', 'video/webm'),
    (0, b'\x00\x00\x01\xba', 'video/mpeg'),
    (0, b'ID3', 'audio/mpeg'),
    (0, b'OggS', 'audio/ogg'),
    (0, b'fLaC', 'audio/flac'),
)

# ISO base-media brands, read from bytes 8..12 after the 'ftyp' box tag.
ISOBMFF_BRANDS = {
    b'qt  ': 'video/quicktime',
    b'M4A ': 'audio/mp4',
    b'avif': 'image/avif',
    b'avis': 'image/avif',
    b'heic': 'image/heic',
    b'heix': 'image/heic',
    b'mif1': 'image/heif',
}

HEAD_BYTES = 32


def sniff_bytes(data: bytes) -> str:
    """Return a mime type for these leading bytes, or 'application/octet-stream'."""
    if not data:
        return 'application/octet-stream'
    for offset, sig, mime in SIGNATURES:
        if data[offset:offset + len(sig)] == sig:
            return mime
    if data[:4] == b'RIFF':
        if data[8:12] == b'WEBP':
            return 'image/webp'
        if data[8:12] == b'AVI ':
            return 'video/x-msvideo'
        if data[8:12] == b'WAVE':
            return 'audio/wav'
    if data[4:8] == b'ftyp':
        return ISOBMFF_BRANDS.get(data[8:12], 'video/mp4')
    if data[:3] == b'\xff\xfb' or data[:2] == b'\xff\xf3':
        return 'audio/mpeg'
    head = data[:HEAD_BYTES].lstrip().lower()
    if head.startswith(b'<!doctype html') or head.startswith(b'<html'):
        return 'text/html'
    if head.startswith(b'{') or head.startswith(b'['):
        return 'application/json'
    return 'application/octet-stream'


def sniff_file(path: Path) -> str:
    with open(path, 'rb') as fh:
        return sniff_bytes(fh.read(HEAD_BYTES))


def matches_kind(mime: str, kind: str) -> bool:
    """Does this mime type satisfy a 'video' or 'photo' media reference?"""
    if kind == 'video':
        return mime.startswith('video/')
    if kind == 'photo':
        return mime.startswith('image/')
    return False


def extension_for(mime: str, fallback='.bin') -> str:
    return {
        'image/jpeg': '.jpg',
        'image/png': '.png',
        'image/gif': '.gif',
        'image/webp': '.webp',
        'image/avif': '.avif',
        'image/heic': '.heic',
        'image/heif': '.heif',
        'image/bmp': '.bmp',
        'video/mp4': '.mp4',
        'video/webm': '.webm',
        'video/quicktime': '.mov',
        'video/mpeg': '.mpeg',
        'video/x-msvideo': '.avi',
    }.get(mime, fallback)
