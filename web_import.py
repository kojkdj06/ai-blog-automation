"""Explicit HTML fetch -> untrusted preview -> validated manual-source row.

No AI calls. No source is registered by fetching alone. Raw bytes remain in the
existing DocumentStore; hashes for raw bytes and editable text are distinct.
"""
import base64
from dataclasses import dataclass
import hashlib
from pathlib import Path
import uuid

from document_fetcher import get_document_fetcher
from fetch_policy import validate_url
from html_extraction import EXTRACTION_VERSION, HTMLExtractionError, extract_html
from manual_sources import make_source, validate_sources
from search_types import SearchResult


class WebImportError(ValueError):
    pass


@dataclass(frozen=True)
class WebPreview:
    source_id: str
    requested_url: str
    final_url: str
    title: str | None
    text: str
    raw_sha256: str
    text_sha256: str
    storage_path: str
    collected_at: str
    quality_warning: str | None = None
    extraction_version: str = EXTRACTION_VERSION


def collect_preview(url, project_root, *, enabled=False):
    if enabled is not True:
        raise WebImportError('웹 원문 수집을 명시적으로 활성화하세요.')
    try:
        validate_url(url)
        source = SearchResult(source_id=str(uuid.uuid4()), title='사용자 요청 URL',
                              provider='web_import', url=url)
        fetcher = get_document_fetcher('real', enabled=True,
            storage_root=Path(project_root) / 'data' / 'private' / 'documents')
        doc = fetcher.fetch(source)
        doc.to_dict()
        if (doc.access_status != 'fetched' or doc.method != 'real' or
                doc.original_url != url or doc.source_id != source.source_id or
               doc.content_type.split(';', 1)[0].strip().lower() not in ('text/html', 'application/xhtml+xml') or not doc.storage_path):
            raise ValueError()
        validate_url(doc.final_url)
        raw = base64.b64decode(doc.content_base64, validate=True)
        if hashlib.sha256(raw).hexdigest() != doc.sha256:
            raise ValueError()
        result = extract_html(raw)
        return WebPreview(source.source_id, url, doc.final_url, result.title,
                          result.text, result.raw_sha256, result.text_sha256, doc.storage_path,
                          doc.collected_at, quality_warning=result.quality_warning)
    except HTMLExtractionError as error:
        if error.code in ('empty', 'insufficient'):
            raise WebImportError(
                '초기 HTML에서 본문을 확보하지 못했습니다. 브라우저에서 확인한 원문을 직접 등록하세요. 기존 작업은 유지됩니다.'
            ) from None
        raise WebImportError('HTML 추출 실패: ' + str(error) + ' 기존 작업은 유지됩니다.') from None
    except Exception:
        raise WebImportError('수집 또는 HTML 추출에 실패했습니다. URL·보안 제한·HTML 형식을 확인하세요. 기존 작업은 유지됩니다.') from None


def confirmed_source(preview, current_url, title, publisher, text, confirmed):
    if type(preview) is not WebPreview or current_url != preview.requested_url or confirmed is not True:
        raise WebImportError('현재 URL의 미리보기를 다시 확인하고 등록에 동의하세요.')
    # A confirmed user registers an unverified text source, not a verified website.
    row = make_source(title, publisher, url=preview.final_url, text=text)
    row['source_id'] = preview.source_id
    validate_sources([row])
    return row
