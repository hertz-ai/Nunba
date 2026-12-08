/**
 * Animation React Hooks for Nunba
 *
 * Provides hooks for IntersectionObserver-based reveal animations,
 * staggered list animations, reduced motion detection, and value-change pulses.
 *
 * Usage:
 *   import { useInView, useStaggeredList, useReducedMotion, usePulse } from '../hooks/useAnimations';
 */

import {useState, useEffect, useRef, useMemo, useCallback} from 'react';

// ─── useReducedMotion ────────────────────────────────────────────────────────

export function useReducedMotion() {
  const [reduced, setReduced] = useState(() => {
    if (typeof window === 'undefined') return false;
    return (
      window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ?? false
    );
  });

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const handler = (e) => setReduced(e.matches);
    mq.addEventListener('change', handler);
    return () => mq.removeEventListener('change', handler);
  }, []);

  return reduced;
}

// ─── useInView ───────────────────────────────────────────────────────────────

export function useInView(options = {}) {
  const {threshold = 0.1, rootMargin = '0px', triggerOnce = true} = options;
  const ref = useRef(null);
  const [inView, setInView] = useState(false);
  const [hasAnimated, setHasAnimated] = useState(false);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    // Fallback: if IntersectionObserver never fires (e.g. pywebview with
    // overflow constraints), force visibility after 400ms so cards are never
    // permanently invisible.
    const fallback = setTimeout(() => {
      setInView(true);
      setHasAnimated(true);
    }, 400);

    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          clearTimeout(fallback);
          setInView(true);
          setHasAnimated(true);
          if (triggerOnce) observer.unobserve(el);
        } else if (!triggerOnce) {
          setInView(false);
        }
      },
      {threshold, rootMargin}
    );

    observer.observe(el);
    return () => {
      observer.disconnect();
      clearTimeout(fallback);
    };
  }, [threshold, rootMargin, triggerOnce]);

  return {ref, inView, hasAnimated};
}

// ─── useStaggeredList ────────────────────────────────────────────────────────

export function useStaggeredList(items, delayMs = 50) {
  const reduced = useReducedMotion();

  return useMemo(() => {
    if (reduced || !items) return [];
    return items.map((_, i) => ({
      animationDelay: `${i * delayMs}ms`,
      animationFillMode: 'both',
    }));
  }, [items, delayMs, reduced]);
}

// ─── usePulse ────────────────────────────────────────────────────────────────

export function usePulse(triggerValue) {
  const [pulsing, setPulsing] = useState(false);
  const prevValue = useRef(triggerValue);
  const reduced = useReducedMotion();

  useEffect(() => {
    if (reduced) return;
    if (prevValue.current !== triggerValue) {
      setPulsing(true);
      const timer = setTimeout(() => setPulsing(false), 300);
      prevValue.current = triggerValue;
      return () => clearTimeout(timer);
    }
  }, [triggerValue, reduced]);

  const pulseSx = useMemo(() => {
    if (!pulsing) return {};
    return {
      '@keyframes valuePulse': {
        '0%': {transform: 'scale(1)'},
        '50%': {transform: 'scale(1.2)'},
        '100%': {transform: 'scale(1)'},
      },
      animation: 'valuePulse 300ms ease-out',
    };
  }, [pulsing]);

  return pulseSx;
}

// ─── useAnimatedMount ────────────────────────────────────────────────────────

export function useAnimatedMount() {
  const [mounted, setMounted] = useState(false);
  const reduced = useReducedMotion();

  useEffect(() => {
    const frame = requestAnimationFrame(() => setMounted(true));
    return () => cancelAnimationFrame(frame);
  }, []);

  return reduced ? true : mounted;
}

// ─── useScrollDirection ──────────────────────────────────────────────────────

/**
 * Which way the person is scrolling: 'up' or 'down'.
 *
 * With no arguments it watches the window and returns the direction as state,
 * as it always has.  With `{target, onFlip, threshold}` it watches the element
 * in `target.current` (a ref, so an element mounted later is picked up) and
 * calls `onFlip(direction)` only when the direction changes, never setting
 * state: scrolling re-renders nothing (#385, the chat's header row).
 *
 * The direction flips once the person has moved `threshold` pixels from the
 * turning point (the furthest point reached in the current direction), so a
 * slow drag still flips and momentum wobble does not.  `threshold` may be a
 * number or a getter, read only when a flip is being weighed.
 *
 * The listener is attached on every render and removed by that render's own
 * cleanup, as Demopage's chat listener is (rv_onemic M1): a target that
 * mounts after the first render is still watched.  Position, turning point
 * and direction live in refs, so re-attaching loses nothing.
 */
export function useScrollDirection({target, onFlip, threshold = 0} = {}) {
  const [direction, setDirection] = useState('up');
  const state = useRef({el: null, lastY: 0, turn: 0, dir: 'up'});
  const onFlipRef = useRef(onFlip);
  onFlipRef.current = onFlip;
  const thresholdRef = useRef(threshold);
  thresholdRef.current = threshold;

  // The one sink for a direction change: the caller's onFlip, or state.
  const emit = useCallback((dir) => {
    if (onFlipRef.current) onFlipRef.current(dir);
    else setDirection(dir);
  }, []);

  const handleScroll = useCallback((event) => {
    const s = state.current;
    const el = event.currentTarget;
    const y = el === window ? window.scrollY : el.scrollTop;
    const step = y - s.lastY;
    s.lastY = y;
    if (step === 0) return;
    // The turning point follows the person while they keep going one way.
    s.turn = s.dir === 'down' ? Math.max(s.turn, y) : Math.min(s.turn, y);
    const moving = step > 0 ? 'down' : 'up';
    if (moving === s.dir) return;
    const t = thresholdRef.current;
    if (Math.abs(y - s.turn) < (typeof t === 'function' ? t() : t)) return;
    s.dir = moving;
    s.turn = y;
    emit(moving);
  }, [emit]);

  useEffect(() => {
    const el = target ? target.current : window;
    if (!el) return undefined;
    const s = state.current;
    if (s.el !== el) {
      // A new element starts at 'up'; if the old one had flipped down, say
      // so, so nothing stays hidden for a scroll that no longer exists.
      const y = el === window ? window.scrollY : el.scrollTop;
      const wasDown = s.el !== null && s.dir === 'down';
      state.current = {el, lastY: y, turn: y, dir: 'up'};
      if (wasDown) emit('up');
    }
    el.addEventListener('scroll', handleScroll, {passive: true});
    return () => el.removeEventListener('scroll', handleScroll);
  });

  return onFlip ? undefined : direction;
}
