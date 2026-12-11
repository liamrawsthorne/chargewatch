"""Charger ids shared by the page data and the charger pages."""

import re


def charger_id(feed, ref):
    """A file-name-safe id, e.g. cps-52118."""
    return f"{feed}-{re.sub(r'[^A-Za-z0-9_-]', '_', str(ref))}"
