from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from skibo.special_kibo_alarm import ConfirmedSightingGate
from src.map.discovery_journal import DiscoveryJournal
from src.map.special_notices import SpecialNoticeGate
from viewer.data import kibo_cycle_start


NOW = 1_800_000_000.


class SpecialNoticeTests(unittest.TestCase):
    def setUp(self):
        self.gate = SpecialNoticeGate()
        self.record = dict(run_id='run', map_id='felis', frame_id=1, fixed_site_id='site', position=[10, 20])

    def test_short_window_is_not_extended(self):
        self.assertTrue(self.gate.accept(self.record, NOW, 2))
        self.assertFalse(self.gate.accept(dict(self.record, frame_id=2), NOW + 299, 2))
        self.assertTrue(self.gate.accept(dict(self.record, frame_id=3), NOW + 301, 2))

    def test_scope_frame_and_site_conflicts(self):
        self.record['co_frame_buoy_ids'] = [180]
        for change in (dict(run_id='next'), dict(map_id='other'), dict(fixed_site_id='other'),
                       dict(frame_id=1), dict(co_frame_buoy_ids=['180'])):
            with self.subTest(change=change):
                gate = SpecialNoticeGate()
                self.assertTrue(gate.accept(self.record, NOW, 2))
                incoming = dict(self.record, frame_id=2, co_frame_buoy_ids=[])
                incoming.update(change)
                self.assertTrue(gate.accept(incoming, NOW + 1, 2))
        refresh = kibo_cycle_start(NOW)
        self.assertTrue(self.gate.accept(self.record, refresh - 1, 2))
        self.assertTrue(self.gate.accept(dict(self.record, frame_id=2, co_frame_buoy_ids=[]), refresh, 2))

    def test_proximity_requires_reliable_point_and_does_not_chain(self):
        self.assertTrue(self.gate.accept(self.record, NOW, 2))
        incoming = dict(run_id='run', map_id='felis', frame_id=2, player_pose=[10, 20],
                        bearing_fix=dict(snap=dict(status='ambiguous', best=dict(position=[10, 20]))))
        self.assertTrue(self.gate.accept(incoming, NOW + 1, 2))
        incoming['coordinate_anchor'] = dict(position=[20, 20])
        self.assertFalse(self.gate.accept(incoming, NOW + 2, 2))
        self.assertTrue(self.gate.accept(dict(incoming, frame_id=3, position=[21, 20]), NOW + 3, 2))

    def test_joint_catalog_point_matches_nearby_anchor_not_ambiguous_candidate(self):
        for status, notify in [('associated', False), ('ambiguous', True)]:
            with self.subTest(status=status):
                gate = SpecialNoticeGate()
                first = dict(run_id='run', map_id='felis', frame_id=10,
                             fixed_site_binding=dict(status=status, catalog_position=[12., 20.]))
                second = dict(run_id='run', map_id='felis', frame_id=11,
                              coordinate_anchor=dict(position=[10., 20.]))
                self.assertTrue(gate.accept(first, NOW, 2))
                self.assertEqual(gate.accept(second, NOW + 1, 2), notify)

    def test_flush_logs_and_keeps_both_records(self):
        with TemporaryDirectory() as folder:
            rows = [dict(self.record, id=f'icon_{index}', frame_id=index) for index in (1, 2)]
            original = deepcopy(rows)
            store = SimpleNamespace(records=rows, path=Path(folder) / 'sightings.json', flush=Mock())
            log = Mock()
            journal = DiscoveryJournal(detector=Mock(), sightings=store, egg_path=Path(folder) / 'eggs.json',
                                       map_id='felis', units_per_meter=2., radius_m=60., report={}, log=log,
                                       ocr=Mock(), show_count=Mock(), clock=SimpleNamespace(time=lambda: NOW))
            journal._unnotified_ids = [record['id'] for record in rows]
            journal.flush()
            self.assertEqual([call.kwargs['notify'] for call in log.call_args_list], [True, False])
            self.assertEqual(rows, original)
            store.flush.assert_called_once()

    def test_alarm_new_reference_same_site(self):
        gate = ConfirmedSightingGate()
        for index, expected in [(1, True), (2, False), (3, True)]:
            snapshot = SimpleNamespace(run_id='run', map_id='felis', published_at=NOW + index, units_per_meter=2.)
            record = dict(self.record, classification='special_kibo', frame_id=index)
            item = dict(ref=str(index), run_id='run', first_seen=NOW + index, raw_record=record,
                        source_provenance=dict(storage='live', published_at=snapshot.published_at))
            group = dict(position_allowed=True, position=[10, 20], classification='special_kibo',
                         cycle_start=kibo_cycle_start(NOW), fixed_site_id='site' if index < 3 else 'other',
                         members=[item], representative_ref=item['ref'])
            data = dict(sightings=[item], groups=[group])
            self.assertEqual(gate.receive(snapshot, data, {}, cycle=kibo_cycle_start(NOW), armed_at=NOW), expected)
