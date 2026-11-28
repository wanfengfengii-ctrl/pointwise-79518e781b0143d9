from collections import defaultdict

from desk.notes import list_notes
from play.output import read_frames
from review.provenance import freeze_frame_provenance


def build_timeline(db, rehearsal_id):
    notes_by_beat = defaultdict(list)
    for note in list_notes(db, rehearsal_id):
        notes_by_beat[note.beat].append(note)
    from play import candidates as candidate_store
    if candidate_store.get_order(db, rehearsal_id) is not None:
        from play import candidate_flow
        frames = candidate_flow.read_candidate_frames(db, rehearsal_id)
        return [
            {**frame, 'notes': [
                {
                    'note_id': note.note_id,
                    'text': note.text,
                    'anchor': {'rehearsal_id': note.rehearsal_id, 'beat': note.beat},
                }
                for note in notes_by_beat[frame['beat']]
            ]}
            for frame in frames
        ]
    return [
        freeze_frame_provenance(frame, notes_by_beat[frame.beat])
        for frame in read_frames(db, rehearsal_id)
    ]
