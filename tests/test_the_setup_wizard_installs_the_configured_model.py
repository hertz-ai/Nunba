"""The setup wizard installs local AI the way the app does on its first run.

"Install bundled AI" in the setup wizard and ``--install-ai`` reach
desktop/ai_installer.AIInstaller.install_all -> install_llama.  That code
could not import llama_installer until ef4d47f0 and so never ran; once it
could, rv_345 (2026-12-07) found it picked a model of its own (the largest
preset under the card's memory less 1.5 GB: the 9B on an 8 or 12 GB card,
the 35B mixture of experts on a 24 GB one, where the app's choice on a new
install is the configured 4B), stored it in ~/.nunba/models over the
person's saved or environment models folder, and fetched the 0.8B itself.

These run the real install_all and install_llama, the real first-run setup
(llama_config.initialize_llama_on_first_run), the real LlamaConfig on a
scratch folder, and the real LlamaInstaller constructor and models-folder
rule.  Stood in: the endpoint scans (network), the GPU probe, the lookup
for a llama-server binary, and the installer's llama.cpp download and model
download.

rv_3053 (2026-12-09) found the first fold reported "Local AI is available"
with no model fetched whenever the setup's runtime checks answered first:
setup already marked finished (app.py marks it after any wizard install,
even a failed one), any llama-server binary on the box (another product's
included), or an AI server already running (Ollama, which the person had
just passed over for the bundled install).
"""
import ast
import json
import logging
import sys
from pathlib import Path

import pytest

import desktop.ai_installer as ai
import llama.llama_config as lc
import llama.llama_installer as li


@pytest.fixture
def new_box(monkeypatch, tmp_path, tmp_config_dir):
    """A new install on a box with a 24 GB NVIDIA card: no AI running, no
    llama.cpp, no model, and the person's models folder set to its own
    place (NUNBA_MODELS_DIR, which LlamaInstaller.resolve_models_dir reads
    unless a folder is passed to it)."""
    chosen = tmp_path / 'chosen_models'
    monkeypatch.setenv('NUNBA_MODELS_DIR', str(chosen))
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'home'))
    record = {'fetched': [], 'download_ok': True, 'install_error': None,
              'binary': None, 'running': None, 'scans': 0, 'on_disk': False}

    class _Installer(li.LlamaInstaller):
        """The real constructor and folder rule; the network is stood in."""

        def find_llama_server(self, *_a, **_k):
            return record['binary']

        def install_llama_cpp(self, progress_callback=None):
            if record['install_error'] is not None:
                raise record['install_error']
            if progress_callback:
                progress_callback('llama.cpp installed')
            self.binary_supports_gpu = True
            return True

        def is_model_downloaded(self, preset):
            return record['on_disk']

        def download_model(self, preset, progress_callback=None):
            record['fetched'].append((preset.display_name, self.models_dir))
            return record['download_ok']

    def _scan(*_a, **_k):
        record['scans'] += 1
        return record['running']

    # Both names the code can reach it by: the first-run setup's and the module's.
    monkeypatch.setattr(li, 'LlamaInstaller', _Installer)
    monkeypatch.setattr(lc, 'LlamaInstaller', _Installer)
    config = lc.LlamaConfig(config_dir=tmp_config_dir)
    monkeypatch.setattr(lc, 'LlamaConfig', lambda *_a, **_k: config)
    monkeypatch.setattr(lc, 'scan_existing_llm_endpoints', _scan)
    monkeypatch.setattr(lc, 'scan_openai_compatible_ports', _scan)
    monkeypatch.setattr(ai, 'detect_gpu', lambda: {
        'available': True, 'type': 'cuda', 'name': 'NVIDIA GeForce RTX 4090',
        'vram_gb': 24.0, 'driver_cuda_ok': True})
    # install_all pre-warms speech-to-text; that download is not under test.
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.whisper_tool', None)
    shown = []
    wizard = ai.AIInstaller(base_dir=str(tmp_path / 'nunba'),
                            progress_callback=lambda message, pct: shown.append(message))
    return wizard, record, config, chosen.resolve(), shown


def test_install_bundled_ai_downloads_the_configured_model_into_the_persons_folder(new_box):
    """The wizard's own call (app.py's install_bundled branch, speech left
    out): the model the app is configured for, in the folder the person
    chose, and nothing else.  ef4d47f0's code fetched the 35B mixture of
    experts into ~/.nunba/models, then the 0.8B."""
    wizard, record, config, chosen, _shown = new_box

    _ok, results = wizard.install_all(skip_tts=True, skip_endpoint_scan=True)

    assert results['components']['llama']['success'] is True, results
    assert record['fetched'] == [
        (config.get_selected_model_preset().display_name, chosen)], record


def test_setup_marked_finished_with_no_model_still_installs_the_model(new_box):
    """app.py marks setup finished after any "Install bundled AI", a failed
    one too, so the next wizard run starts with first_run false and nothing
    on disk.  The install it asks for must still fetch the model."""
    wizard, record, config, _chosen, _shown = new_box
    config.mark_first_run_complete()

    ok, message = wizard.install_llama()

    assert ok, message
    assert [name for name, _folder in record['fetched']] == [
        config.get_selected_model_preset().display_name], record


def test_a_llama_server_already_on_the_box_still_gets_the_model(new_box):
    """A binary found on the box (here another product's build, which the
    lookup also returns) says nothing about a model; the install fetches it."""
    wizard, record, config, _chosen, _shown = new_box
    record['binary'] = str(_chosen.parent / '.trueflow' / 'llama.cpp' / 'llama-server')

    ok, message = wizard.install_llama()

    assert ok, message
    assert [name for name, _folder in record['fetched']] == [
        config.get_selected_model_preset().display_name], record


def test_choosing_bundled_ai_over_a_running_server_installs_the_bundled_one(new_box):
    """The person chose "Install bundled AI" over Ollama running here; the
    wizard passes skip_endpoint_scan for that.  The install neither scans
    for nor adopts the running server: it fetches the model and leaves the
    config on local AI."""
    wizard, record, config, _chosen, _shown = new_box
    record['running'] = {'name': 'Ollama', 'base_url': 'http://127.0.0.1:11434/v1',
                         'type': 'ollama'}

    _ok, results = wizard.install_all(skip_tts=True, skip_endpoint_scan=True)

    assert results['components']['llama']['success'] is True, results
    assert [name for name, _folder in record['fetched']] == [
        config.get_selected_model_preset().display_name], record
    assert record['scans'] == 0, record
    assert config.config.get('use_external_llm') is False, config.config


def test_an_ai_server_chosen_in_an_earlier_setup_still_gets_the_bundled_model(new_box):
    """An earlier --setup-ai run saved Ollama as the AI to use (app.py's
    use_existing branch writes these two keys and marks setup finished).
    Now the person picks "Install bundled AI": the saved choice does not
    answer for it.  The model is fetched and the config moves to local AI.
    force_install skips the finished-setup check, so the saved server is
    the next check that could answer; this pins its guard (rv_9dfb N2)."""
    wizard, record, config, _chosen, _shown = new_box
    config.config['external_llm_endpoint'] = {
        'name': 'Ollama', 'base_url': 'http://127.0.0.1:11434',
        'completions': 'http://127.0.0.1:11434/api/generate', 'type': 'ollama'}
    config.config['use_external_llm'] = True
    config.mark_first_run_complete()

    ok, message = wizard.install_llama()

    assert ok, message
    assert [name for name, _folder in record['fetched']] == [
        config.get_selected_model_preset().display_name], record
    assert config.config.get('use_external_llm') is False, config.config
    assert 'external_llm_endpoint' not in config.config, config.config


def test_a_configured_choice_other_than_the_default_is_what_is_installed(new_box):
    """The setup reads the person's choice; it does not pick by the card or
    hard-code the 4B."""
    wizard, record, config, _chosen, _shown = new_box
    config.config['selected_model_index'] = 1

    ok, message = wizard.install_llama()

    assert ok, message
    assert [name for name, _folder in record['fetched']] == [li.MODEL_PRESETS[1].display_name]


def test_bundled_ai_installed_last_time_fetches_nothing_again(new_box):
    """Owner, 12 Dec: "if bundled ai was already installed in last
    installation what will happen?"  The last install left llama.cpp and the
    configured model on the box and marked setup finished; a second "Install
    bundled AI" finds both, fetches nothing, and says the AI is available."""
    wizard, record, config, chosen, _shown = new_box
    config.mark_first_run_complete()
    record['binary'] = str(chosen.parent / 'nunba' / 'llama.cpp' / 'llama-server')
    record['on_disk'] = True

    ok, message = wizard.install_llama()

    assert ok, message
    assert record['fetched'] == [], record
    assert config.is_first_run() is False


def test_a_failed_model_download_is_a_failed_install(new_box):
    wizard, record, _config, _chosen, _shown = new_box
    record['download_ok'] = False

    ok, message = wizard.install_llama()

    assert ok is False
    assert message


def test_a_failed_download_keeps_the_ai_server_the_person_had_saved(new_box):
    """Audit F4 of 9dfb52a2 (avatar-lowvram, 16 Dec): the install cleared the
    saved Ollama before the model download, so a failed download left the
    person with neither their own server nor the bundled model.  The saved
    server is replaced only once the bundled model is on disk, in memory and
    in the saved file."""
    wizard, record, config, _chosen, _shown = new_box
    saved = {'name': 'Ollama', 'base_url': 'http://127.0.0.1:11434',
             'completions': 'http://127.0.0.1:11434/api/generate', 'type': 'ollama'}
    config.config['external_llm_endpoint'] = dict(saved)
    config.config['use_external_llm'] = True
    config.mark_first_run_complete()
    record['download_ok'] = False

    ok, _message = wizard.install_llama()

    assert ok is False
    on_disk = json.loads(config.config_file.read_text(encoding='utf-8'))
    for kept in (config.config, on_disk):
        assert kept.get('use_external_llm') is True, kept
        assert kept.get('external_llm_endpoint') == saved, kept


def test_the_setup_progress_reaches_the_wizard(new_box):
    wizard, _record, _config, _chosen, shown = new_box

    wizard.install_llama()

    assert 'llama.cpp installed' in shown, shown


def test_an_error_inside_the_setup_is_a_failed_install_not_a_crash(new_box):
    wizard, record, _config, _chosen, _shown = new_box
    record['install_error'] = OSError('disk full')

    ok, message = wizard.install_llama()

    assert ok is False
    assert 'disk full' in message, message


APP = Path(__file__).resolve().parent.parent / 'app.py'
OLLAMA = {'name': 'Ollama', 'base_url': 'http://127.0.0.1:11434',
          'completions': 'http://127.0.0.1:11434/api/generate', 'type': 'ollama'}


def _wizard_install_bundled_branch():
    """The body of app.py's --setup-ai ``install_bundled`` branch: what runs
    after the person picks "Install bundled AI" in the wizard.  It is
    module-level code inside the wizard's window block, so it is lifted out
    with ast and run, as test_caption_boot_after_main.py runs main.py's boot
    block."""
    tree = ast.parse(APP.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and [getattr(c, 'value', None) for c in node.test.comparators]
                == ['install_bundled']):
            return ast.Module(body=node.body, type_ignores=[])
    raise AssertionError('app.py has no install_bundled branch')


def _the_wizards_install(new_box, tmp_config_dir, monkeypatch, *, speech_ok=True):
    """Run that branch the way the wizard does: nothing installed in the
    overlay, so it runs install_all itself, and its LlamaConfig() reads the
    saved file afresh.  The person saved Ollama in an earlier setup.  Stood in
    beyond new_box: the speech install (pip and downloads, not under test)."""
    _wizard, record, config, _chosen, _shown = new_box
    config.config['external_llm_endpoint'] = dict(OLLAMA)
    config.config['use_external_llm'] = True
    config.mark_first_run_complete()
    monkeypatch.setattr(ai.AIInstaller, 'install_tts',
                        lambda self, *_a, **_k: (speech_ok, 'speech stood in'))
    saved_config = type(config)
    namespace = {'user_choice': {'action': 'install_bundled'},
                 '_setup_logger': logging.getLogger('test.setup_ai'),
                 'LlamaConfig': lambda: saved_config(config_dir=tmp_config_dir)}
    exec(compile(_wizard_install_bundled_branch(), str(APP), 'exec'), namespace)
    return record, json.loads(config.config_file.read_text(encoding='utf-8'))


def test_the_wizards_install_keeps_the_saved_ai_server_when_the_download_fails(
        new_box, tmp_config_dir, monkeypatch):
    """rv_e0d8 F1 of e0d8737a: the setup now keeps the saved server when the
    model download fails, but app.py's install_bundled branch cleared it again
    after install_all, whatever install_all returned.  So the wizard's own
    "Install bundled AI" still left the person with neither their Ollama nor
    the bundled model."""
    new_box[1]['download_ok'] = False

    record, on_disk = _the_wizards_install(new_box, tmp_config_dir, monkeypatch)

    assert len(record['fetched']) == 1, record
    assert on_disk.get('use_external_llm') is True, on_disk
    assert on_disk.get('external_llm_endpoint') == OLLAMA, on_disk


@pytest.mark.parametrize('speech_ok', [True, False])
def test_the_wizards_install_moves_to_the_bundled_model_once_it_is_on_disk(
        new_box, tmp_config_dir, monkeypatch, speech_ok):
    """The model downloaded: the saved server goes and setup is finished,
    whether or not the speech install also worked.  The AI server choice
    follows the model, not install_all's overall answer."""
    record, on_disk = _the_wizards_install(
        new_box, tmp_config_dir, monkeypatch, speech_ok=speech_ok)

    assert len(record['fetched']) == 1, record
    assert on_disk.get('use_external_llm') is False, on_disk
    assert 'external_llm_endpoint' not in on_disk, on_disk
    assert on_disk.get('first_run') is False, on_disk
