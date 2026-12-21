"""单次授权范围内的加密取证包。口令仅在本次响应交付，归档正文不落明文临时文件。"""

import base64
import hashlib
import io
import json
import secrets

import pyzipper
from pydantic import BaseModel

from gw_contracts.events import ContentRecord
from portal_api.models import Approval


class EvidenceFile(BaseModel):
    archive: str
    password: str
    sha256: str


def build(approval: Approval, record: ContentRecord) -> EvidenceFile:
    raw = record.model_dump_json().encode()
    manifest = {
        "approval": str(approval.id),
        "target": approval.target_id,
        "purpose": approval.payload["purpose"],
        "approved_at": approval.decided_at.isoformat() if approval.decided_at else None,
        "files": {"record.json": hashlib.sha256(raw).hexdigest()},
    }
    output = io.BytesIO()
    password = secrets.token_urlsafe(24)
    with pyzipper.AESZipFile(output, "w", compression=pyzipper.ZIP_DEFLATED) as package:
        package.setpassword(password.encode())
        package.setencryption(pyzipper.WZ_AES, nbits=256)
        package.writestr("manifest.json", json.dumps(manifest).encode())
        package.writestr("record.json", raw)
    data = output.getvalue()
    return EvidenceFile(
        archive=base64.b64encode(data).decode(),
        password=password,
        sha256=hashlib.sha256(data).hexdigest(),
    )
