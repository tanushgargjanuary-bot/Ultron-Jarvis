"""Browser-to-artifact: source-grounded saves with a provenance manifest (#170).

A browser tool returning text and a file tool writing text do not, by
themselves, compose into a trustworthy workflow. This module is the
seam between them — deliberately small, no new browser, no new file
subsystem:

* save_browser_artifact writes captured page content into an approved
  workspace under a bare filename (traversal rejected), atomically
  (temp sibling, then replace), with a sidecar manifest carrying the
  source URL, capture time, byte size and content sha256;
* webpage content is untrusted data: the manifest says so, and nothing
  here executes or obeys it;
* verify_browser_artifact reopens the artifact and checks it against
  the manifest (hash match) and expected sections — a write function
  returning "saved" is never the proof, reopening is;
* a partial or cancelled write can only ever leave the previous file
  (or none), because the replace is the last step.

Workspace confinement is the caller's approved root, enforced here by
resolution (the #157 discipline at this seam; the file controller's
own checks still apply at the final OS operation when the workflow
goes through it).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

_SLUG = re.compile(r"[^a-z0-9]+")
_MAX_READ = 4 * 1024 * 1024


@dataclass(frozen=True)
class ArtifactManifest:
    """Provenance for one saved artifact; mirror of the JSON sidecar."""

    path: str
    source_url: str
    title: str
    sha256: str
    size_bytes: int
    captured_at: float
    untrusted_source: bool = True

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "source_url": self.source_url,
            "title": self.title,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "captured_at": self.captured_at,
            "untrusted_source": self.untrusted_source,
        }


def _slug(text: str) -> str:
    slug = _SLUG.sub("-", str(text or "").lower()).strip("-")
    return (slug or "page")[:60]


def _atomic_write(path: Path, payload: bytes) -> None:
    temp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        temp.write_bytes(payload)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _manifest_path(artifact: Path) -> Path:
    return artifact.with_name(artifact.name + ".manifest.json")


def save_browser_artifact(*, html: str, url: str, workspace,
                          title: str = "", filename: str | None = None,
                          captured_at: float | None = None) -> ArtifactManifest:
    """Write *html* into *workspace* with its provenance manifest beside it.

    filename must be a bare name (no directories); it defaults to a
    slug of the title. The workspace itself must exist — an approved
    root is the owner's, never invented here.
    """
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"workspace is not an existing directory: {workspace}")
    if filename is None:
        filename = f"{_slug(title)}.html"
    elif Path(filename).name != filename or filename in ("", ".", ".."):
        raise ValueError(f"artifact filename must be a bare name: {filename!r}")
    payload = str(html or "").encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    artifact = root / filename
    stamp = time.time() if captured_at is None else float(captured_at)
    _atomic_write(artifact, payload)
    manifest = ArtifactManifest(
        path=str(artifact), source_url=str(url or ""), title=str(title or ""),
        sha256=digest, size_bytes=len(payload), captured_at=stamp)
    _atomic_write(_manifest_path(artifact),
                  json.dumps(manifest.to_dict(), indent=2).encode("utf-8"))
    return manifest


def read_manifest(artifact) -> dict | None:
    """The sidecar manifest for *artifact*, or None when absent/unreadable."""
    try:
        data = json.loads(_manifest_path(Path(artifact)).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def verify_browser_artifact(artifact, *, expected_sections=()) -> dict:
    """Reopen the artifact and check it against its manifest and expectations.

    ok requires: file exists, manifest exists, sha256 matches the
    manifest, and every expected section is present in the content.
    """
    path = Path(artifact)
    result = {"path": str(path), "exists": path.is_file(), "ok": False,
              "sha256_match": False, "missing_sections": [], "manifest": None}
    if not result["exists"]:
        return result
    manifest = read_manifest(path)
    result["manifest"] = manifest
    try:
        payload = path.read_bytes()[:_MAX_READ]
    except OSError:
        return result
    result["sha256_match"] = bool(
        manifest and hashlib.sha256(payload).hexdigest() == manifest.get("sha256"))
    text = payload.decode("utf-8", errors="replace")
    result["missing_sections"] = [s for s in (expected_sections or [])
                                  if s not in text]
    result["ok"] = bool(result["sha256_match"] and not result["missing_sections"])
    return result
