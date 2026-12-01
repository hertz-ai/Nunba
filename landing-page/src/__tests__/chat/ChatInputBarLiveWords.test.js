/**
 * The mic's live words are ghost text in the composer, never its value
 * (owner 2026-11-29): rendered, not read from source.  Adopted from
 * rv_onemic's probe (M3).
 */
import ChatInputBar from '../../pages/chat/ChatInputBar';

import {render, screen} from '@testing-library/react';
import React from 'react';

const props = (over = {}) => ({
  messageQueue: [], setMessageQueue: jest.fn(), editingQueueId: null, setEditingQueueId: jest.fn(),
  pdfFile: null, userImage: null, showAgentMentionList: false, setShowAgentMentionList: jest.fn(),
  allAgents: [], mentionFilter: '', setMentionFilter: jest.fn(), inputMessage: '',
  setInputMessage: jest.fn(), isAuthenticated: true, loading: false, ttsEnabled: false,
  setTtsEnabled: jest.fn(), isRecording: true, textareaRef: React.createRef(),
  handleRemovePdf: jest.fn(), handleRemoveImage: jest.fn(), selectMentionedAgent: jest.fn(),
  handleFocus: jest.fn(), handleBlur: jest.fn(), handleKeyPress: jest.fn(), handleSend: jest.fn(),
  handleStart: jest.fn(), handleStop: jest.fn(), handleImageSelect: jest.fn(),
  handlePdfSelect: jest.fn(), setIsModalOpen: jest.fn(), ...over,
});

test('empty box: live words are the placeholder, value stays empty', () => {
  const {container} = render(<ChatInputBar {...props({liveHeard: 'can you hear'})} />);
  const ta = container.querySelector('textarea');
  expect(ta.placeholder).toBe('can you hear');
  expect(ta.value).toBe('');
  expect(screen.queryByTestId('live-heard')).toBeNull();
});

test('typed text: live words drawn above, typed text untouched', () => {
  const {container} = render(<ChatInputBar {...props({liveHeard: 'can you hear', inputMessage: 'typed'})} />);
  const ta = container.querySelector('textarea');
  expect(ta.value).toBe('typed');
  expect(screen.getByTestId('live-heard').textContent).toBe('can you hear');
});

test('nothing heard: the ordinary placeholder', () => {
  const {container} = render(<ChatInputBar {...props({liveHeard: ''})} />);
  expect(container.querySelector('textarea').placeholder).toBe('Message...');
  expect(screen.queryByTestId('live-heard')).toBeNull();
});
