/**
 * A microphone for specs that must not touch a real one.
 *
 * The app asks for the microphone only through
 * navigator.mediaDevices.getUserMedia.  Chrome's navigator.mediaDevices is a
 * getter with no setter, so assigning it throws "Cannot set property
 * mediaDevices of [object Navigator] which has only a getter" before the page
 * loads (nunba-chat-mic, CI shard 3); fakeMic defines it on the window's
 * navigator instead.  Call it from cy.visit's onBeforeLoad.  A spec that needs
 * to assert on the request, or refuse it, cy.stub's the returned object's
 * getUserMedia.
 */

/** A MediaStream stand-in: one live audio track that emits nothing. */
export function fakeMicStream() {
  const track = {kind: 'audio', enabled: true, stop: () => {}};
  return {
    getTracks: () => [track],
    getAudioTracks: () => [track],
    active: true,
  };
}

/** Give ``win`` a getUserMedia that grants ``stream``; returns mediaDevices. */
export function fakeMic(win, stream = fakeMicStream()) {
  Object.defineProperty(win.navigator, 'mediaDevices', {
    configurable: true,
    value: {getUserMedia: () => Promise.resolve(stream)},
  });
  return win.navigator.mediaDevices;
}
