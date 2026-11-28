import json
from dataclasses import dataclass

from planning.preview import load_preview
from service import BusinessError, encode_json, integer, json_object, text
from session.opening import get_opening


DRAFT_LABELS = ('P', 'Q')

ORDER_SCHEMA = '''
CREATE TABLE IF NOT EXISTS candidate_orders (
    rehearsal_id TEXT PRIMARY KEY REFERENCES rehearsal_configs(rehearsal_id),
    candidate_id TEXT NOT NULL,
    document TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0, 1))
);
'''

SELECTION_SCHEMA = '''
CREATE TABLE IF NOT EXISTS candidate_selections (
    rehearsal_id TEXT PRIMARY KEY REFERENCES candidate_orders(rehearsal_id),
    candidate_id TEXT NOT NULL,
    selection_id TEXT NOT NULL,
    draft TEXT NOT NULL,
    document TEXT NOT NULL,
    synced INTEGER NOT NULL DEFAULT 0 CHECK (synced IN (0, 1))
);
'''

SCHEMA = (ORDER_SCHEMA, SELECTION_SCHEMA)


def _parse_drafts(raw):
    if not isinstance(raw, dict) or set(raw) != set(DRAFT_LABELS):
        raise BusinessError(400, 'INVALID_DRAFTS', 'drafts must contain exactly the P and Q labels')
    drafts = {}
    fade_sets = []
    for label in DRAFT_LABELS:
        section = raw[label]
        if not isinstance(section, dict) or len(section) != 2:
            raise BusinessError(400, 'INVALID_DRAFTS', 'each draft must name exactly two fades')
        parsed = {}
        for fade_id, preview_id in section.items():
            text(fade_id, 'fade_id')
            parsed[fade_id] = integer(preview_id, 'preview_id', minimum=1)
        drafts[label] = parsed
        fade_sets.append(set(parsed))
    if fade_sets[0] != fade_sets[1]:
        raise BusinessError(400, 'INVALID_DRAFTS', 'both drafts must name the same fade ids')
    return drafts


@dataclass(frozen=True)
class CandidateRequest:
    rehearsal_id: str
    candidate_id: str
    drafts: dict

    @classmethod
    def from_wire(cls, data):
        data = json_object(data)
        return cls(
            text(data.get('rehearsal_id'), 'rehearsal_id'),
            text(data.get('candidate_id'), 'candidate_id'),
            _parse_drafts(data.get('drafts')),
        )

    def to_wire(self):
        return {
            'rehearsal_id': self.rehearsal_id,
            'candidate_id': self.candidate_id,
            'drafts': {label: dict(entries) for label, entries in self.drafts.items()},
        }


@dataclass(frozen=True)
class SelectionRequest:
    rehearsal_id: str
    candidate_id: str
    selection_id: str
    draft: str

    @classmethod
    def from_wire(cls, data):
        data = json_object(data)
        draft = text(data.get('draft'), 'draft')
        if draft not in DRAFT_LABELS:
            raise BusinessError(400, 'INVALID_DRAFT', 'draft must be P or Q')
        return cls(
            text(data.get('rehearsal_id'), 'rehearsal_id'),
            text(data.get('candidate_id'), 'candidate_id'),
            text(data.get('selection_id'), 'selection_id'),
            draft,
        )

    def to_wire(self):
        return {
            'rehearsal_id': self.rehearsal_id,
            'candidate_id': self.candidate_id,
            'selection_id': self.selection_id,
            'draft': self.draft,
        }


def get_order_row(db, rehearsal_id):
    return db.execute(
        'SELECT * FROM candidate_orders WHERE rehearsal_id = ?', (rehearsal_id,)
    ).fetchone()


def is_candidate_rehearsal(db, rehearsal_id):
    return get_order_row(db, rehearsal_id) is not None


def get_order(db, rehearsal_id):
    row = get_order_row(db, rehearsal_id)
    if row is None:
        return None
    return {
        'request': CandidateRequest.from_wire(json.loads(row['document'])),
        'verified': bool(row['verified']),
    }


def save_order(db, request):
    if get_opening(db, request.rehearsal_id) is None:
        raise BusinessError(404, 'REHEARSAL_NOT_OPEN', 'Open the rehearsal before installing candidates')
    for entries in request.drafts.values():
        for preview_id in entries.values():
            load_preview(db, request.rehearsal_id, preview_id)
    existing = get_order_row(db, request.rehearsal_id)
    if existing is not None:
        original = CandidateRequest.from_wire(json.loads(existing['document']))
        if original.to_wire() != request.to_wire():
            raise BusinessError(409, 'CANDIDATE_CONFLICT', 'This rehearsal already holds a different candidate order')
        return existing, False
    db.execute(
        'INSERT INTO candidate_orders (rehearsal_id, candidate_id, document) VALUES (?, ?, ?)',
        (request.rehearsal_id, request.candidate_id, encode_json(request.to_wire())),
    )
    return get_order_row(db, request.rehearsal_id), True


def discard_unverified_order(db, rehearsal_id):
    db.execute(
        'DELETE FROM candidate_orders WHERE rehearsal_id = ? AND verified = 0',
        (rehearsal_id,),
    )


def mark_order_verified(db, rehearsal_id):
    db.execute(
        'UPDATE candidate_orders SET verified = 1 WHERE rehearsal_id = ?', (rehearsal_id,)
    )


def build_playback_payload(db, request):
    drafts = {}
    for label, entries in request.drafts.items():
        drafts[label] = {}
        for fade_id, preview_id in entries.items():
            preview = load_preview(db, request.rehearsal_id, preview_id)
            drafts[label][fade_id] = {
                'preview_id': preview_id,
                'curve': preview.curve.to_wire(),
            }
    return {
        'rehearsal_id': request.rehearsal_id,
        'candidate_id': request.candidate_id,
        'drafts': drafts,
    }


def get_selection_row(db, rehearsal_id):
    return db.execute(
        'SELECT * FROM candidate_selections WHERE rehearsal_id = ?', (rehearsal_id,)
    ).fetchone()


def save_selection(db, request):
    order = get_order_row(db, request.rehearsal_id)
    if order is None:
        raise BusinessError(409, 'CANDIDATE_NOT_INSTALLED', 'Install and verify a candidate order first')
    if not order['verified']:
        raise BusinessError(409, 'CANDIDATE_NOT_VERIFIED', 'Candidate installation is not confirmed')
    if order['candidate_id'] != request.candidate_id:
        raise BusinessError(409, 'SELECTION_CONFLICT', 'Selection names a different candidate order')
    existing = get_selection_row(db, request.rehearsal_id)
    if existing is not None:
        original = SelectionRequest(
            existing['rehearsal_id'], existing['candidate_id'],
            existing['selection_id'], existing['draft'],
        )
        if original.to_wire() != request.to_wire():
            raise BusinessError(409, 'SELECTION_CONFLICT', 'This rehearsal already has a fixed selection')
        return existing, False
    db.execute(
        '''INSERT INTO candidate_selections
           (rehearsal_id, candidate_id, selection_id, draft, document, synced)
           VALUES (?, ?, ?, ?, ?, 0)''',
        (
            request.rehearsal_id, request.candidate_id, request.selection_id,
            request.draft, encode_json(request.to_wire()),
        ),
    )
    return get_selection_row(db, request.rehearsal_id), True


def mark_selection_synced(db, rehearsal_id):
    db.execute(
        'UPDATE candidate_selections SET synced = 1 WHERE rehearsal_id = ?', (rehearsal_id,)
    )
