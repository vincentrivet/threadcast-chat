import { TestBed } from '@angular/core/testing';
import { Event as AguiEvent, EventType } from '@ag-ui/core';
import { ThreadStore } from './thread-store';

const ev = (type: EventType, fields: object = {}) => ({ type, ...fields }) as AguiEvent;

describe('ThreadStore', () => {
  let store: ThreadStore;

  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [ThreadStore] });
    store = TestBed.inject(ThreadStore);
  });

  const run = [
    ev(EventType.RUN_STARTED, { threadId: 't', runId: 'r1' }),
    ev(EventType.TEXT_MESSAGE_START, { messageId: 'u1', role: 'user' }),
    ev(EventType.TEXT_MESSAGE_CONTENT, { messageId: 'u1', delta: 'hi' }),
    ev(EventType.TEXT_MESSAGE_END, { messageId: 'u1' }),
    ev(EventType.TOOL_CALL_START, { toolCallId: 'c1', toolCallName: 'search', parentMessageId: 'a1' }),
    ev(EventType.TOOL_CALL_ARGS, { toolCallId: 'c1', delta: '{"q":1}' }),
    ev(EventType.TEXT_MESSAGE_START, { messageId: 'a1', role: 'assistant' }),
    ev(EventType.TEXT_MESSAGE_CONTENT, { messageId: 'a1', delta: 'hello' }),
  ];

  it('unlocks the tab when a snapshot shows that the run is gone (server restart)', () => {
    run.forEach((e) => store.apply(e));
    expect(store.running()).toBe(true);

    store.apply(ev(EventType.MESSAGES_SNAPSHOT, { messages: [] }));

    expect(store.running()).toBe(false);
    expect(store.messages()).toEqual([]);
  });

  it('does not duplicate content when a run is replayed from its start', () => {
    [...run, ...run].forEach((e) => store.apply(e));

    expect(store.messages().map((m) => [m.id, m.content])).toEqual([
      ['u1', 'hi'],
      ['a1', 'hello'],
    ]);
    expect(store.messages()[1].toolCalls.map((t) => t.args)).toEqual(['{"q":1}']);
    expect(store.running()).toBe(true);
  });
});
