"""Small immutable source-ID sidecars on a trusted LOCAL filesystem.

Existing manual JSON is unchanged. Metadata commits before session registration;
failed/interrupted registration may leave an unreferenced, retryable sidecar.
No claim of distributed transactions or protection from arbitrary directory swaps.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid
from datetime import datetime
from urllib.parse import urlsplit, parse_qsl

from http_fetcher import DocumentStore
from html_extraction import EXTRACTION_VERSIONS, MAX_HTML_BYTES, extract_html
from manual_sources import validate_sources

MAX_METADATA_BYTES=16*1024
FIELDS={'version','source_id','raw_path','raw_sha256','extracted_text_sha256','registered_text_sha256',
        'requested_url','final_url','collected_at','extraction_version'}


class ProvenanceError(ValueError):
    def __init__(self, code):
        self.code=code
        super().__init__('원본 출처 확인 실패: '+code)


def _id(value):
    try:
        if type(value) is str and str(uuid.UUID(value))==value:return value
    except ValueError:pass
    raise ProvenanceError('invalid_source_id')


def _safe(path):
    for node in (path,*path.parents):
        try: info=node.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ProvenanceError('unsafe_path')


def _read(path,limit):
    _safe(path)
    try:
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
        with os.fdopen(fd,'rb') as file:
            before=os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>limit:
                raise ProvenanceError('invalid_file_or_size')
            raw=file.read(limit+1)
            after=os.fstat(file.fileno());named=path.lstat()
            _safe(path)
            if (len(raw)>limit or (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=
                    (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns) or
                    (after.st_dev,after.st_ino)!=(named.st_dev,named.st_ino)):
                raise ProvenanceError('file_changed')
            return raw
    except FileNotFoundError:raise ProvenanceError('missing_file') from None
    except OSError:raise ProvenanceError('file_unavailable') from None


def _validate(data,source_id):
    if type(data) is not dict or set(data)!=FIELDS or type(data['version']) is not int or data['version']!=1:
        raise ProvenanceError('invalid_metadata')
    if data['source_id']!=source_id or data['extraction_version'] not in EXTRACTION_VERSIONS:
        raise ProvenanceError('invalid_metadata')
    if type(data['raw_path']) is not str or re.fullmatch(r'[0-9a-f]{32}\.bin',data['raw_path']) is None:
        raise ProvenanceError('unsafe_path')
    for key in ('raw_sha256','extracted_text_sha256','registered_text_sha256'):
        if type(data[key]) is not str or re.fullmatch('[0-9a-f]{64}',data[key]) is None:raise ProvenanceError('invalid_metadata')
    try:
        if datetime.fromisoformat(data['collected_at']).utcoffset() is None:raise ValueError()
        from fetch_policy import validate_url
        for key in ('requested_url','final_url'):
            validate_url(data[key])
            parsed=urlsplit(data[key])
            if parsed.fragment or any(k.lower() in {'key','api_key','apikey','token','access_token','password','authorization','cookie','secret'} for k,v in parse_qsl(parsed.query)):
                raise ValueError()
    except (TypeError,ValueError):raise ProvenanceError('invalid_metadata_or_sensitive_url') from None
    return data


def _metadata(root,source_id):
    path=root/'data/private/source_provenance'/(_id(source_id)+'.json')
    _safe(path)
    if not path.exists():return None
    try:
        def unique(pairs):
            result={}
            for k,v in pairs:
                if k in result:raise ValueError()
                result[k]=v
            return result
        return _validate(json.loads(_read(path,MAX_METADATA_BYTES),object_pairs_hook=unique),source_id)
    except ProvenanceError:raise
    except (ValueError,TypeError,KeyError):raise ProvenanceError('invalid_metadata') from None


def _verify_raw(root,data):
    path=root/'data/private/documents'/data['raw_path']
    raw=_read(path,MAX_HTML_BYTES)
    if hashlib.sha256(raw).hexdigest()!=data['raw_sha256']:raise ProvenanceError('raw_hash_mismatch')
    extracted=extract_html(raw, extraction_version=data['extraction_version'])
    if extracted.text_sha256!=data['extracted_text_sha256']:raise ProvenanceError('extracted_hash_mismatch')
    return path


def save_provenance(project_root,preview,row):
    root=Path(project_root).absolute()
    validate_sources([row]);source_id=_id(row['source_id'])
    if source_id!=preview.source_id or row['url']!=preview.final_url:raise ProvenanceError('source_mismatch')
    documents=root/'data/private/documents'
    original=Path(preview.storage_path).absolute()
    if original.parent!=documents:raise ProvenanceError('unsafe_path')
    data=dict(version=1,source_id=source_id,raw_path=original.name,raw_sha256=preview.raw_sha256,
              extracted_text_sha256=preview.text_sha256,registered_text_sha256=row['sha256'],
              requested_url=preview.requested_url,final_url=preview.final_url,
              collected_at=preview.collected_at,extraction_version=preview.extraction_version)
    _validate(data,source_id);_verify_raw(root,data)
    encoded=json.dumps(data,ensure_ascii=False,sort_keys=True).encode('utf8')
    if len(encoded)>MAX_METADATA_BYTES:raise ProvenanceError('metadata_size')
    previous=_metadata(root,source_id)
    if previous is not None:
        if previous!=data:raise ProvenanceError('metadata_conflict')
        return
    directory=root/'data/private/source_provenance'
    _safe(directory);temporary=DocumentStore(directory).save(encoded)
    final=directory/(source_id+'.json')
    try:
        _safe(final)
        try:os.link(temporary,final)
        except FileExistsError:
            if _metadata(root,source_id)!=data:raise ProvenanceError('metadata_conflict')
    finally:
        temporary.unlink()


def lookup_provenance(project_root,row):
    """Fresh instance/read: missing sidecar is normal for legacy/manual sources.

    Never authorizes publication. Errors return safe codes, not paths/content.
    """
    try:
        validate_sources([row]);root=Path(project_root).absolute()
        # Legacy manual source IDs need not be UUIDs and have no web sidecar.
        try:source_id=_id(row['source_id'])
        except ProvenanceError:return {'status':'not_available'}
        data=_metadata(root,source_id)
        if data is None:return {'status':'not_available'}
        path=_verify_raw(root,data)
        return dict(status='unchanged' if row['sha256']==data['registered_text_sha256'] else 'modified_since_registration',
                    metadata=data,raw_path=path)
    except ProvenanceError as error:return {'status':'error','code':error.code}
    except Exception:return {'status':'error','code':'invalid_or_unavailable'}
