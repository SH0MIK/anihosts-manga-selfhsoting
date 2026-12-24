import { test } from 'node:test';
import assert from 'node:assert/strict';
import { aiProvider, buildMessages, parseOpenAIResponse, aiModel } from '../src/ai.ts';
import { handleAiChat, clearChatHistory } from '../src/jobs/aiChat.ts';

// In-memory fake Db: chat-history TABLE is missing (select/insert throw),
// so the bot_state fallback path is exercised — same as a pre-sql/003 DB.
function fakeDb() {
  const state = new Map();
  const calls = [];
  return {
    state, calls,
    async select() { throw new Error('table bot_chat_history missing'); },
    async insert() { throw new Error('table bot_chat_history missing'); },
    async remove(table, query) { calls.push(['remove', table, query]); return []; },
    async getState(key) { return state.get(key) ?? null; },
    async setState(key, value) { state.set(key, value); },
    async audit() {},
  };
}

const workersEnv = (extra = {}, onRun) => ({
  SITE_URL: 'https://cineverse.hiotaku.in',
  AI: {
    run: async (model, inputs) => {
      onRun?.(model, inputs);
      return { response: 'Hello <b>friend</b>, nice to chat!' };
    },
  },
  ...extra,
});

test('aiProvider selection: explicit wins, then API key, then Workers AI binding', () => {
  assert.equal(aiProvider({}), 'off');
  assert.equal(aiProvider({ AI: { run: async () => {} } }), 'workers');
  assert.equal(aiProvider({ AI_API_KEY: 'k' }), 'openai');
  assert.equal(aiProvider({ AI_API_KEY: 'k', AI_PROVIDER: 'workers', AI: { run: async () => {} } }), 'workers');
  assert.equal(aiProvider({ AI_API_KEY: 'k', AI_PROVIDER: 'off' }), 'off');
  assert.equal(aiProvider({ AI_PROVIDER: 'workers' }), 'off'); // no binding present
  assert.equal(aiProvider({ AI_PROVIDER: 'openai' }), 'off');  // no key present
});

test('aiModel defaults per provider, override wins', () => {
  assert.match(aiModel({ AI_PROVIDER: 'workers' }, 'workers'), /llama/);
  assert.equal(aiModel({}, 'openai'), 'gpt-4o-mini');
  assert.equal(aiModel({ AI_MODEL: 'custom/model' }, 'openai'), 'custom/model');
});

test('parseOpenAIResponse handles chat, text and Workers AI shapes', () => {
  assert.equal(parseOpenAIResponse({ choices: [{ message: { content: ' hi ' } }] }), 'hi');
  assert.equal(parseOpenAIResponse({ choices: [{ text: 'yo' }] }), 'yo');
  assert.equal(parseOpenAIResponse({ response: 'workers says' }), 'workers says');
  assert.equal(parseOpenAIResponse({}), '');
  assert.equal(parseOpenAIResponse(null), '');
});

test('buildMessages: system first, history capped, new turn last', () => {
  const history = Array.from({ length: 30 }, (_, i) => ({
    role: i % 2 ? 'assistant' : 'user', content: `turn ${i}`,
  }));
  const msgs = buildMessages('SYS', history, 'new question');
  assert.equal(msgs[0].role, 'system');
  assert.equal(msgs.at(-1).content, 'new question');
  assert.equal(msgs.length, 1 + 12 + 1);
  assert.equal(msgs[1].content, 'turn 18');
});

test('admin chat: Workers AI reply is escaped, history remembered for next turn', async () => {
  const db = fakeDb();
  let captured = null;
  const env = workersEnv({}, (model, inputs) => { captured = inputs; });

  const reply1 = await handleAiChat(env, db, '999', 'hello bot', true);
  assert.equal(reply1, 'Hello &lt;b&gt;friend&lt;/b&gt;, nice to chat!'); // HTML-safe for Telegram
  assert.equal(captured.messages.length, 2); // system + first user turn

  await handleAiChat(env, db, '999', 'what did I just say?', true);
  assert.equal(captured.messages.length, 4); // system + saved user/assistant + new turn
  assert.equal(captured.messages[1].content, 'hello bot');
  assert.match(captured.messages[2].content, /Hello <b>friend<\/b>/);
});

test('no AI configured: friendly setup message, no throw, model never called', async () => {
  const db = fakeDb();
  const reply = await handleAiChat({ SITE_URL: 'https://x.in' }, db, '999', 'hello', true);
  assert.match(reply, /not switched on/);
});

test('public chat: blocked unless AI_PUBLIC=true', async () => {
  const db = fakeDb();
  let runs = 0;
  const env = workersEnv({}, () => { runs++; });
  const reply = await handleAiChat(env, db, '555', 'hi there', false);
  assert.match(reply, /admins only/);
  assert.equal(runs, 0);
});

test('public chat: profanity is refused before reaching the model', async () => {
  const db = fakeDb();
  let runs = 0;
  const env = workersEnv({ AI_PUBLIC: 'true' }, () => { runs++; });
  const reply = await handleAiChat(env, db, '555', 'fuck you stupid bot', false);
  assert.match(reply, /keep it friendly/);
  assert.equal(runs, 0);
});

test('public chat: hourly rate limit kicks in', async () => {
  const db = fakeDb();
  let runs = 0;
  const env = workersEnv({ AI_PUBLIC: 'true', AI_RATE_PER_HOUR: '2' }, () => { runs++; });
  await handleAiChat(env, db, '555', 'one', false);
  await handleAiChat(env, db, '555', 'two', false);
  const third = await handleAiChat(env, db, '555', 'three', false);
  assert.match(third, /too fast/);
  assert.equal(runs, 2);
});

test('clearChatHistory removes table rows and the bot_state fallback', async () => {
  const db = fakeDb();
  await clearChatHistory(db, '999');
  assert.deepEqual(db.calls.map((c) => c[1]), ['bot_chat_history', 'bot_state']);
});
