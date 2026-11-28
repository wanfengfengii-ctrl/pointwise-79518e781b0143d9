import json
from fractions import Fraction

from planning.curve import LinearFade, contribution_at, encode_fraction
from play.candidate_holds import get_candidate_hold
from play.levels import get_level_for_beat
from play.output import next_beat
from service import BusinessError, encode_json
from play import candidates as candidate_store


def _draft_totals(db, order, beat):
    manual = get_level_for_beat(db, order.rehearsal_id, beat)
    totals = {}
    for draft in order.drafts:
        total = Fraction(manual.level)
        for fade_id in sorted(order.drafts[draft]):
            hold = get_candidate_hold(db, order.rehearsal_id, fade_id)
            if hold is not None and hold.beat <= beat:
                value = hold.contribution
            else:
                entry = order.drafts[draft][fade_id]
                value = contribution_at(LinearFade.from_wire(entry.curve), beat)
                if value is None:
                    continue
            total += value
        totals[draft] = total
    return manual, totals


def _selected_frame(db, order, selection, beat, manual):
    draft = selection['draft']
    contributions = []
    total = Fraction(manual.level)
    for fade_id in sorted(order.drafts[draft]):
        entry = order.drafts[draft][fade_id]
        hold = get_candidate_hold(db, order.rehearsal_id, fade_id)
        if hold is not None and hold.beat <= beat:
            value, source = hold.contribution, hold.provenance()
        else:
            value = contribution_at(LinearFade.from_wire(entry.curve), beat)
            if value is None:
                continue
            source = {'kind': 'plan'}
        contributions.append({
            'fade_id': fade_id, 'preview_id': entry.preview_id,
            'value': encode_fraction(value), 'source': source,
        })
        total += value
    return {
        'rehearsal_id': order.rehearsal_id,
        'beat': beat,
        'total': encode_fraction(total),
        'manual_level': manual.level,
        'manual_source': manual.source(),
        'contributions': contributions,
        'candidate_id': order.candidate_id,
        'draft': draft,
        'provenance': 'selected',
    }


def emit_candidate_tick(db, rehearsal_id, candidate_id, beat):
    order = candidate_store.get_order(db, rehearsal_id)
    if order is None or order.candidate_id != candidate_id:
        raise BusinessError(409, 'CANDIDATE_NOT_INSTALLED', 'No matching installed candidate')
    expected = next_beat(db, rehearsal_id)
    if beat != expected:
        raise BusinessError(409, 'WRONG_BEAT', f'Expected beat {expected}')
    selection = candidate_store.get_selection(db, rehearsal_id)
    manual, totals = _draft_totals(db, order, beat)
    if selection is None:
        if totals['P'] != totals['Q']:
            return 202, {'status': 'awaiting_selection'}
        document = {
            'rehearsal_id': rehearsal_id,
            'candidate_id': order.candidate_id,
            'beat': beat,
            'total': encode_fraction(totals['P']),
            'provenance': 'pending',
        }
    else:
        document = _selected_frame(db, order, selection, beat, manual)
    db.execute(
        'INSERT INTO emitted_frames (rehearsal_id, beat, document) VALUES (?, ?, ?)',
        (rehearsal_id, beat, encode_json(document)),
    )
    return 200, document


def _stored_frames(db, rehearsal_id, start=None, end=None):
    sql = 'SELECT * FROM emitted_frames WHERE rehearsal_id = ?'
    params = [rehearsal_id]
    if start is not None:
        sql += ' AND beat >= ?'
        params.append(start)
    if end is not None:
        sql += ' AND beat <= ?'
        params.append(end)
    rows = db.execute(sql + ' ORDER BY beat', params)
    return [json.loads(row['document']) for row in rows]


def _materialize(db, document):
    if document.get('provenance') != 'pending':
        return document
    rehearsal_id = document['rehearsal_id']
    beat = document['beat']
    order = candidate_store.get_order(db, rehearsal_id)
    selection = candidate_store.get_selection(db, rehearsal_id)
    manual = get_level_for_beat(db, rehearsal_id, beat)
    frame = _selected_frame(db, order, selection, beat, manual)
    frame['total'] = document['total']
    return frame


def read_candidate_frames(db, rehearsal_id, start=None, end=None):
    return [_materialize(db, document)
            for document in _stored_frames(db, rehearsal_id, start, end)]


def get_candidate_frame(db, rehearsal_id, beat):
    rows = _stored_frames(db, rehearsal_id, beat, beat)
    if not rows:
        raise BusinessError(404, 'FRAME_NOT_FOUND', 'This rehearsal has no output at the requested beat')
    return _materialize(db, rows[0])
