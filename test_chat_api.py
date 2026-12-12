"""Regresión HTTP del chat con coordinador falso: sin claves ni llamadas externas."""
import importlib.util
import json
from pathlib import Path
import types
import unittest
from unittest.mock import patch


class FakeClient:
    def generate_content(self, prompt):
        return 'NO_SEARCH'

    def generate_content_stream(self, prompt, system_instruction=None):
        yield 'Respuesta de prueba'


class FakeCoordinator:
    def __init__(self):
        self.gemini_client = FakeClient()


class ChatHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake = types.ModuleType('agent_coordinator')
        fake.AgentCoordinator = FakeCoordinator
        spec = importlib.util.spec_from_file_location(
            'rom_chat_fixture', Path(__file__).with_name('app.py'))
        module = importlib.util.module_from_spec(spec)
        with patch.dict('sys.modules', {'agent_coordinator': fake}):
            spec.loader.exec_module(module)
        cls.client = module.app.test_client()

    def events(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'text/event-stream')
        return [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines()
                if line.startswith('data: ')]

    def test_get_eventsource(self):
        events = self.events(self.client.get('/api/chat', query_string={'message': 'hola'}))
        self.assertEqual(events[-1], {'status': 'done'})
        self.assertIn({'status': 'chunk', 'text': 'Respuesta de prueba'}, events)

    def test_post_json(self):
        events = self.events(self.client.post('/api/chat', json={'message': 'hola'}))
        self.assertEqual(events[-1], {'status': 'done'})
        self.assertIn({'status': 'chunk', 'text': 'Respuesta de prueba'}, events)

    def test_empty_messages(self):
        for method, kwargs in [('get', {}), ('post', {'json': {'message': '  '}})]:
            with self.subTest(method=method):
                events = self.events(getattr(self.client, method)('/api/chat', **kwargs))
                self.assertEqual(events, [{'status': 'error', 'message': 'Mensaje vacío.'}])

    def test_invalid_json_payloads(self):
        for payload in [[], 'hola', 42, {'message': None}, {'message': 42}]:
            with self.subTest(payload=payload):
                events = self.events(self.client.post('/api/chat', json=payload))
                self.assertEqual(events, [{'status': 'error', 'message': 'Mensaje vacío.'}])

    def test_malformed_json(self):
        events = self.events(self.client.post('/api/chat', data='{', content_type='application/json'))
        self.assertEqual(events, [{'status': 'error', 'message': 'Mensaje vacío.'}])


if __name__ == '__main__':
    unittest.main()
