"""Evidence files: what an agent read a figure from (page text, a screenshot), kept in the data directory by content
hash, never overwritten, never in the ledger itself (rows keep the hash and the path)."""

import base64
import binascii
import hashlib
from datetime import datetime, timezone
from pathlib import Path

MAX_TEXT = 500_000           # characters
MAX_IMAGE = 8_000_000        # bytes, decoded
IMAGE_TYPES = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg", b"RIFF": "webp"}


class EvidenceError(ValueError):
    pass


class EvidenceStore:
    def __init__(self, data_dir):
        self.root = Path(data_dir)

    def _keep(self, data, extension, kind):
        digest = hashlib.sha256(data).hexdigest()
        relative = Path("evidence") / datetime.now(timezone.utc).strftime("%Y") / f"{digest}.{extension}"
        existing = next((self.root / "evidence").glob(f"*/{digest}.{extension}"), None) if (self.root / "evidence").is_dir() else None
        if existing is not None:
            relative = existing.relative_to(self.root)
        else:
            target = self.root / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            staging = target.with_suffix(target.suffix + ".part")
            staging.write_bytes(data)
            staging.chmod(0o600)
            staging.rename(target)
        return {"sha256": digest, "path": str(relative), "kind": kind, "bytes": len(data)}

    def save(self, text=None, image_base64=None):
        """Keep what was given; returns [{sha256, path, kind, bytes}] (empty when nothing was given)."""
        kept = []
        if text:
            if len(text) > MAX_TEXT:
                raise EvidenceError(f"The evidence text is longer than {MAX_TEXT:,} characters; send the relevant part")
            kept.append(self._keep(text.encode(), "txt", "text"))
        if image_base64:
            try:
                data = base64.b64decode(image_base64.split(",", 1)[-1], validate=True)
            except (binascii.Error, ValueError):
                raise EvidenceError("The screenshot is not valid base64") from None
            if len(data) > MAX_IMAGE:
                raise EvidenceError("The screenshot is larger than 8 MB")
            extension = next((ext for magic, ext in IMAGE_TYPES.items() if data.startswith(magic)), None)
            if extension is None:
                raise EvidenceError("The screenshot must be a PNG, JPEG or WebP image")
            kept.append(self._keep(data, extension, "screenshot"))
        return kept
