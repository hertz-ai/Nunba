"""#273: a voice whose setup failed here is left off its language's ladder.

Owner report 08 (RTX 2060 box, 4 Dec build): melotts cannot install
(its 0.1.1 sdist always ends in pip's metadata-generation-failed), yet it
stayed first on the es/fr/ja/ko/zh ladders, so every start tried it again.
The catalog already remembers the failure on the voice's row
(mark_setup_failed / setup_failure_current) and HARTOS's select_best skips
such a row; the ladder the desktop speaks with (_get_lang_preference) did
not read it.

The catalog is HARTOS's real ModelCatalog on a temporary file; only the
VRAM trim is stood in for.

    python -m pytest tests/test_a_voice_that_cannot_install_is_left_off_the_ladder.py -q
"""
import pytest

from tts import tts_engine as te

CANNOT_BUILD = ("venv install failed: pip install 'melotts' failed after 1 attempt "
                "(metadata-generation-failed: fails the same way on every try)")


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    from integrations.service_tools import model_catalog as mc

    import models.catalog as catalog_module

    monkeypatch.setattr(mc, '_BUILD', ['build-A'])
    cat = mc.ModelCatalog(catalog_path=str(tmp_path / 'catalog.json'))

    def voice(mid, rank):
        return mc.ModelEntry(id=mid, name=mid, model_type='tts', backend='torch',
                             supports_gpu=False, supports_cpu=True, vram_gb=0.0,
                             ram_gb=1.0, quality_score=0.8, priority=50,
                             languages=['es'], language_priority={'es': rank})

    cat.register(voice('tts-melotts', 1))
    cat.register(voice('tts-chatterbox-multilingual', 2))
    monkeypatch.setattr(catalog_module, 'get_catalog', lambda: cat)
    monkeypatch.setattr(te, '_filter_ladder_by_vram_budget', lambda ladder: ladder)
    return cat


def test_the_first_voice_leads_while_nothing_failed(catalog):
    assert te._get_lang_preference('es')[:2] == ['melotts', 'chatterbox_multilingual']


def test_a_voice_that_cannot_install_here_is_left_off(catalog):
    catalog.mark_setup_failed('tts-melotts', CANNOT_BUILD)
    ladder = te._get_lang_preference('es')
    assert 'melotts' not in ladder, ladder
    assert ladder[0] == 'chatterbox_multilingual', ladder


def test_a_newer_build_offers_it_again(catalog, monkeypatch):
    from integrations.service_tools import model_catalog as mc
    catalog.mark_setup_failed('tts-melotts', CANNOT_BUILD)
    monkeypatch.setattr(mc, '_BUILD', ['build-B'])
    assert te._get_lang_preference('es')[0] == 'melotts'
