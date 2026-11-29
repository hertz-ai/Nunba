"""A pip_install_plan entry must verify under the module it actually imports.

install_into_venv pip-installs each entry of a HARTOS pip_install_plan, then
verifies it with ``python -c "import <_canonical_import_name(entry)>"``.
Measured 2026-11-29 in scratch venvs built by the installed app's python-embed:

- ``neutts[all]`` was verified as ``import neutts[all]`` -- a syntax error --
  so a NeuTTS Air install that pip completed could only ever read as failed;
- ``coqui-tts[codec]`` (XTTS-v2 needs torchcodec from PyTorch 2.9 on) became
  ``coqui_tts[codec]``, not ``TTS``;
- a direct-URL entry (``llama-cpp-python @ <wheel> ; <marker>``, the prebuilt
  wheel that spares a C++ build) became ``llama_cpp_python @ https...``, and
  the distribution ``llama-cpp-python`` imports as ``llama_cpp``.

An entry whose environment marker is false here is not installed by pip
("Ignoring ...: markers ... don't match"), so it must not be verified either.
"""
import pytest

from tts.package_installer import (
    _canonical_import_name,
    pip_name_for_import,
    spec_applies_here,
)

WHEEL = ('llama-cpp-python @ https://github.com/abetlen/llama-cpp-python/'
         'releases/download/v0.3.19/llama_cpp_python-0.3.19-cp312-cp312-'
         'win_amd64.whl')


@pytest.mark.parametrize('spec, module', [
    ('neutts[all]', 'neutts'),
    ('coqui-tts[codec]', 'TTS'),
    ('coqui-tts', 'TTS'),
    ('torchao<0.18', 'torchao'),
    ('llama-cpp-python', 'llama_cpp'),
    (WHEEL, 'llama_cpp'),
    (WHEEL + ' ; sys_platform == "win32" and python_version == "3.12"', 'llama_cpp'),
    ('huggingface_hub>=0.27.0,<0.29.0', 'huggingface_hub'),
    ('chatterbox-tts', 'chatterbox'),
    ('resemble-perth', 'perth'),
    ('six', 'six'),
])
def test_entry_verifies_under_its_import_name(spec, module):
    assert _canonical_import_name(spec) == module


def test_the_inverse_heals_llama_cpp_with_its_distribution():
    assert pip_name_for_import('llama_cpp') == 'llama-cpp-python'


def test_an_entry_without_a_marker_applies():
    assert spec_applies_here('neutts[all]') is True
    assert spec_applies_here(WHEEL) is True


def test_a_marker_is_evaluated_for_this_interpreter():
    assert spec_applies_here(WHEEL + ' ; sys_platform == "no-such-os"') is False
    assert spec_applies_here(WHEEL + ' ; python_version >= "3"') is True


def test_an_unparseable_entry_still_applies():
    # Verify, as before, rather than silently skip what pip was asked for.
    assert spec_applies_here('not a [valid spec') is True
