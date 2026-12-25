"""API key fragments: only the last 4 characters of a key ever leave the server."""

import re

KEY_PATTERN = re.compile(r"[A-Za-z0-9_\-.]{8,256}")


def fragment(value):
    return None if not value else "…" + value[-4:]
