from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Artifact


class ArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put_bytes(
        self,
        session: Session,
        *,
        project_id: int,
        artifact_kind: str,
        content: bytes,
        media_type: str = "application/octet-stream",
    ) -> Artifact:
        digest = hashlib.sha256(content).hexdigest()
        existing = session.scalar(
            select(Artifact).where(
                Artifact.project_id == project_id,
                Artifact.sha256 == digest,
            )
        )
        if existing is not None:
            return existing

        relative = Path(str(project_id)) / digest[:2] / digest
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            descriptor, temporary_name = tempfile.mkstemp(prefix=".artifact-", dir=target.parent)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary_name, target)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)

        artifact = Artifact(
            project_id=project_id,
            artifact_kind=artifact_kind,
            sha256=digest,
            size_bytes=len(content),
            storage_key=relative.as_posix(),
            media_type=media_type,
        )
        session.add(artifact)
        session.flush()
        return artifact

    def read(self, artifact: Artifact) -> bytes:
        path = (self.root / artifact.storage_key).resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise ValueError("artifact path escaped the configured root")
        return path.read_bytes()
