import json
import os
import tempfile
import unittest
from unittest.mock import patch

import engine
import formats


class RefreshSafetyTests(unittest.TestCase):
    def test_internal_api_values_are_removed_from_public_lot(self):
        lot = {'id': '1', 'floor': '7', 'section': '3',
               'finishing': 'masterWardrobeBathroom, Чистовая, bayWindow',
               'due': 'fourth_quarter 2029', 'building': 'Корпус 1'}
        clean = formats.public_lot(lot)
        self.assertEqual(clean['finishing'], 'Чистовая')
        self.assertEqual(clean['due'], '2029')
        self.assertEqual(clean['section'], '3')
        self.assertNotIn('masterWardrobeBathroom', str(clean))
        self.assertNotIn('bayWindow', str(clean))

    def test_public_text_keeps_normal_russian_description(self):
        self.assertEqual(formats.public_text('Мастер-спальня с гардеробной и ванной'),
                         'Мастер-спальня с гардеробной и ванной')

    def test_source_summary_marks_validated_platform_complete(self):
        info = engine.source_info({'kind': 'api', 'schema': 'idalite', 'url': 'https://site/api'}, 93, 93)
        self.assertEqual(info['completeness'], 'confirmed')
        self.assertEqual(info['address'], 'https://site/api')

    def test_suspicious_refresh_is_saved_until_approval(self):
        with tempfile.TemporaryDirectory() as data:
            feeds = os.path.join(data, 'feeds')
            os.makedirs(feeds)
            spec = {'slug': 'demo', 'name': 'Demo', 'owner': '1', 'source': {'kind': 'api'},
                    'status': {'count': 100, 'ok': 'old'}}
            with open(os.path.join(feeds, 'demo.json'), 'w', encoding='utf-8') as fh:
                json.dump(spec, fh)
            records = [{'id': str(i)} for i in range(20)]
            details = {'old_count': 100, 'new_count': 20, 'message': 'Квартир стало 20 вместо 100'}
            with patch.object(engine, 'DATA', data), patch.object(engine, 'run_build', side_effect=engine.CatalogChange(details, records)):
                status = engine.refresh('demo')
            self.assertEqual(status['count'], 100)
            self.assertEqual(status['pending']['new_count'], 20)
            self.assertTrue(os.path.exists(os.path.join(data, 'pending', 'demo.json')))

            def approved(_spec, loaded, allow_change=False):
                self.assertTrue(allow_change)
                self.assertEqual(loaded, records)
                return {'count': 20, 'files': [], 'checks': {}}

            with patch.object(engine, 'DATA', data), patch.object(engine, 'run_build', side_effect=approved):
                status = engine.refresh('demo', approve=True)
            self.assertEqual(status['count'], 20)
            self.assertNotIn('pending', status)
            self.assertFalse(os.path.exists(os.path.join(data, 'pending', 'demo.json')))

    def test_broken_source_is_rediscovered_only_when_mapping_still_works(self):
        records = [{'id': '1', 'price': 9_000_000, 'area': 42}]
        spec = {
            'page': 'https://site.test/flats',
            'source': {'kind': 'api', 'url': 'https://site.test/api/old'},
            'map': {'id': 'id', 'price': 'price', 'area': 'area', 'rooms': None,
                    'oldprice': None, 'floor': None, 'floors_total': None,
                    'section': None, 'building': None, 'number': None,
                    'finishing': None, 'due': None, 'plan': None, 'url': None},
            'url_template': 'https://site.test/flats',
            'kinds': ['flat'],
        }
        new_source = {'kind': 'api', 'url': 'https://site.test/api/new'}
        with (patch.object(engine, 'load_records', side_effect=engine.FeedError('404')),
              patch.object(engine, 'discover', return_value=(new_source, records, ''))):
            actual = engine.load_records_resilient(spec)
        self.assertEqual(actual, records)
        self.assertEqual(spec['source'], new_source)
        self.assertEqual(spec['_source_recovered']['old'], 'https://site.test/api/old')


if __name__ == '__main__':
    unittest.main()
