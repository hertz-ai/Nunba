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
(llama_config.initialize_llama_on_first_run) and the real LlamaInstaller
constructor and models-folder rule.  Stood in: the config file
(LlamaConfig), the endpoint scans (network), the GPU probe, and the
installer's llama.cpp download and model download.
"""
import sys

import pytest

import desktop.ai_installer as ai
import llama.llama_config as lc
import llama.llama_installer as li


class _Config:
    """The part of LlamaConfig the first-run setup reads and writes."""

    def __init__(self, selected_index):
        self.config = {'selected_model_index': selected_index}
        self.setup_finished = False

    def is_first_run(self):
        return not self.setup_finished

    def mark_first_run_complete(self):
        self.setup_finished = True

    def _save_config(self):
        pass


@pytest.fixture
def new_box(monkeypatch, tmp_path):
    """A new install on a box with a 24 GB NVIDIA card: no AI running, no
    llama.cpp, no model, and the person's models folder set to its own
    place (NUNBA_MODELS_DIR, which LlamaInstaller.resolve_models_dir reads
    unless a folder is passed to it)."""
    chosen = tmp_path / 'chosen_models'
    monkeypatch.setenv('NUNBA_MODELS_DIR', str(chosen))
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'home'))
    record = {'fetched': [], 'download_ok': True, 'install_error': None}

    class _Installer(li.LlamaInstaller):
        """The real constructor and folder rule; the network is stood in."""

        def find_llama_server(self, *_a, **_k):
            return None

        def install_llama_cpp(self, progress_callback=None):
            if record['install_error'] is not None:
                raise record['install_error']
            if progress_callback:
                progress_callback('llama.cpp installed')
            self.binary_supports_gpu = True
            return True

        def is_model_downloaded(self, preset):
            return False

        def download_model(self, preset, progress_callback=None):
            record['fetched'].append((preset.display_name, self.models_dir))
            return record['download_ok']

    # Both names the code can reach it by: the first-run setup's and the module's.
    monkeypatch.setattr(li, 'LlamaInstaller', _Installer)
    monkeypatch.setattr(lc, 'LlamaInstaller', _Installer)
    config = _Config(selected_index=0)
    monkeypatch.setattr(lc, 'LlamaConfig', lambda *_a, **_k: config)
    monkeypatch.setattr(lc, 'scan_existing_llm_endpoints', lambda *_a, **_k: None)
    monkeypatch.setattr(lc, 'scan_openai_compatible_ports', lambda *_a, **_k: None)
    monkeypatch.setattr(ai, 'detect_gpu', lambda: {
        'available': True, 'type': 'cuda', 'name': 'NVIDIA GeForce RTX 4090',
        'vram_gb': 24.0, 'driver_cuda_ok': True})
    # install_all pre-warms speech-to-text; that download is not under test.
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.whisper_tool', None)
    shown = []
    wizard = ai.AIInstaller(base_dir=str(tmp_path / 'nunba'),
                            progress_callback=lambda message, pct: shown.append(message))
    return wizard, record, config, chosen.resolve(), shown


def _configured(config):
    return li.MODEL_PRESETS[config.config['selected_model_index']]


def test_install_bundled_ai_downloads_the_configured_model_into_the_persons_folder(new_box):
    """The wizard's own call (app.py's install_bundled branch, speech left
    out): the model the app is configured for, in the folder the person
    chose, and nothing else.  ef4d47f0's code fetched the 35B mixture of
    experts into ~/.nunba/models, then the 0.8B."""
    wizard, record, config, chosen, _shown = new_box

    _ok, results = wizard.install_all(skip_tts=True, skip_endpoint_scan=True)

    assert results['components']['llama']['success'] is True, results
    assert record['fetched'] == [(_configured(config).display_name, chosen)], record


def test_a_configured_choice_other_than_the_default_is_what_is_installed(new_box):
    """The setup reads the person's choice; it does not pick by the card or
    hard-code the 4B."""
    wizard, record, config, _chosen, _shown = new_box
    config.config['selected_model_index'] = 1

    ok, message = wizard.install_llama()

    assert ok, message
    assert [name for name, _folder in record['fetched']] == [li.MODEL_PRESETS[1].display_name]


def test_a_failed_model_download_is_a_failed_install(new_box):
    wizard, record, _config, _chosen, _shown = new_box
    record['download_ok'] = False

    ok, message = wizard.install_llama()

    assert ok is False
    assert message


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
