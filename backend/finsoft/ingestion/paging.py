"""Paging helpers shared by the chain history adapters."""
from datetime import datetime, timezone
import hashlib
import json
import re
import time
from .domain import IngestionError, Page, Record, encode


def rows_list(value, message='The provider returned an invalid history page.'):
    if not isinstance(value, list) or any(not isinstance(r, dict) for r in value):
        raise IngestionError('invalid_response', message)
    return value


def paging_guard(cursor, rows, following):
    fingerprint = hashlib.sha256(encode(rows).encode()).hexdigest()
    if following and (following == cursor.get('next') or following in cursor.get('seen', [])
                      or (rows and fingerprint == cursor.get('page_signature'))):
        raise IngestionError('pagination_stalled', 'The provider repeated a history page or cursor. No history was skipped.')
    return {'next': following, 'seen': cursor.get('seen', []) + ([following] if following else []), 'page_signature': fingerprint}


def coverage_gap(family, reason, transport, index=None, cursor=None, done=True):
    if index is None:
        from .domain import Fetch
        index = len(transport.fetches)
        transport.fetches.append(Fetch({'method': 'local_coverage_note'}, encode({'reason': reason}).encode(), 200))
    return Page([Record('coverage_gap', family, {'scope': family, 'reason': reason}, index)], cursor or {}, done, 'coverage_gap', False)
