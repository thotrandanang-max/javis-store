"""Live-MCP media routing, account selection, and vault boundaries, without network calls."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import types
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
core = types.SimpleNamespace(CONNECTOR_ID='zalo', CLI_PACKAGE='test-only', DEFAULT_TIMEOUT=120,
                             connections=lambda: [], is_timeout=lambda error: 'giây chưa xong' in str(error))
spec = importlib.util.spec_from_file_location('zalo_send_media_under_test',
    ROOT / 'packs/javis.zalo/plugins/zalo-extras/send_media.py')
plugin = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'zalo_cli': core}):
    spec.loader.exec_module(plugin)


class SendMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Keep test files available for failure analysis; no cleanup of data.
        self.root = Path(tempfile.mkdtemp(prefix='zalo-media-retained-'))
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        (self.vault / 'image.png').write_bytes(b'image fixture')
        (self.vault / 'report.pdf').write_bytes(b'PDF fixture')
        self.context = types.SimpleNamespace(vault_root=self.vault)
        self.connections = [{'id': 'selected-account', 'label': 'Selected', 'home': '/selected-session'}]
        self.sender = AsyncMock(return_value=(True, {'success': True, 'messageIds': ['receipt']}, ''))

    async def send(self, paths=None, **overrides):
        arguments = {'thread_id': 'test-thread', 'connection_id': 'selected-account',
                     'paths': paths or ['image.png']}
        arguments.update(overrides)
        with patch.object(plugin, '_ket_noi_zalo', return_value=self.connections), patch.object(core, 'send_files', self.sender, create=True):
            return await plugin._send(arguments, self.context)

    async def test_images_use_mcp_and_return_receipts(self):
        result = json.loads(await self.send(caption='literal & | $() caption', thread_type=1))
        self.assertTrue(result['ok'])
        self.assertEqual(result['kind'], 'image')
        self.assertEqual(result['messageIds'], ['receipt'])
        self.assertEqual(self.sender.call_args.args, ('selected-account', '/selected-session', 'test-thread',
            [(self.vault / 'image.png').resolve()], 1, 'literal & | $() caption'))

    async def test_fifty_images_reach_core_batching(self):
        result = json.loads(await self.send(['image.png'] * 50))
        self.assertEqual(result['sent'], 50)
        self.assertEqual(len(self.sender.call_args.args[3]), 50)
        self.sender.assert_awaited_once()

    async def test_more_than_fifty_images_are_rejected(self):
        result = await self.send(['image.png'] * 51)
        self.assertTrue(result.startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_regular_files_use_mcp(self):
        result = json.loads(await self.send(['report.pdf']))
        self.assertEqual(result['kind'], 'file')
        self.sender.assert_awaited_once()

    async def test_more_than_ten_regular_files_are_rejected(self):
        result = await self.send(['report.pdf'] * 11)
        self.assertTrue(result.startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_bmp_is_a_regular_file(self):
        (self.vault / 'image.bmp').write_bytes(b'BM')
        self.assertEqual(json.loads(await self.send(['image.bmp']))['kind'], 'file')

    async def test_mixed_batch_is_rejected(self):
        self.assertTrue((await self.send(['image.png', 'report.pdf'])).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_outside_path_is_rejected(self):
        outside = self.root / 'private-fixture.txt'
        outside.write_bytes(b'not for sending')
        self.assertTrue((await self.send([str(outside)])).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_symlink_escape_is_rejected(self):
        outside = self.root / 'private-fixture.txt'
        outside.write_bytes(b'not for sending')
        (self.vault / 'link.png').symlink_to(outside)
        self.assertTrue((await self.send(['link.png'])).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_missing_source_is_rejected(self):
        self.assertTrue((await self.send(['missing.png'])).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_multiple_accounts_require_selection(self):
        self.connections.append({'id': 'second-account', 'label': 'Second', 'home': '/other-session'})
        self.assertTrue((await self.send(connection_id='')).startswith('ERROR:'))
        self.sender.assert_not_awaited()
        result = json.loads(await self.send(connection_id='second-account'))
        self.assertEqual(result['account'], 'Second')
        self.assertEqual(self.sender.call_args.args[:2], ('second-account', '/other-session'))

    async def test_no_connections_is_rejected(self):
        self.connections.clear()
        self.assertTrue((await self.send()).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_invalid_thread_type_does_not_guess_private(self):
        self.assertTrue((await self.send(thread_type=7)).startswith('ERROR:'))
        self.sender.assert_not_awaited()

    async def test_no_npx_is_needed_for_existing_mcp(self):
        with patch.object(plugin.shutil, 'which', return_value=None):
            self.assertTrue(json.loads(await self.send())['ok'])

    async def test_uncertain_or_partial_delivery_is_not_retried(self):
        for reason in ['quá 120 giây chưa xong', 'partial delivery (10/25 confirmed)', 'uncertain delivery']:
            self.sender.reset_mock()
            self.sender.return_value = (False, None, reason)
            result = await self.send()
            self.assertTrue(result.startswith('ERROR:'))
            self.assertIn('inspect the chat', result)
            self.sender.assert_awaited_once()

    async def test_registration_keeps_full_permission_and_tool_contract(self):
        registrations = []
        plugin.register(types.SimpleNamespace(register_tool=lambda **arguments: registrations.append(arguments)))
        self.assertEqual(len(registrations), 1)
        self.assertEqual(registrations[0]['name'], 'zalo_send_image')
        self.assertEqual(registrations[0]['min_mode'], 'full')
        self.assertIn('connection_id', registrations[0]['schema']['properties'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
