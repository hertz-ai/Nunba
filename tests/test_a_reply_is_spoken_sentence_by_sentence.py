"""The real SentencePipeline, fed the way HARTOS's TTS _bg path feeds it,
cuts a reply into sentences that keep every part as the whole reply had it
(hevolve-66e6 #121).

HARTOS hart_intelligence_entry._tts_synthesize_and_publish feeds a reply to
tts.tts_engine.SentencePipeline run by run (HARTOS tts_text_normalizer.
speech_runs) and publishes each sentence's clip as it is made.  HARTOS's own
test runs a double of this class; this one runs the real class on the real
runs, and each sentence through the real segmenter, the way
TTSEngine.synthesize reads it.  So:

  - a sung part and a part marked with its language are never cut: each
    sentence's segments, put together, are the whole reply's segments;
  - no word is lost to the pipeline's short-fragment rule ('No', 'OK');
  - an abbreviation does not end a sentence.

Real: SentencePipeline, speech_runs, language_segmenter.segment.
Faked: synth_fn (records the sentence, makes no audio).
"""
import os

from integrations.channels.media.tts_text_normalizer import speech_runs

from tts.language_segmenter import segment
from tts.tts_engine import SentencePipeline


def _sentences(text):
    """The sentences the real pipeline hands its synth_fn, in order."""
    said = []

    def synth(sentence, scratch):
        said.append(sentence)
        try:
            os.unlink(scratch)
        except OSError:
            pass
        return None

    pipe = SentencePipeline(synth)
    try:
        for run in speech_runs(text):
            pipe.feed(run)
        pipe.flush()
        pipe.wait()
    finally:
        pipe.shutdown()
    return said


def _parts(segments):
    """What a reply is made of, for comparing: each sung, played or lyric
    part whole, and the words spoken in each language, in order."""
    other = [(s['type'], s.get('text', '').strip()) for s in segments
             if s.get('type', 'speech') != 'speech']
    words = {}
    for s in segments:
        if s.get('type', 'speech') == 'speech':
            words.setdefault(s.get('lang'), []).extend(s.get('text', '').split())
    return other, words


def test_three_sentences_come_out_in_order():
    assert _sentences('Einstein was born in Ulm. He loved the violin. '
                      'Light bends near the sun.') == [
        'Einstein was born in Ulm.', 'He loved the violin.',
        'Light bends near the sun.']


def test_a_sung_part_and_a_marked_language_keep_their_parts():
    text = ('Listen to this. <sing>Twinkle twinkle. Little star.</sing> '
            'Now in Spanish. <lang es>Hola amigo. ¿Cómo estás?</lang> Good.')
    sentences = _sentences(text)
    assert len(sentences) > 1, sentences
    whole = _parts(segment(text, language='en'))
    by_sentence = _parts([s for one in sentences
                          for s in segment(one, language='en')])
    assert by_sentence == whole, (sentences, by_sentence, whole)
    assert ('sing', 'Twinkle twinkle. Little star.') in whole[0]
    assert whole[1].get('es'), whole


def test_no_word_is_lost_to_the_short_fragment_rule():
    text = 'I agree with you. No'
    assert ' '.join(_sentences(text)).split() == text.split()


def test_a_one_word_reply_is_left_to_the_whole_reply_path():
    # The pipeline drops it; HARTOS then speaks the reply whole, as before.
    assert _sentences('No') == []


def test_an_abbreviation_does_not_end_a_sentence():
    assert _sentences('Dr. Smith is here. He is kind.') == [
        'Dr. Smith is here.', 'He is kind.']
