/**
 * The speaker starts ON, and only the person's own "off" switches it off.
 *
 * Owner, 15 Dec 2026: "default is speaker on and not off".
 *
 * Measured 2026-10-21: the toggle wrote localStorage.tts_enabled=false, but
 * Demopage seeded ttsEnabled from nunba_speech_consent alone, so a reload
 * with consent 'granted' turned the speaker back ON and the user's choice was
 * lost.  That part stands: an "off" survives a reload.
 *
 * Measured 2026-12-15 (installed build #52): the speaker started OFF at every
 * launch.  Nunba 79936636 (21 Sep) had made the start state "on only when
 * nunba_speech_consent is stored as 'granted'".  The page's stored settings
 * were lost on 12 Dec (C: at 0 bytes), so nothing was stored, the page
 * started muted, the mount wrote tts_enabled=false, and the next start read
 * that as the person's quiet mode.  Switching the speaker icon on wrote
 * tts_enabled=true only, which the consent check ignored, so it did not
 * survive a restart either.  A lost record now reads as ON.
 */
const {initialTtsEnabled} = require('../../utils/ttsGuards');

const fs = require('fs');
const path = require('path');

const store = (values) => (key) => (key in values ? values[key] : null);

describe('initialTtsEnabled', () => {
  test('nothing stored (first run, or the stored settings were lost): on', () => {
    expect(initialTtsEnabled(store({}))).toBe(true);
  });

  test('consent granted and the speaker never toggled: on', () => {
    expect(initialTtsEnabled(store({nunba_speech_consent: 'granted'}))).toBe(true);
  });

  test('consent granted, speaker toggled off: stays off after reload', () => {
    expect(initialTtsEnabled(store({
      nunba_speech_consent: 'granted', tts_enabled: 'false'}))).toBe(false);
  });

  test('consent granted, speaker on: on', () => {
    expect(initialTtsEnabled(store({
      nunba_speech_consent: 'granted', tts_enabled: 'true'}))).toBe(true);
  });

  test('the speaker icon switched on with no consent stored: on after a restart', () => {
    expect(initialTtsEnabled(store({tts_enabled: 'true'}))).toBe(true);
  });

  test('the speaker icon switched off with no consent stored: off after a restart', () => {
    expect(initialTtsEnabled(store({tts_enabled: 'false'}))).toBe(false);
  });

  test('quiet mode chosen: off, whatever the toggle says', () => {
    expect(initialTtsEnabled(store({
      nunba_speech_consent: 'text_only', tts_enabled: 'true'}))).toBe(false);
  });

  test('storage that throws is not a person saying off: on', () => {
    expect(initialTtsEnabled(() => { throw new Error('denied'); })).toBe(true);
  });
});

describe('Demopage seeds the speaker state from the one helper', () => {
  const src = fs.readFileSync(
    path.resolve(__dirname, '../../pages/Demopage.js'), 'utf8');

  test('useState initialiser calls initialTtsEnabled', () => {
    expect(src).toMatch(
      /const \[ttsEnabled, setTtsEnabled\] = useState\(\(\) =>\s*initialTtsEnabled\(/);
  });

  // The chip (Voice Active / Quiet Mode) reads speechConsent.  With nothing
  // stored it must agree with the speaker, which is on: read from the page's
  // own initialiser, run against a store.
  const consentInit = () => {
    const m = src.match(
      /const \[speechConsent, setSpeechConsent\] = useState\(\(\) => \{([\s\S]*?)\n {2}\}\);/);
    expect(m).not.toBeNull();
    // eslint-disable-next-line no-new-func
    return (values, throws = false) => new Function('localStorage', m[1])({
      getItem: (k) => {
        if (throws) throw new Error('denied');
        return k in values ? values[k] : null;
      },
    });
  };

  test('nothing stored: the chip starts as voice on', () => {
    expect(consentInit()({})).toBe('granted');
  });

  test('a stored quiet mode is kept', () => {
    expect(consentInit()({nunba_speech_consent: 'text_only'})).toBe('text_only');
  });

  test('the speaker icon left off, no consent stored: quiet', () => {
    expect(consentInit()({tts_enabled: 'false'})).toBe('text_only');
  });

  test('storage that throws: voice on, as the speaker is', () => {
    expect(consentInit()({}, true)).toBe('granted');
  });
});
