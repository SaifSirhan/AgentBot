import importlib
import unittest


class Endpoint:
    def __init__(self, level=0.35, muted=1):
        self.level = level
        self.muted = muted
        self.writes = []
        self.ignore_level = False
        self.fail_mute = False

    def GetMasterVolumeLevelScalar(self):
        return self.level

    def GetMute(self):
        return self.muted

    def SetMasterVolumeLevelScalar(self, value, context):
        self.writes.append(('level', value))
        if not self.ignore_level:
            self.level = value

    def SetMute(self, value, context):
        self.writes.append(('mute', value))
        if self.fail_mute:
            raise OSError('device disappeared')
        self.muted = value


class VolumeUndoTests(unittest.TestCase):
    def setUp(self):
        try:
            self.api = importlib.import_module('volume_undo')
        except ModuleNotFoundError:
            self.fail('Volume undo implementation is missing')
        self.undo = self.api.VolumeUndo()
        self.endpoint = Endpoint()
        self.device_id = 'speakers-A'
        self.device = lambda: (self.device_id, self.endpoint)

    def test_noop_preserves_existing_setter_calls(self):
        self.endpoint.level, self.endpoint.muted = 0.5, 0
        self.undo.change(self.device, level=0.5)
        self.assertEqual(self.endpoint.writes, [('mute', 0), ('level', 0.5)])

    def test_percentage_change_restores_level_and_mute_once(self):
        self.assertEqual(self.undo.change(self.device, level=0.6), 'Volume set to 60%.')
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.6, 0))
        result = self.undo.restore(self.device)
        self.assertEqual(result.state, 'done')
        self.assertTrue(result.evidence)
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.35, 1))
        self.endpoint.writes.clear()
        self.assertEqual(self.undo.restore(self.device).state, 'failed')
        self.assertEqual(self.endpoint.writes, [])

    def test_mute_and_unmute_preserve_the_level(self):
        for muted in (0, 1):
            with self.subTest(muted=muted):
                self.endpoint.muted = 1 - muted
                self.undo.change(self.device, muted=muted)
                self.assertEqual(self.endpoint.muted, muted)
                self.assertEqual(self.undo.restore(self.device).state, 'done')
                self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.35, 1 - muted))

    def test_only_latest_change_is_retained(self):
        self.undo.change(self.device, level=0.5)
        self.undo.change(self.device, level=0.6)
        self.assertEqual(self.undo.restore(self.device).state, 'done')
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.5, 0))
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_changed_device_refuses_without_writes(self):
        self.undo.change(self.device, level=0.6)
        self.device_id = 'speakers-B'
        self.endpoint.writes.clear()
        result = self.undo.restore(self.device)
        self.assertEqual(result.state, 'failed')
        self.assertIn('device', result.message.lower())
        self.assertEqual(self.endpoint.writes, [])
        self.device_id = 'speakers-A'
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_external_level_or_mute_change_invalidates_undo(self):
        for field, value in (('level', 0.7), ('muted', 1)):
            with self.subTest(field=field):
                self.setUp()
                self.undo.change(self.device, level=0.6)
                setattr(self.endpoint, field, value)
                self.endpoint.writes.clear()
                self.assertEqual(self.undo.restore(self.device).state, 'failed')
                self.assertEqual(self.endpoint.writes, [])
                self.assertEqual(getattr(self.endpoint, field), value)

    def test_noop_does_not_replace_last_real_change(self):
        self.undo.change(self.device, level=0.6)
        self.undo.change(self.device, level=0.6)
        self.assertEqual(self.undo.restore(self.device).state, 'done')
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.35, 1))

    def test_new_session_has_no_undo(self):
        self.assertEqual(self.undo.restore(self.device).state, 'failed')
        self.assertEqual(self.endpoint.writes, [])

    def test_restore_that_does_not_take_effect_is_unverified_not_done(self):
        self.undo.change(self.device, level=0.6)
        self.endpoint.ignore_level = True
        result = self.undo.restore(self.device)
        self.assertEqual(result.state, 'unverified')
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_partial_restore_error_is_unverified_and_cannot_be_replayed(self):
        self.undo.change(self.device, level=0.6)
        self.endpoint.fail_mute = True
        result = self.undo.restore(self.device)
        self.assertEqual(result.state, 'unverified')
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_failed_change_does_not_leave_an_old_undo(self):
        self.undo.change(self.device, level=0.6)
        self.endpoint.fail_mute = True
        result = self.undo.change(self.device, level=0.7)
        self.assertEqual(result.state, 'unverified')
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_readback_mismatch_does_not_report_success_or_arm_undo(self):
        self.endpoint.ignore_level = True
        result = self.undo.change(self.device, level=0.6)
        self.assertEqual(result.state, 'unverified')
        self.assertEqual(self.undo.restore(self.device).state, 'failed')

    def test_concurrent_restore_can_only_consume_one_change(self):
        from concurrent.futures import ThreadPoolExecutor
        self.undo.change(self.device, level=0.6)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.undo.restore(self.device), range(2)))
        self.assertEqual(sorted(result.state for result in results), ['done', 'failed'])
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.35, 1))

    def test_a_change_cannot_interleave_with_a_restore_in_progress(self):
        from threading import Event, Thread

        self.assertEqual(self.undo.change(self.device, level=0.6), 'Volume set to 60%.')
        blocked, release = Event(), Event()
        self.addCleanup(release.set)
        applied = self.endpoint.SetMute

        def blocking_set_mute(value, context):
            applied(value, context)
            if not blocked.is_set():
                blocked.set()
                release.wait(10)

        self.endpoint.SetMute = blocking_set_mute
        observed, restore_result, changed = [], [], Event()

        def restore_now():
            restore_result.append(self.undo.restore(self.device))

        def change_now():
            def watching_device():
                observed.append((self.endpoint.level, self.endpoint.muted))
                return (self.device_id, self.endpoint)

            self.undo.change(watching_device, level=0.9)
            changed.set()

        restore_thread = Thread(target=restore_now, daemon=True)
        restore_thread.start()
        self.assertTrue(blocked.wait(10), 'restore never reached its first write')
        change_thread = Thread(target=change_now, daemon=True)
        change_thread.start()
        self.assertFalse(changed.wait(0.5), 'a change ran while a restore was mid-write')
        release.set()
        restore_thread.join(30)
        change_thread.join(30)
        self.assertFalse(restore_thread.is_alive() or change_thread.is_alive())
        self.assertEqual(restore_result[0].state, 'done')
        self.assertEqual(observed, [(0.35, 1)], 'the change did not read the restored state')
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.9, 0))
        self.assertEqual(self.undo.restore(self.device).state, 'done')
        self.assertEqual((self.endpoint.level, self.endpoint.muted), (0.35, 1))

    def test_saved_record_keeps_neither_the_endpoint_nor_the_getter(self):
        import dataclasses

        self.assertEqual(self.undo.change(self.device, level=0.6), 'Volume set to 60%.')
        record = self.undo._last
        self.assertIsNotNone(record)
        self.assertEqual({field.name for field in dataclasses.fields(record)},
                         {'device_id', 'before', 'after'})
        seen, pending = set(), [record]
        while pending:
            value = pending.pop()
            if id(value) in seen:
                continue
            seen.add(id(value))
            self.assertIsNot(value, self.endpoint)
            self.assertIsNot(value, self.device)
            if isinstance(value, (str, bytes, int, float, bool, type(None))):
                continue
            if isinstance(value, (tuple, list, set, frozenset)):
                pending.extend(value)
            elif isinstance(value, dict):
                pending.extend(value.values())
            elif not isinstance(value, type) and hasattr(value, '__dict__'):
                pending.extend(vars(value).values())
        for value in vars(self.undo).values():
            self.assertIsNot(value, self.endpoint)
            self.assertIsNot(value, self.device)

    def test_invalid_audio_readback_and_identity_fail_before_writes(self):
        for identity, level in (('', 0.5), ('x' * 1025, 0.5), ('speakers', float('nan')),
                                ('speakers', 2.0)):
            with self.subTest(identity_length=len(identity), level=level):
                self.endpoint.level = level
                result = self.undo.change(lambda: (identity, self.endpoint), level=0.6)
                self.assertEqual(result.state, 'failed')
                self.assertEqual(self.endpoint.writes, [])

    def test_unreadable_device_fails_before_any_write(self):
        def missing():
            raise OSError('no device')
        self.assertEqual(self.undo.change(missing, level=0.6).state, 'failed')
        self.assertEqual(self.endpoint.writes, [])


class VolumeIntegrationTests(unittest.TestCase):
    def test_legacy_device_identity_reaches_the_existing_activate_path(self):
        import ast
        from pathlib import Path
        from types import SimpleNamespace

        tree = ast.parse((Path(__file__).resolve().parents[1] / 'agent.py').read_text(encoding='utf-8'))
        endpoint = Endpoint()
        device = SimpleNamespace(GetId=lambda: 'legacy-speakers', Activate=lambda *args: endpoint)
        env = {'AudioUtilities': SimpleNamespace(GetSpeakers=lambda: device),
               'IAudioEndpointVolume': SimpleNamespace(_iid_='test'), 'CLSCTX_ALL': 0,
               'cast': lambda value, pointer: value, 'POINTER': lambda value: value}
        for name in ('_get_volume_interface', '_get_volume_device'):
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            exec(compile(ast.Module(body=[node], type_ignores=[]), '<device>', 'exec'), env)
        self.assertEqual(env['_get_volume_device'](), ('legacy-speakers', endpoint))

    def test_native_schema_and_alias_dispatch_keep_undo_system_control(self):
        from tests.test_launcher_outcomes import DispatcherOutcomeTests, extract
        import native_tools
        import volume_undo
        import prompt_catalog
        import tool_registry

        harness = DispatcherOutcomeTests()
        harness.setUp()
        endpoint = Endpoint()
        env = harness.env
        env.update({'VOLUME_UNDO': volume_undo.VolumeUndo(), 'PYCAW_AVAILABLE': True,
                    '_get_volume_device': lambda: ('speakers-A', endpoint),
                    're': importlib.import_module('re')})
        extract('set_volume', env)
        extract('undo_volume', env)
        self.assertEqual(env['execute_tool']({'tool': 'set_volume', 'input': '60'}),
                         'Volume set to 60%.')
        result = env['execute_tool']({'tool': 'system', 'input': {'action': 'undo_volume'}})
        self.assertEqual(getattr(result, 'state', None), 'done', repr(result))
        self.assertEqual((endpoint.level, endpoint.muted), (0.35, 1))
        spec = env['TOOL_REGISTRY'].get('system')
        self.assertEqual(tool_registry.effective_effect_class(spec, {'action': 'undo_volume'}),
                         'system_control')
        wire = native_tools.build_specs(['system'], env['TOOL_REGISTRY'], lambda _: 'system')
        self.assertIn('undo_volume', wire[0]['function']['parameters']['properties']['action']['enum'])
        self.assertIn('undo_volume', prompt_catalog.DESCRIPTIONS['system'])
        self.assertIn('undo', prompt_catalog.EXTRA_KEYWORDS['system'])
        env['_tool_allowed'] = lambda name: False
        env['_not_allowed_error'] = lambda name: 'Tool is not allowed'
        refused = env['execute_tool']({'tool': 'system', 'input': {'action': 'undo_volume'}})
        self.assertTrue(refused.startswith('ERROR:'))

    def test_system_action_restores_real_handler_change_without_importing_agent(self):
        import ast
        import re
        from pathlib import Path
        from types import SimpleNamespace
        import volume_undo
        from tool_outcome import ToolOutcome

        tree = ast.parse((Path(__file__).resolve().parents[1] / 'agent.py').read_text(encoding='utf-8'))
        endpoint = Endpoint()
        device = SimpleNamespace(id='speakers-A', EndpointVolume=endpoint)
        namespace = {'AudioUtilities': SimpleNamespace(GetSpeakers=lambda: device),
                     'PYCAW_AVAILABLE': True, 're': re, 'ToolOutcome': ToolOutcome,
                     'VOLUME_UNDO': volume_undo.VolumeUndo()}
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                    and target.id in ('SYSTEM_ACTIONS', 'SYSTEM_ACTION_EFFECTS') for target in node.targets):
                exec(compile(ast.Module(body=[node], type_ignores=[]), '<constants>', 'exec'), namespace)
        self.assertIn('undo_volume', namespace['SYSTEM_ACTIONS'])
        self.assertEqual(namespace['SYSTEM_ACTION_EFFECTS']['undo_volume'], 'system_control')
        for name in ('_get_volume_interface', '_get_volume_device', 'set_volume', 'undo_volume',
                     '_live_tool_func', '_cluster_input_text', 'system_tool'):
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            exec(compile(ast.Module(body=[node], type_ignores=[]), '<handler>', 'exec'), namespace)
        call = namespace['system_tool']
        self.assertEqual(call({'action': 'volume', 'input': '60%'}), 'Volume set to 60%.')
        result = call({'action': 'undo_volume'})
        self.assertEqual(result.state, 'done')
        self.assertEqual((endpoint.level, endpoint.muted), (0.35, 1))
        import verification_adapter as adapter
        engine = adapter.build_engine([('system', {'action': 'undo_volume'}, result)])
        self.assertTrue(adapter.reply_is_supported(engine, 'I restored the volume.'))
        refused = call({'action': 'undo_volume'})
        engine = adapter.build_engine([('system', {'action': 'undo_volume'}, refused)])
        self.assertFalse(adapter.reply_is_supported(engine, 'I restored the volume.'))


if __name__ == '__main__':
    unittest.main()
