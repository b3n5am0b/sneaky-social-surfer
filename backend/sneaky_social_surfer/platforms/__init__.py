"""Low-level platform clients, ported from the Sneaky Social Surfer CLI POC.

Each module here knows one platform's authentication, payload shapes and
pagination, and nothing about Sneaky Social Surfer's database, API or item schema. The
adapters in ``sneaky_social_surfer.adapters`` are the only callers; everything above them
sees the generic ``DiscoveredItem`` shape instead.

Changes made while porting from the CLI POC:

* ``AuthError`` moved out of the Facebook session module into
  ``sneaky_social_surfer.errors``, and split into the rate-limit / challenge / schema cases
  the fetch pipeline has to treat differently.
* ``facebook_following`` is new: the CLI POC had no notion of walking the
  accounts you follow, which is where most Facebook discovery now comes from.
* ``facebook_reels`` gained ``fetch_reels`` (a creator with no reels is an
  ordinary result when walking a list, not an error) and learned to address
  vanity-less ``profile.php?id=N`` accounts.
* Nothing else. The discovery and parsing logic is the expensive, verified part
  and is deliberately unchanged -- see ``FINDINGS.md``.
"""
