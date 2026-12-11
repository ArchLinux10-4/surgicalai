import assert from 'node:assert/strict'
import test from 'node:test'
import {
  afterWebSpeechError,
  chooseVoicePath,
  classifyRecording,
  MIN_AUDIO_BYTES,
  pickRecorderMime,
} from './voiceMode.ts'

test('chooseVoicePath uses server when packaged', () => {
  assert.equal(
    chooseVoicePath({ packaged: true, hasWebSpeech: true, forceServer: false }),
    'server',
  )
})

test('chooseVoicePath uses server when forceServer', () => {
  assert.equal(
    chooseVoicePath({ packaged: false, hasWebSpeech: true, forceServer: true }),
    'server',
  )
})

test('chooseVoicePath uses server when no Web Speech', () => {
  assert.equal(
    chooseVoicePath({ packaged: false, hasWebSpeech: false, forceServer: false }),
    'server',
  )
})

test('chooseVoicePath uses webspeech otherwise', () => {
  assert.equal(
    chooseVoicePath({ packaged: false, hasWebSpeech: true, forceServer: false }),
    'webspeech',
  )
})

test('afterWebSpeechError network with key', () => {
  assert.equal(afterWebSpeechError('network', true), 'fallback')
})

test('afterWebSpeechError network without key', () => {
  assert.equal(afterWebSpeechError('network', false), 'no-key')
})

test('afterWebSpeechError other errors', () => {
  assert.equal(afterWebSpeechError('not-allowed', true), 'normal')
})

test('pickRecorderMime prefers webm opus', () => {
  const supported = new Set(['audio/webm;codecs=opus', 'audio/mp4'])
  const mime = pickRecorderMime((t) => supported.has(t))
  assert.equal(mime, 'audio/webm;codecs=opus')
})

test('pickRecorderMime empty when none supported', () => {
  assert.equal(pickRecorderMime(() => false), '')
})

test('classifyRecording treats sub-min bytes as empty', () => {
  assert.equal(classifyRecording({ bytes: MIN_AUDIO_BYTES - 1, peak: 1 }), 'empty')
})