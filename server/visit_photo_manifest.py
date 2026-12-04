"""Read exact SQLite links and hand verified photographs to the normal CRM API."""

from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from visit_photo_link import linked_photos


def plan(connection, photos, *, visit_ops, new_files):
    root = Path(photos).resolve(strict=True)
    result = {}
    for op, name, contract, actor, digest, size in linked_photos(connection):
        if op not in visit_ops and name not in new_files:
            continue
        path = root/name
        if not path.is_relative_to(root) or path.resolve(strict=True) != path:
            raise ValueError('Photo path does not belong to the checked snapshot')
        data = path.read_bytes()
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise ValueError('Photo bytes do not match the accepted SQLite record')
        document_id = str(uuid5(NAMESPACE_URL,'rimborso:sqlite-visit-photo:'+str(actor)+':'+name+':'+digest))
        result.setdefault((op,contract,actor),[]).append({'document_id':document_id,'file':path,'sha256':digest})
    return result


def upload(principal, contract_uuid, photos):
    from crm import documents
    from photo_format import CANONICAL_EXTENSION, MAX_BYTES, kind

    attachments = []
    for item in photos:
        path = item['file']
        if not 0 < path.stat().st_size <= MAX_BYTES:
            raise ValueError('Staged photograph exceeds the original upload limit')
        with path.open('rb') as stream:
            image_kind = kind(stream.read(256))
        if image_kind not in CANONICAL_EXTENSION:
            raise ValueError('Unsupported original photo format in the SQLite snapshot')
        attachments.append((item, image_kind))
    result = []
    for item, image_kind in attachments:
        path, digest = item['file'], item['sha256']
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError('Staged photograph changed before upload')
        row = documents.upload(principal,item['document_id'],contract_uuid,path.stem+CANONICAL_EXTENSION[image_kind],
                               documents.PHOTO_TYPES[image_kind],data,legacy_photo=True)
        if row['sha256'] != digest:
            raise RuntimeError('CRM saved different contents for this document')
        result.append(row['document_id'])
    return result
