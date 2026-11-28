import tempfile
import unittest

from tests.fixture import RehearsalRig, q
from candidate_lab import candidate_request, prepare, sample


class CandidateContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.rig = self.enterContext(RehearsalRig(self.directory))
        self.data = sample()
        self.rid = 'river-cand'
        self.previews = prepare(self.rig, self.rid, self.data)
        self.candidate = candidate_request(self.rid, self.previews)
        self.identity = {key: self.candidate[key] for key in ('rehearsal_id', 'candidate_id')}

    def _install(self):
        return self.rig.call('control', '/candidates', self.candidate)

    def test_invalid_draft_shapes_are_rejected(self):
        bad_labels = {**self.candidate, 'drafts': {
            'P': self.candidate['drafts']['P'], 'R': self.candidate['drafts']['Q'],
        }}
        self.assertEqual(
            self.rig.call('control', '/candidates', bad_labels, status=400)['error'],
            'INVALID_DRAFTS',
        )
        mismatched = {**self.candidate, 'drafts': {
            'P': {'A': 1, 'B': 2}, 'Q': {'A': 3, 'C': 4},
        }}
        self.assertEqual(
            self.rig.call('control', '/candidates', mismatched, status=400)['error'],
            'INVALID_DRAFTS',
        )
        one_fade = {**self.candidate, 'drafts': {
            'P': {'A': 1}, 'Q': {'A': 3},
        }}
        self.assertEqual(
            self.rig.call('control', '/candidates', one_fade, status=400)['error'],
            'INVALID_DRAFTS',
        )

    def test_conflicting_order_and_unknown_preview(self):
        self._install()
        other = {**self.candidate, 'candidate_id': 'edition-other'}
        self.assertEqual(
            self.rig.call('control', '/candidates', other, status=409)['error'],
            'CANDIDATE_CONFLICT',
        )
        unknown = {
            'rehearsal_id': 'river-fresh', 'candidate_id': 'x',
            'drafts': {'P': {'A': 999, 'B': 2}, 'Q': {'A': 3, 'B': 4}},
        }
        self.rig.call('control', '/open', {
            'rehearsal_id': 'river-fresh', **self.data['opening'],
        })
        self.assertEqual(
            self.rig.call('control', '/candidates', unknown, status=404)['error'],
            'PREVIEW_NOT_FOUND',
        )

    def test_installed_rehearsal_blocks_ordinary_writes_on_both_sides(self):
        self._install()
        issue = {
            'rehearsal_id': self.rid, 'fade_id': 'A',
            'preview_id': self.previews['P']['A']['preview_id'],
        }
        self.assertEqual(
            self.rig.call('control', '/issue', issue, status=409)['error'],
            'CANDIDATE_REHEARSAL',
        )
        self.assertEqual(
            self.rig.call('control', '/stop', {
                **self.identity, 'fade_id': 'A', 'stop_id': 's1',
            }, status=409)['error'],
            'CANDIDATE_REHEARSAL',
        )
        self.assertEqual(
            self.rig.call('playback', '/issue', {
                **issue, 'curve': self.previews['P']['A']['curve'],
            }, status=409)['error'],
            'CANDIDATE_REHEARSAL',
        )
        self.assertEqual(
            self.rig.call('playback', '/stop', {
                'rehearsal_id': self.rid, 'fade_id': 'A', 'stop_id': 's2',
            }, status=409)['error'],
            'CANDIDATE_REHEARSAL',
        )

    def test_unequal_freeze_is_awaiting_and_not_registered(self):
        self._install()
        stop = {**self.identity, 'fade_id': 'A', 'stop_id': 'early-stop'}
        waiting = self.rig.call('playback', '/candidate-stop', stop, status=202)
        self.assertEqual(waiting, {'status': 'awaiting_selection'})
        frames = [self.rig.tick(beat, self.rid) for beat in (1, 2, 3)]
        self.assertEqual([frame['total'] for frame in frames], [q(8), q(8), q(8)])
        # The rejected stop id can be reused because nothing was registered.
        retry = self.rig.call('playback', '/candidate-stop', stop)
        self.assertEqual((retry['status'], retry['beat'], retry['contribution']),
                         ('confirmed', 4, q(0)))

    def test_selection_requires_installed_candidate_and_rejects_changes(self):
        self._install()
        selection = {**self.identity, 'selection_id': 'pick', 'draft': 'P'}
        self.rig.call('playback', '/selection', {
            **selection, 'candidate_id': 'other',
        }, status=409)
        self.assertEqual(
            self.rig.call('control', '/selection', {
                **selection, 'draft': 'X',
            }, status=400)['error'],
            'INVALID_DRAFT',
        )
        self.rig.call('control', '/selection', selection)
        self.assertEqual(
            self.rig.call('control', '/selection', {
                **selection, 'draft': 'Q',
            }, status=409)['error'],
            'SELECTION_CONFLICT',
        )
        self.assertEqual(
            self.rig.call('control', '/selection', {
                **selection, 'selection_id': 'pick-2',
            }, status=409)['error'],
            'SELECTION_CONFLICT',
        )
        self.assertEqual(
            self.rig.call('control', '/selection', selection)['status'], 'selected',
        )

    def test_tick_waits_when_draft_totals_diverge(self):
        self._install()
        self.rig.tick(1, self.rid)
        stop = {**self.identity, 'fade_id': 'A', 'stop_id': 'hold-a'}
        self.assertEqual(self.rig.call('playback', '/candidate-stop', stop)['beat'], 2)
        self.rig.tick(2, self.rid)
        self.assertEqual(
            self.rig.tick(3, self.rid, status=202)['status'], 'awaiting_selection',
        )
        self.rig.call('control', '/selection', {
            **self.identity, 'selection_id': 'pick-q', 'draft': 'Q',
        })
        third = self.rig.tick(3, self.rid)
        self.assertEqual(third['total'], q(10))
        self.assertEqual((third['candidate_id'], third['draft'], third['provenance']),
                         (self.identity['candidate_id'], 'Q', 'selected'))

    def test_close_and_excerpt_await_selection_then_materialize(self):
        self._install()
        self.rig.tick(1, self.rid)
        self.assertEqual(
            self.rig.call('playback', '/close', {
                'rehearsal_id': self.rid, 'close_id': 'c1',
            }, status=202)['status'],
            'awaiting_selection',
        )
        self.rig.call('playback', '/read', params={'close_id': 'c1'}, status=404)
        self.rig.call('control', '/selection', {
            **self.identity, 'selection_id': 'pick-p', 'draft': 'P',
        })
        frames = self.rig.excerpt(1, 1, self.rid)['frames']
        self.assertEqual(frames[0]['provenance'], 'selected')
        self.assertEqual(frames[0]['draft'], 'P')
        closed = self.rig.call('playback', '/close', {
            'rehearsal_id': self.rid, 'close_id': 'c1',
        })
        self.assertEqual(closed['timeline'][0]['total'], q(8))
        self.rig.reopen_playback()
        self.assertEqual(
            self.rig.call('playback', '/read', params={'close_id': 'c1'}), closed,
        )


if __name__ == '__main__':
    unittest.main()
