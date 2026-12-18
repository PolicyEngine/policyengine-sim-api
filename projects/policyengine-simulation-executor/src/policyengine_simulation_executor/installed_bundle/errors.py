"""Errors raised while resolving the API v2 PolicyEngine.py bundle."""


class InstalledBundleError(ValueError):
    """The selected PolicyEngine.py bundle cannot define a v2 worker."""
