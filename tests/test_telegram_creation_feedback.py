
import core.telegram.handlers as _owner_core_telegram_handlers
import importlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from tests.telegram_patching import patch_telegram


def test_creation_failure_error_is_sanitized_and_keeps_retry(monkeypatch):
    """i.0.0.1.57: negative case returns a sanitized error without internal
    paths or secrets, and preserves the pending selection for retry."""
    module = importlib.import_module('core.app')
    adapter = Mock()
    patch_telegram(monkeypatch, 'TelegramAdapter', lambda: adapter)
    pending = {'audit-chat': {'pending': {}, 'brand_id': 'brand01', 'character': 'did_samogon'}}
    patch_telegram(monkeypatch, '_telegram_pending_character', pending)
    monkeypatch.setattr('core.api.jobs._check_character_module', Mock(return_value=None))
    leaky = OSError(2, "No such file or directory: "
                    "/data/storage/jobs/2024-000001/job.json api_key=sk-LEAKEDSECRET")
    patch_telegram(monkeypatch, '_create_job_from_telegram', Mock(side_effect=leaky))
    patch_telegram(monkeypatch, '_start_job', Mock())
    result = _owner_core_telegram_handlers._handle_duration_selection({'id': 'callback'}, 'audit-chat', '60')
    assert result['status'] == 'creation_failed'
    assert '/data/storage' not in result['error']
    assert '2024-000001' not in result['error']
    assert 'sk-LEAKEDSECRET' not in result['error']
    assert 'audit-chat' in pending
    messages = [call.args[1] for call in adapter.send_message.call_args_list]
    assert any('Не вдалося завершити створення завдання:' in message for message in messages)
    assert all('/data/storage' not in message and 'sk-LEAKEDSECRET' not in message
               for message in messages)


@pytest.mark.parametrize('failure', ['character', 'storage', None])
def test_character_selection_reports_saved_job_or_keeps_retry(monkeypatch, failure):
    module = importlib.import_module('core.app')
    adapter = Mock()
    patch_telegram(monkeypatch, 'TelegramAdapter', lambda: adapter)
    pending = {'audit-chat': {'pending': {}, 'brand_id': 'brand01', 'character': 'did_samogon'}}
    patch_telegram(monkeypatch, '_telegram_pending_character', pending)
    load = Mock(side_effect=ValueError('invalid') if failure == 'character' else None)
    monkeypatch.setattr('core.api.jobs._check_character_module', load)
    job = SimpleNamespace(job_id='job-audit', model_dump=lambda **kw: {'job_id': 'job-audit'})
    create = Mock(side_effect=OSError('storage unavailable') if failure == 'storage' else None, return_value=job)
    patch_telegram(monkeypatch, '_create_job_from_telegram', create)
    queue = Mock()
    patch_telegram(monkeypatch, '_start_job', queue)
    result = _owner_core_telegram_handlers._handle_duration_selection({'id': 'callback'}, 'audit-chat', '60')
    messages = [call.args[1] for call in adapter.send_message.call_args_list]
    assert adapter.answer_callback.call_count == 1
    if failure:
        assert result['status'] == 'creation_failed'
        assert 'error' in result
        assert 'audit-chat' in pending
        assert any('Не вдалося завершити створення завдання:' in message for message in messages)
        queue.assert_not_called()
    else:
        assert result['job_id'] == 'job-audit'
        assert 'audit-chat' not in pending
        assert any('job-audit' in message and 'збережено' in message for message in messages)
        queue.assert_called_once_with(job)


def test_telegram_job_starts_from_the_script_stage(monkeypatch):
    """A Telegram job must not skip the script: it is created NEW and dispatched like a Web UI job."""
    import core.telegram.job_callbacks as callbacks
    from core import system_state
    from core.models import JobStatus
    import core.module.navigation as navigation
    monkeypatch.setattr(navigation, 'inactive_job_modules', lambda: [])
    monkeypatch.setattr(system_state, 'jobs_may_be_created', lambda: True)
    monkeypatch.setattr(system_state, 'dispatch_allowed', lambda: True)
    monkeypatch.setattr(callbacks.store, 'jobs', {})
    monkeypatch.setattr(callbacks.store.repository, 'has_telegram_update', lambda *a: False)
    monkeypatch.setattr(callbacks.store.repository, 'record_telegram_update', lambda *a: None)
    submitted = []
    monkeypatch.setattr(callbacks, 'executor', SimpleNamespace(submit=lambda fn, *args: submitted.append((fn, args))))
    pending = {'text': 'Горілка з петрушки', 'source_id': '9', 'message': {'chat': {'id': 5}}}
    job = callbacks._create_job_from_telegram(pending, 'brand01', 'did_samogon')
    assert job.status == JobStatus.NEW
    assert job.storyboard_task_id is None
    callbacks._start_job(job)
    assert submitted == [(callbacks._prepare_and_dispatch, (job,))]


def test_the_chosen_length_reaches_the_script_and_storyboard(monkeypatch):
    monkeypatch.setenv('DEMO_MODE', 'false')
    from core.script_agent import ScriptAgent
    from core.storyboard_prompt import build_storyboard_prompt
    prompts = []

    def complete(prompt):
        prompts.append(prompt)
        return ('{"title": "T", "scenes_plan": [{"summary": "s", "estimated_duration": 30}]}' if len(prompts) == 1
                else '{"prompt": "p", "video_prompt": "v", "voiceover": "", "duration": 30}')
    ScriptAgent(complete=complete).generate_script('тема', target_duration=30, character={'name': 'Отець Панасій'})
    assert 'близькою до 30 секунд' in prompts[0]
    assert 'Отець Панасій' in prompts[1]
    job = SimpleNamespace(topic='тема', brand_id='b', aspect_ratio='9:16', output_preset='p',
                          knowledge_snapshot=None, script=None, target_duration=90)
    assert '"target_duration_seconds": 90' in build_storyboard_prompt(job, {})


def test_storyboard_prompt_is_built_from_the_approved_script():
    from core.storyboard_prompt import build_storyboard_prompt
    script = {'title': 'T', 'scenes': [{'prompt': 'хата', 'voiceover': 'Добрий вечір, панове'}]}
    job = SimpleNamespace(topic='тема', brand_id='b', aspect_ratio='9:16', output_preset='p',
                          knowledge_snapshot=None, script=script)
    prompt = build_storyboard_prompt(job, {})
    assert 'approved_script' in prompt and 'Добрий вечір, панове' in prompt
    job.script = None
    assert 'approved_script' not in build_storyboard_prompt(job, {})
