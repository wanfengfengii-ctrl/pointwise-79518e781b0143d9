import argparse
import json
import subprocess
import sys
import tempfile
from contextlib import contextmanager

from planning.http import serve_control
from tests.fixture import ROOT, RehearsalRig, issue_request, q, start_playback
from tests.test_processes import process_control, process_playback


@contextmanager
def live_rig():
    with tempfile.TemporaryDirectory() as directory, RehearsalRig(
        directory, playback_factory=process_playback, control_factory=process_control,
    ) as rig:
        yield rig


def sample():
    return json.loads((ROOT / 'examples' / 'candidate_rehearsal.json').read_text(encoding='utf-8'))


def prepare(rig, rehearsal_id, data):
    rig.call('control', '/open', {'rehearsal_id': rehearsal_id, **data['opening']})
    return {
        draft: {fade: rig.preview(rehearsal_id, *curve) for fade, curve in fades.items()}
        for draft, fades in data['drafts'].items()
    }


def equal(actual, expected):
    if actual != expected:
        raise AssertionError(f'Expected {expected!r}, got {actual!r}')


def contribution(frame, fade):
    return next(item for item in frame['contributions'] if item['fade_id'] == fade)


def drop(rig, route, phase):
    rig.relay.intercept('POST', route, phase=phase, drop=True).release()


def probe(data):
    observations = {}
    with live_rig() as rig:
        for draft in data['drafts']:
            rehearsal_id = 'ordinary-' + draft
            previews = prepare(rig, rehearsal_id, data)
            for fade, preview in previews[draft].items():
                rig.call('control', '/issue', issue_request(preview, fade))
            first = rig.tick(1, rehearsal_id)
            receipt = rig.call('control', '/stop', {
                'rehearsal_id': rehearsal_id, 'fade_id': 'A', 'stop_id': 'ordinary-stop-' + draft,
            })
            tail = [rig.tick(beat, rehearsal_id) for beat in (2, 3)]
            totals = [frame['total'] for frame in [first, *tail]]
            equal(totals, [q(8), q(8), q(data['third_after_stop'][draft])])
            equal((receipt['beat'], receipt['contribution']), (2, q(4)))
            equal(contribution(first, 'A')['preview_id'], previews[draft]['A']['preview_id'])
            observations[draft] = {'totals': totals, 'stop': receipt}
    print(json.dumps({'ordinary_runs': observations}, ensure_ascii=False))


def candidate_request(rehearsal_id, previews):
    return {
        'rehearsal_id': rehearsal_id, 'candidate_id': 'edition-' + rehearsal_id,
        'drafts': {draft: {fade: value['preview_id'] for fade, value in fades.items()}
                   for draft, fades in previews.items()},
    }


def selected_case(rig, data, draft):
    rehearsal_id = 'live-' + draft
    previews = prepare(rig, rehearsal_id, data)
    candidate = candidate_request(rehearsal_id, previews)
    identity = {key: candidate[key] for key in ('rehearsal_id', 'candidate_id')}
    selection = {**identity, 'selection_id': 'select-' + draft, 'draft': draft}
    stop = {**identity, 'fade_id': 'A', 'stop_id': 'stop-' + draft}
    close = {'rehearsal_id': rehearsal_id, 'close_id': 'close-' + draft}

    drop(rig, '/candidates', 'after')
    pending_install = rig.call('control', '/candidates', candidate, status=202)
    equal(pending_install['status'], 'pending_install')
    rig.call('control', '/selection', selection, status=409)
    first = rig.tick(1, rehearsal_id)
    equal(first, {**identity, 'beat': 1, 'total': q(8), 'provenance': 'pending'})
    rig.reopen_control()
    rig.reopen_playback()
    installed = rig.call('control', '/candidates', candidate)
    equal(installed, {**candidate, 'status': 'installed'})
    rig.call('playback', '/issue', issue_request(previews[draft]['A'], 'A') | {
        'curve': previews[draft]['A']['curve'],
    }, status=409)
    old_stop = {key: value for key, value in stop.items() if key != 'candidate_id'}
    rig.call('playback', '/stop', old_stop, status=409)
    rig.call('playback', '/selection', {**selection, 'candidate_id': 'other'}, status=409)

    drop(rig, '/selection', 'before')
    waiting_selection = rig.call('control', '/selection', selection, status=202)
    equal(waiting_selection['status'], 'pending_sync')
    other = 'Q' if draft == 'P' else 'P'
    rig.call('control', '/selection', {**selection, 'draft': other}, status=409)
    adjustment = rig.call('playback', '/adjust', {'rehearsal_id': rehearsal_id, 'level': 0})
    stopped = rig.call('playback', '/candidate-stop', stop)
    equal(stopped, {**stop, 'status': 'confirmed', 'beat': 2, 'contribution': q(4)})
    equal(rig.tick(2, rehearsal_id), {**first, 'beat': 2})
    waiting = rig.tick(3, rehearsal_id, status=202)
    equal(waiting['status'], 'awaiting_selection')
    rig.excerpt(3, 3, rehearsal_id, status=409)
    equal(rig.call('playback', '/close', close, status=202)['status'], 'awaiting_selection')
    rig.call('playback', '/read', params={'close_id': close['close_id']}, status=404)

    drop(rig, '/selection', 'after')
    equal(rig.call('control', '/selection', selection, status=202), waiting_selection)
    rig.reopen_playback()
    rig.reopen_control()
    third = rig.tick(3, rehearsal_id)
    equal(third['total'], q(data['third_after_stop'][draft]))
    equal(rig.call('control', '/selection', selection), {**selection, 'status': 'selected'})
    equal(rig.call('playback', '/candidate-stop', stop), stopped)
    rig.call('playback', '/candidate-stop', {**stop, 'fade_id': 'B'}, status=409)
    frames = rig.excerpt(1, 3, rehearsal_id)['frames']
    equal([frame['total'] for frame in frames], [q(8), q(8), third['total']])
    for frame in frames:
        equal((frame['candidate_id'], frame['draft'], frame['provenance']),
              (identity['candidate_id'], draft, 'selected'))
        for fade in ('A', 'B'):
            equal(contribution(frame, fade)['preview_id'], previews[draft][fade]['preview_id'])
    first_a = contribution(frames[0], 'A')
    equal((first_a['value'], first_a['source']), (q(data['first_A'][draft]), {'kind': 'plan'}))
    equal(frames[0]['manual_source']['adjustment_id'], None)
    equal(frames[1]['manual_source']['adjustment_id'], adjustment['adjustment_id'])
    for frame in frames[1:]:
        held = contribution(frame, 'A')
        equal((held['value'], held['source']),
              (q(4), {'kind': 'hold', 'stop_id': stop['stop_id'], 'beat': 2}))
    closed = rig.call('playback', '/close', close)
    equal(closed['timeline'], [{**frame, 'notes': []} for frame in frames])
    rig.reopen_playback()
    equal(rig.call('playback', '/read', params={'close_id': close['close_id']}), closed)
    return {'draft': draft, 'wait': waiting, 'stop': stopped, 'review': closed}


def declined_stop_case(rig, data):
    rehearsal_id = 'live-declined'
    previews = prepare(rig, rehearsal_id, data)
    candidate = candidate_request(rehearsal_id, previews)
    rig.call('control', '/candidates', candidate)
    stop = {'rehearsal_id': rehearsal_id, 'candidate_id': candidate['candidate_id'],
            'fade_id': 'A', 'stop_id': 'declined-stop'}
    waiting = rig.call('playback', '/candidate-stop', stop, status=202)
    equal(waiting['status'], 'awaiting_selection')
    frames = [rig.tick(beat, rehearsal_id) for beat in (1, 2, 3)]
    equal([frame['total'] for frame in frames], [q(8), q(8), q(8)])


def candidate_checks(data):
    with live_rig() as rig:
        results = [selected_case(rig, data, draft) for draft in ('P', 'Q')]
        declined_stop_case(rig, data)
    print(json.dumps(results, ensure_ascii=False, indent=2))


def serve(port):
    playback = start_playback(ROOT / 'candidate-playback.sqlite3')
    try:
        with serve_control(ROOT / 'candidate-control.sqlite3', playback.url, port) as control:
            print(json.dumps({'service': 'control', 'url': control.url,
                              'playback': {'service': 'playback', 'url': playback.url}},
                             ensure_ascii=False), flush=True)
            control.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        playback.close()


def main():
    parser = argparse.ArgumentParser(description='Rehearsal candidate request examples')
    parser.add_argument('action', choices=('serve', 'probe', 'verify', 'demo'))
    parser.add_argument('--host', default='127.0.0.1', choices=('127.0.0.1',))
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    if args.action == 'serve':
        serve(args.port)
    elif args.action == 'probe':
        probe(sample())
    else:
        if args.action == 'verify':
            subprocess.run([sys.executable, '-B', 'check_project.py'], cwd=ROOT, check=True)
        candidate_checks(sample())


if __name__ == '__main__':
    main()
