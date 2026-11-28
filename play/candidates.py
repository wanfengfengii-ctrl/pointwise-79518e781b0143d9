import json
from dataclasses import dataclass

from play.admission import get_playback_opening, list_admitted_fades
from play.output import next_beat
from service import BusinessError, encode_json, integer, json_object, text


DRAFT_LABELS = ('P', 'Q')

ORDER_SCHEMA = '''
CREATE TABLE IF NOT EXISTS candidate_orders (
    rehearsal_id TEXT PRIMARY KEY REFERENCES playback_openings(rehearsal_id),
    candidate_id TEXT NOT NULL,
    document TEXT NOT NULL
);
'''

SELECTION_SCHEMA = '''
CREATE TABLE IF NOT EXISTS candidate_selections (
    rehearsal_id TEXT PRIMARY KEY REFERENCES candidate_orders(rehearsal_id),
    candidate_id TEXT NOT NULL,
    selection_id TEXT NOT NULL,
    draft TEXT NOT NULL,
    document TEXT NOT NULL
);
'''

HOLD_SCHEMA = '''
CREATE TABLE IF NOT EXISTS candidate_holds (
    stop_id TEXT PRIMARY KEY,
    rehearsal_id TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    fade_id TEXT NOT NULL,
    beat INTEGER NOT NULL,
    contribution TEXT NOT NULL,
    UNIQUE (rehearsal_id, fade_id),
    FOREIGN KEY (rehearsal_id) REFERENCES candidate_orders(rehearsal_id)
);
'''


@dataclass(frozen=True)
class CandidateFade:
    fade_id: str
    preview_id: int
    curve: dict

    def to_wire(self):
        return {'preview_id': self.preview_id, 'curve': self.curve}

    @classmethod
    def from_wire(cls, fade_id, data):
        data = json_object(data)
        return cls(
            text(fade_id, 'fade_id'),
            integer(data.get('preview_id'), 'preview_id', minimum=1),
            json_object(data.get('curve')),
        )


@dataclass(frozen=True)
class CandidateOrder:
    rehearsal_id: str
    candidate_id: str
    drafts: dict

    @classmethod
    def from_wire(cls, data):
        data = json_object(data)
        rehearsal_id = text(data.get('rehearsal_id'), 'rehearsal_id')
        candidate_id = text(data.get('candidate_id'), 'candidate_id')
        raw_drafts = data.get('drafts')
        if not isinstance(raw_drafts, dict) or set(raw_drafts) != set(DRAFT_LABELS):
            raise BusinessError(400, 'INVALID_DRAFTS', 'drafts must contain exactly the P and Q labels')
        drafts = {}
        fade_sets = []
        for label in DRAFT_LABELS:
            section = raw_drafts[label]
            if not isinstance(section, dict) or len(section) != 2:
                raise BusinessError(400, 'INVALID_DRAFTS', 'each draft must name exactly two fades')
            parsed = {fade_id: CandidateFade.from_wire(fade_id, entry)
                      for fade_id, entry in section.items()}
            drafts[label] = parsed
            fade_sets.append(set(parsed))
        if fade_sets[0] != fade_sets[1]:
            raise BusinessError(400, 'INVALID_DRAFTS', 'both drafts must name the same fade ids')
        return cls(rehearsal_id, candidate_id, drafts)

    def to_wire(self):
        return {
            'rehearsal_id': self.rehearsal_id,
            'candidate_id': self.candidate_id,
            'drafts': {
                label: {fade_id: fade.to_wire() for fade_id, fade in entries.items()}
                for label, entries in self.drafts.items()
            },
        }


def get_order(db, rehearsal_id):
    row = db.execute(
        'SELECT * FROM candidate_orders WHERE rehearsal_id = ?', (rehearsal_id,)
    ).fetchone()
    if row is None:
        return None
    return CandidateOrder.from_wire(json.loads(row['document']))


def install_order(db, order):
    get_playback_opening(db, order.rehearsal_id)
    existing = get_order(db, order.rehearsal_id)
    if existing is not None:
        if existing.to_wire() != order.to_wire():
            raise BusinessError(409, 'CANDIDATE_CONFLICT', 'This rehearsal already holds a different candidate order')
        return existing
    if next_beat(db, order.rehearsal_id) != 1:
        raise BusinessError(409, 'CANDIDATE_TOO_LATE', 'Candidates must arrive before the first tick')
    if list_admitted_fades(db, order.rehearsal_id):
        raise BusinessError(409, 'ORDINARY_ISSUE_PRESENT', 'Ordinary fades were already admitted')
    db.execute(
        'INSERT INTO candidate_orders (rehearsal_id, candidate_id, document) VALUES (?, ?, ?)',
        (order.rehearsal_id, order.candidate_id, encode_json(order.to_wire())),
    )
    return order


def get_selection(db, rehearsal_id):
    row = db.execute(
        'SELECT * FROM candidate_selections WHERE rehearsal_id = ?', (rehearsal_id,)
    ).fetchone()
    if row is None:
        return None
    return json.loads(row['document'])


def accept_selection(db, selection):
    order = get_order(db, selection['rehearsal_id'])
    if order is None:
        raise BusinessError(409, 'CANDIDATE_NOT_INSTALLED', 'No installed candidate for this rehearsal')
    if selection['candidate_id'] != order.candidate_id:
        raise BusinessError(409, 'SELECTION_CONFLICT', 'Selection names a different candidate order')
    existing = get_selection(db, selection['rehearsal_id'])
    if existing is not None:
        if existing != selection:
            raise BusinessError(409, 'SELECTION_CONFLICT', 'This rehearsal already has a fixed selection')
        return existing
    db.execute(
        '''INSERT INTO candidate_selections
           (rehearsal_id, candidate_id, selection_id, draft, document)
           VALUES (?, ?, ?, ?, ?)''',
        (
            selection['rehearsal_id'], selection['candidate_id'],
            selection['selection_id'], selection['draft'], encode_json(selection),
        ),
    )
    return selection
