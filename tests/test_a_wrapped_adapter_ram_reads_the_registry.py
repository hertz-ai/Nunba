"""A card whose WMI AdapterRAM wrapped reads its real size from the registry (#143).

Owner's report (Downloads/gpu-detection-bug-report.md, 8 Dec 20:46 IST): installed Nunba read the
6 GB RTX 2060 as 4.0 GB ("detect_gpu WMI fallback: NVIDIA GeForce RTX 2060, vram=4.0GB"), so the
chat-model budget was (4.0 - 1.5) GB and picked the 2B instead of the 4B.
Win32_VideoController.AdapterRAM is 32-bit: a card of 4 GB or more reports 4293918720 (or
4294967295) bytes, which rounds to exactly 4.0 GB.  desktop/ai_installer.detect_gpu asks the
64-bit registry qwMemorySize only when that reading is BELOW 4.0, so the cards the correction
exists for never got it.

The WMI read and the registry are stand-ins; detect_gpu is the real one, with nvidia-smi absent
(the backend probe says 'none'), the case the fallback is for.

    python -m pytest tests/test_a_wrapped_adapter_ram_reads_the_registry.py -q
"""
import json
import subprocess
import types

import pytest

ai = pytest.importorskip('desktop.ai_installer')


def _wmi(adapter_ram):
    """The CIM query's JSON: the NVIDIA card with ``adapter_ram`` bytes beside an Intel iGPU."""
    out = json.dumps([{"Name": "NVIDIA GeForce RTX 2060", "AdapterRAM": adapter_ram},
                      {"Name": "Intel(R) UHD Graphics 630", "AdapterRAM": 1073741824}])

    def run(cmd, **kwargs):
        assert cmd[0] == 'powershell', cmd       # the WMI read is the only process started
        return types.SimpleNamespace(returncode=0, stdout=out, stderr='')
    return run


@pytest.fixture
def no_smi(monkeypatch):
    """Windows, nvidia-smi absent: the backend probe answers 'none', so the WMI fallback runs."""
    import llama.llama_installer as li
    monkeypatch.setattr(li.LlamaInstaller, 'detect_backend', staticmethod(lambda: 'none'))
    monkeypatch.setattr(ai, 'IS_WINDOWS', True)
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000, raising=False)
    monkeypatch.setattr(ai, '_nvidia_cuda_readiness', lambda name: (True, '576.52', None))
    return monkeypatch


@pytest.mark.parametrize('adapter_ram', [4293918720, 4294967295],
                         ids=['0xFFF00000', '0xFFFFFFFF'])
def test_a_wrapped_reading_takes_the_registry_size(no_smi, adapter_ram):
    """The owner's card: AdapterRAM wrapped to 4.0 GB, registry 6.0 GB -> 6.0 GB.
    Red today: round(4293918720 / 2**30, 1) == 4.0 is not < 4.0 (ai_installer :290), so the
    registry is never asked and detect_gpu says 4.0."""
    no_smi.setattr(subprocess, 'run', _wmi(adapter_ram))
    no_smi.setattr(ai, '_win_gpu_vram_gb_from_registry', lambda: 6.0)
    gpu = ai.detect_gpu()
    assert gpu['name'] == 'NVIDIA GeForce RTX 2060'
    assert gpu['vram_gb'] == 6.0


def test_a_small_card_keeps_its_own_reading(no_smi):
    """Below the wrap AdapterRAM is right: a 2 GB card stays 2.0 when the registry has nothing."""
    no_smi.setattr(subprocess, 'run', _wmi(2147483648))
    no_smi.setattr(ai, '_win_gpu_vram_gb_from_registry', lambda: 0.0)
    assert ai.detect_gpu()['vram_gb'] == 2.0


def test_an_unreadable_registry_never_shrinks_the_reading(no_smi):
    """The registry is a floor-raiser only: unreadable (0.0), the wrapped 4.0 stays."""
    no_smi.setattr(subprocess, 'run', _wmi(4293918720))
    no_smi.setattr(ai, '_win_gpu_vram_gb_from_registry', lambda: 0.0)
    assert ai.detect_gpu()['vram_gb'] == 4.0
