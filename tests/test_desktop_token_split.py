"""The Desktop token breakdown uses the same profile rollup as the total."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.desktop.runtime import RuntimeService


class DesktopTokenSplitTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, incoming, outgoing, *, complete=True, generations=1):
        rollup = Mock()
        rollup.summary.return_value = {
            'available': True, 'coverage': {'backfill_complete': complete},
            'work': {'accepted_generations': generations,
                     'input_tokens': incoming, 'output_tokens': outgoing},
        }
        service = RuntimeService(SimpleNamespace(), SimpleNamespace(config=SimpleNamespace()),
                                 usage=rollup)
        with patch('src.desktop.runtime.render_usage', return_value='report'):
            result = await service.handle('usage.get', {'period': '24h'})
        rollup.summary.assert_called_once_with('24h')
        return result

    async def test_preserves_direction_and_precision(self):
        answer = await self.read({'total': 1234}, {'total': 56, 'legacy_estimated': 1})
        self.assertEqual(answer['input_tokens'], {'value': 1234, 'kind': 'measured'})
        self.assertEqual(answer['output_tokens'], {'value': 56, 'kind': 'estimated'})
        self.assertEqual(answer['tokens'], {'value': 1290, 'kind': 'estimated'})

    async def test_missing_is_not_zero(self):
        answer = await self.read({'total': 27, 'unknown_generations': 1}, {'total': 0})
        self.assertEqual(answer['output_tokens'], {'value': 0, 'kind': 'measured'})
        for key in ('tokens', 'input_tokens'):
            self.assertEqual(answer[key], {'value': None, 'kind': 'unknown'})

    async def test_incomplete_index(self):
        empty = await self.read({'total': 0}, {'total': 0}, complete=False, generations=0)
        partial = await self.read({'total': 32}, {'total': 6}, complete=False)
        for key in ('tokens', 'input_tokens', 'output_tokens'):
            self.assertIsNone(empty[key]['value'])
            self.assertEqual(partial[key]['kind'], 'estimated')
