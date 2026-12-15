"""The platform adapter registry.

Everything above this package is platform-agnostic: it asks the registry for an
adapter by name and then only ever calls ``check``, ``discover`` and
``download``.

X and TikTok are absent on purpose. Both have working discovery in the CLI POC
and neither needs a new concept to fit this interface, but X's timeline schema
churns and TikTok cannot reach the real For You feed without the signed request
parameters it does not generate (FINDINGS.md sections 16 and 17).
"""

from ..config import PLATFORMS
from .facebook import FacebookAdapter
from .instagram import InstagramAdapter
from .reddit import RedditAdapter
from .youtube import YouTubeAdapter

ADAPTER_CLASSES = {
    'reddit': RedditAdapter,
    'instagram': InstagramAdapter,
    'facebook': FacebookAdapter,
    'youtube': YouTubeAdapter,
}


class Registry:
    """Keeps one adapter instance per platform for the life of the process.

    Instances are long-lived so their sessions -- and the persisted-query ids
    those sessions resolved -- survive between fetch runs.
    """

    def __init__(self, settings, cookie_store):
        self._adapters = {
            name: cls(settings, cookie_store)
            for name, cls in ADAPTER_CLASSES.items()
            if name in PLATFORMS
        }

    def __contains__(self, platform):
        return platform in self._adapters

    def __iter__(self):
        return iter(self._adapters.values())

    @property
    def names(self):
        return tuple(self._adapters)

    def get(self, platform):
        try:
            return self._adapters[platform]
        except KeyError:
            raise KeyError(
                f'No adapter for "{platform}". Known platforms: '
                f'{", ".join(self._adapters)}.') from None
