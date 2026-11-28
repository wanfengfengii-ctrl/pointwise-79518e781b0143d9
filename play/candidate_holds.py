import json
from dataclasses import dataclass
from fractions import Fraction

from planning.curve import LinearFade, contribution_at, decode_fraction, encode_fraction
from play.candidates import get_order, get_selection
from service import BusinessError, encode_json


@dataclass(frozen=True)
class CandidateHold:
    stop_id: str
    rehearsal_id: str
    candidate_id: str
    fade_id: str
    beat: int
    contribution: Fraction

    def provenance(self):
        return {'kind': 'hold', 'stop_id': self.stop_id, 'beat': self.beat}

    def receipt(self):
        return {
            'status': 'confirmed', 'stop_id': self.stop_id,
            'rehearsal_id': self.rehearsal_id, 'candidate_id': self.candidate_id,
            'fade_id': self.fade_id, 'beat': self.beat,
            'contribution': encode_fraction(self.contribution),
        }


def _hold_from_row(row):
    return CandidateHold(
        row['stop_id'], row['rehearsal_id'], row['candidate_id'], row['fade_id'],
        row['beat'], decode_fraction(json.loads(row['contribution'])),
    )


def read_candidate_hold(db, stop_id):
    row = db.execute('SELECT * FROM candidate_holds WHERE stop_id = ?', (stop_id,)).fetchone()
    return None if row is None else _hold_from_row(row)


def get_candidate_hold(db, rehearsal_id, fade_id):
    row = db.execute(
        'SELECT * FROM candidate_holds WHERE rehearsal_id = ? AND fade_id = ?',
        (rehearsal_id, fade_id),
    ).fetchone()
    return None if row is None else _hold_from_row(row)


def _freeze_value(order, draft, fade_id, beat):
    entry = order.drafts[draft][fade_id]
    curve = LinearFade.from_wire(entry.curve)
    value = contribution_at(curve, beat)
    return Fraction(0) if value is None else value


def request_candidate_stop(db, rehearsal_id, candidate_id, fade_id, stop_id, next_beat):
    order = get_order(db, rehearsal_id)
    if order is None or order.candidate_id != candidate_id:
        raise BusinessError(409, 'CANDIDATE_NOT_INSTALLED', 'No matching installed candidate')
    original = read_candidate_hold(db, stop_id)
    if original is not None:
        if (original.rehearsal_id, original.candidate_id, original.fade_id) != (
            rehearsal_id, candidate_id, fade_id
        ):
            raise BusinessError(409, 'STOP_CONFLICT', 'Stop id is bound to a different request')
        return 200, original.receipt()
    if fade_id not in order.drafts['P']:
        raise BusinessError(409, 'FADE_NOT_IN_CANDIDATE', 'The candidate does not name this fade')
    if get_candidate_hold(db, rehearsal_id, fade_id) is not None:
        raise BusinessError(409, 'STOP_ALREADY_REGISTERED', 'Use the original stop id for this fade')
    beat = next_beat(db, rehearsal_id)
    values = {label: _freeze_value(order, label, fade_id, beat) for label in order.drafts}
    selection = get_selection(db, rehearsal_id)
    if selection is None:
        if values['P'] != values['Q']:
            return 202, {'status': 'awaiting_selection'}
    else:
        values = {selection['draft']: values[selection['draft']]}
    value = next(iter(values.values()))
    hold = CandidateHold(stop_id, rehearsal_id, candidate_id, fade_id, beat, value)
    db.execute(
        '''INSERT INTO candidate_holds
           (stop_id, rehearsal_id, candidate_id, fade_id, beat, contribution)
           VALUES (?, ?, ?, ?, ?, ?)''',
        (
            stop_id, rehearsal_id, candidate_id, fade_id, beat,
            encode_json(encode_fraction(value)),
        ),
    )
    return 200, hold.receipt()
