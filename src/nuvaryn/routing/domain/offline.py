"""Offline mode refusal."""


class OfflineRefusal(Exception):
    """models.offline is set: no request may reach a provider."""
