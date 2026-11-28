import argparse

from desk import notes
from desk.adjustment import adjust
from desk.listenback import excerpt_frames
from desk.markers import mark_frame
from planning.candidates import SelectionRequest as ControlSelection
from planning.issue import IssuedFade
from play import admission, candidate_flow, candidates, holds, levels, output
from play.candidate_holds import request_candidate_stop
from review import close
from review.readback import read_review
from service import (
    BusinessError, JsonHandler, LocalServer, initialize_database, integer,
    query_integer, run_server, text, transaction, unknown_route,
)
from session.config import RehearsalConfig


class PlaybackHandler(JsonHandler):
    def do_POST(self):
        self.dispatch(self._post, post=True)

    def do_GET(self):
        self.dispatch(self._get, post=False)

    def _post(self, route, body):
        if route not in (
            '/opening', '/issue', '/stop', '/tick', '/adjust', '/mark', '/close',
            '/candidates', '/selection', '/candidate-stop',
        ):
            return unknown_route()
        rehearsal_id = text(body.get('rehearsal_id'), 'rehearsal_id')
        with transaction(self.server.db_path, write=True) as db:
            if route == '/candidates':
                order = candidates.install_order(db, candidates.CandidateOrder.from_wire(body))
                return 200, {**order.to_wire(), 'status': 'installed'}
            if route == '/selection':
                selection = ControlSelection.from_wire(body).to_wire()
                record = candidates.accept_selection(db, selection)
                return 200, {**record, 'status': 'selected'}
            if route == '/candidate-stop':
                return request_candidate_stop(
                    db, rehearsal_id, text(body.get('candidate_id'), 'candidate_id'),
                    text(body.get('fade_id'), 'fade_id'),
                    text(body.get('stop_id'), 'stop_id'), output.next_beat,
                )
            installed = candidates.get_order(db, rehearsal_id)
            if installed is not None:
                if route in ('/issue', '/stop'):
                    raise BusinessError(
                        409, 'CANDIDATE_REHEARSAL',
                        'Candidate rehearsals reject ordinary issues and stops',
                    )
                if route == '/tick':
                    return candidate_flow.emit_candidate_tick(
                        db, rehearsal_id, installed.candidate_id,
                        integer(body.get('beat'), 'beat', minimum=1),
                    )
                if route == '/close' and candidates.get_selection(db, rehearsal_id) is None:
                    return 202, {'status': 'awaiting_selection'}
            if route == '/opening':
                record = admission.accept_opening(db, RehearsalConfig.from_wire(body))
            elif route == '/issue':
                record = admission.accept_issue(db, IssuedFade.from_wire(body))
            elif route == '/stop':
                record = holds.freeze_fade(
                    db, rehearsal_id, text(body.get('fade_id'), 'fade_id'),
                    text(body.get('stop_id'), 'stop_id'), output.next_beat,
                )
            elif route == '/tick':
                record = output.emit_tick(db, rehearsal_id, integer(body.get('beat'), 'beat', minimum=1))
            elif route == '/adjust':
                record = adjust(db, rehearsal_id, body.get('level'))
            elif route == '/mark':
                if installed is None:
                    note, frame = mark_frame(db, rehearsal_id, body.get('beat'), body.get('text'))
                    return 200, {'note': note.to_wire(), 'frame': frame.to_wire()}
                note, frame = mark_candidate_frame(
                    db, rehearsal_id, body.get('beat'), body.get('text'),
                )
                return 200, {'note': note.to_wire(), 'frame': frame}
            else:
                record = close.close_rehearsal(db, rehearsal_id, text(body.get('close_id'), 'close_id'))
            return 200, record.to_wire()

    def _get(self, route, query):
        if route not in ('/stop', '/excerpt', '/read'):
            return unknown_route()
        with transaction(self.server.db_path) as db:
            if route == '/stop':
                stop_id = text(query.get('stop_id'), 'stop_id')
                receipt = holds.read_stop_receipt(db, stop_id)
                if receipt is None:
                    raise BusinessError(404, 'STOP_NOT_FOUND', 'Playback has no receipt for this id')
                return 200, receipt.to_wire()
            if route == '/read':
                return 200, read_review(db, text(query.get('close_id'), 'close_id')).to_wire()
            rehearsal_id = text(query.get('rehearsal_id'), 'rehearsal_id')
            start = query_integer(query, 'start_beat')
            end = query_integer(query, 'end_beat')
            if candidates.get_order(db, rehearsal_id) is not None:
                return 200, {'rehearsal_id': rehearsal_id,
                             'frames': candidate_excerpt(db, rehearsal_id, start, end)}
            frames = excerpt_frames(db, rehearsal_id, start, end)
            return 200, {'rehearsal_id': rehearsal_id, 'frames': [frame.to_wire() for frame in frames]}


def mark_candidate_frame(db, rehearsal_id, beat, comment):
    beat = integer(beat, 'beat', minimum=1)
    text(comment, 'text')
    frame = candidate_flow.get_candidate_frame(db, rehearsal_id, beat)
    note = notes.save_note(db, rehearsal_id, beat, comment)
    return note, frame


def candidate_excerpt(db, rehearsal_id, start, end):
    admission.get_playback_opening(db, rehearsal_id)
    if start > end:
        raise BusinessError(400, 'REVERSED_SPAN', 'Excerpt start is after its end')
    frames = candidate_flow.read_candidate_frames(db, rehearsal_id, start, end)
    if len(frames) != end - start + 1:
        raise BusinessError(409, 'INCOMPLETE_EXCERPT', 'Some requested beats have no output')
    return frames


def serve_playback(db_path, port=0):
    initialize_database(
        db_path, admission.OPENING_SCHEMA, admission.ISSUE_SCHEMA, levels.SCHEMA,
        holds.SCHEMA, output.SCHEMA, notes.SCHEMA, close.SCHEMA,
        candidates.ORDER_SCHEMA, candidates.SELECTION_SCHEMA, candidates.HOLD_SCHEMA,
    )
    return LocalServer(port, PlaybackHandler, db_path)


def main():
    parser = argparse.ArgumentParser(description='Run the rehearsal playback desk')
    parser.add_argument('--db', required=True)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    run_server(serve_playback(args.db, args.port), 'playback')


if __name__ == '__main__':
    main()
