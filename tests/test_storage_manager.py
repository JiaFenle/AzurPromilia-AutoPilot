"""合成临时数据，测试文件清单、预览复核与本地 API 互斥。"""
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from skibo.server.app import create_app
from skibo.storage_manager import CORRIDORS, PROTECTED, RUN_ROOT, StorageManager


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.manager = StorageManager(self.root, {'a' * 64})
        self.run = 'c' * 32
        self.base = f'{RUN_ROOT}/{self.run}/'

    def write(self, relative, data='1234'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding='utf-8')
        return path

    def test_batch_filters_and_preview_do_not_delete_other_files(self):
        self.write(self.base + 'summary.json', json.dumps(dict(map_id='felis', finalized=True)))
        trace = self.write(self.base + 'autopilot/route_1/trace.jsonl')
        debug = self.base + 'failure_debug/' + 'b' * 32 + '/'
        shot = self.write(debug + 'latest_capture.jpg')
        keep = [self.write(self.base + name) for name in (
            'egg_evidence/egg.jpg', 'special_icons/icon_patch32.png', 'special_icons/classifications.json',
            'special_icons/candidates/negative.png', 'eggs.json', 'autopilot/route_1/other.png',
            'minimap_review/00001.png', 'minimap_review/review.json', 'special_icons/sightings.json',
            'special_icons/first_review/icon_0001/003.jpg', 'special_icons/rescan/rescan-001/001.jpg')]
        keep.append(self.write(debug + 'annotated.jpg'))
        keep.extend(self.write(name) for name in ('assets/map/felis.png', 'local-ocr/model.onnx',
                                                    'config/settings.json', 'routes/felis.json', 'logs/manual.log'))
        self.assertEqual(self.manager.preview(['trace'], mid='sprout_valley')['count'], 0)
        self.assertEqual(self.manager.preview(['debug'], current_run=self.run)['count'], 0)
        for category in PROTECTED:
            with self.assertRaises(ValueError):
                self.manager.preview([category])
        preview = self.manager.preview(['debug', 'trace'], mid='felis', run=self.run)
        self.assertEqual((preview['count'], preview['size']), (2, 8))
        trace.write_text('changed')
        keep.append(self.write(self.base + 'failure_debug/new.jpg'))
        result = self.manager.cleanup(preview['token'])
        self.assertEqual(result, dict(count=1, size=4, skipped=1))
        self.assertFalse(shot.exists())
        self.assertTrue(trace.exists())
        self.assertTrue(all(path.exists() for path in keep))
        with self.assertRaises(ValueError):
            self.manager.cleanup(preview['token'])

    def test_unfinished_invalid_and_persistent_reports_stay_protected(self):
        self.write(self.base + 'autopilot/trace.jsonl')
        for contents in ('{}', '{"map_id":"felis","finalized":true,',
                         '{"map_id":"felis","finalized":false,"other":{"finalized":true}}'):
            self.write(self.base + 'summary.json', contents)
            self.assertEqual(self.manager.preview(['trace'])['count'], 0)
        run = 'persistent_scan_sprout_valley_20260101_120000'
        for name in ('special_icons/icon.png', 'egg_evidence/egg.jpg', 'autopilot/trace.jsonl', 'failure_debug/test.png'):
            self.write(f'{RUN_ROOT}/{run}/{name}')
        usage, _ = self.manager.scan(mid='sprout_valley', run=run)
        self.assertEqual(usage['groups']['persistent']['size'], 8)
        self.assertEqual(usage['groups']['special']['size'], 4)
        self.assertEqual(usage['groups']['eggs']['size'], 4)
        self.assertEqual(self.manager.preview(['trace', 'debug'], run=run)['count'], 0)

    def test_age_and_current_session(self):
        log = self.write('logs/desktop-20260201-123456-' + 'b' * 32 + '.log')
        self.write(f'logs/startup-123-{os.getpid()}.jsonl')
        old = self.write('logs/startup-101-999999999.jsonl')
        yesterday = time.time() - 4 * 86400
        os.utime(old, (yesterday, yesterday))
        handler = logging.FileHandler(log)
        self.addCleanup(handler.close)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.assertEqual(self.manager.preview(['logs'], days=7)['count'], 0)
        self.assertEqual(self.manager.preview(['logs'], days=3)['count'], 1)
        update = self.write('downloads/AzurPromilia-AutoPilot-v0.3.0-89.zip')
        self.write('downloads/AzurPromilia-AutoPilot-v0.3.0-88.zip.part')
        self.write('downloads/custom.zip')
        preview = self.manager.preview(['logs', 'updates'])
        self.assertEqual(preview['count'], 2)
        result = self.manager.cleanup(preview['token'], current_update=update)
        self.assertEqual(result['skipped'], 1)
        self.assertTrue(update.exists() and log.exists())
        self.assertFalse(old.exists())

    def test_corridors_and_only_unreferenced_resources(self):
        valid = self.write('resource_setup/objects/' + 'a' * 64 + '.webp')
        expired = self.write('resource_setup/objects/' + 'b' * 64 + '.webp')
        corridor = self.write(f'{CORRIDORS}/felis/route.png')
        self.assertEqual(StorageManager(self.root, set()).preview(['resources'])['count'], 0)
        preview = self.manager.preview(['corridors', 'resources'])
        self.assertTrue(preview['corridors'])
        with self.assertRaises(ValueError):
            self.manager.cleanup(preview['token'])
        self.assertTrue(corridor.exists())
        self.manager.cleanup(self.manager.preview(['corridors', 'resources'])['token'], True)
        self.assertTrue(valid.exists())
        self.assertFalse(expired.exists() or corridor.exists())

    def test_recheck_active_generation(self):
        base = 'resource_setup/display_generations/' + 'c' * 24 + '/'
        old, active = 'a' * 32, 'b' * 32
        path = self.write(base + old + '/meta.json')
        os.utime(path, (1, 1))
        self.write(base + active + '/meta.json', '{"complete": true}')
        self.write(base + 'active.json', json.dumps(dict(generation=active)))
        preview = self.manager.preview(['resources'])
        self.assertEqual(preview['count'], 1)
        self.write(base + 'active.json', json.dumps(dict(generation=old)))
        self.assertEqual(self.manager.cleanup(preview['token'])['skipped'], 1)
        self.assertTrue(path.exists())

    def test_expiration_supersession_and_out_of_scope_filters(self):
        self.write('logs/startup-123-999999999.jsonl')
        old = self.manager.preview(['logs'])
        current = self.manager.preview(['logs'])
        with self.assertRaises(ValueError):
            self.manager.cleanup(old['token'])
        with patch('skibo.storage_manager.time.monotonic', return_value=time.monotonic() + 181):
            with self.assertRaises(ValueError):
                self.manager.cleanup(current['token'])
        for params in (dict(mid='other'), dict(run='invalid'), dict(days=-1)):
            with self.assertRaises(ValueError):
                self.manager.preview(['logs'], **params)

    def test_http_contracts_and_mutual_exclusion(self):
        old = self.write('logs/startup-123-999999999.jsonl')
        runtime = SimpleNamespace(simulate=True, snapshot=Mock(return_value={}))
        app = create_app(runtime, self.root, token='fixture', readonly=False)
        self.addCleanup(app.state.api.special_kibo_alarm.close)
        client = TestClient(app, base_url='http://localhost')
        self.addCleanup(client.close)
        endpoint = '/api/storage/'
        self.assertEqual(client.get(endpoint + 'usage').status_code, 401)
        client.headers['X-Kibo-Token'] = 'fixture'
        response = client.get(endpoint + 'usage')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(response.json()['groups']['logs']['available'], 4)
        body = {'categories': ['logs']}
        self.assertEqual(client.post(endpoint + 'preview', json=dict(body, paths=['ignored'])).status_code, 422)
        self.assertEqual(client.post(endpoint + 'preview', json=dict(categories=['reports'])).status_code, 400)
        preview = client.post(endpoint + 'preview', json=body).json()
        confirm = dict(token=preview['token'])
        api = app.state.api
        with patch.object(api, 'readonly', True):
            self.assertEqual(client.post(endpoint + 'preview', json=body).status_code, 403)
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 403)
        for state in ('running', 'preparing', 'paused', 'enabled'):
            runtime.snapshot.return_value = {state: True}
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 409)
        runtime.snapshot.return_value = {}
        with patch.object(runtime, 'runner', SimpleNamespace(stopping=True), create=True):
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 409)
        with patch.object(api._resources(), 'worker_active', return_value=True):
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 409)
        with patch('skibo.github_update.UpdateDownloader.status', return_value={'status': 'downloading'}):
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 409)
        with patch.object(api, '_map_display', SimpleNamespace(preparing=lambda: True)):
            self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).status_code, 409)
        self.assertTrue(old.exists())
        self.assertEqual(client.post(endpoint + 'cleanup', json=confirm).json()['count'], 1)
        self.assertFalse(old.exists())
