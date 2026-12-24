import { Subscription } from 'rxjs';
import { ConnectionState, ThreadStreamService } from './thread-stream.service';

class FakeEventSource {
  static readonly CLOSED = 2;
  static all: FakeEventSource[] = [];
  static get last() {
    return FakeEventSource.all[FakeEventSource.all.length - 1];
  }

  readyState = 1;
  onopen?: () => void;
  onmessage?: (m: { data: string; lastEventId: string }) => void;
  onerror?: () => void;
  ping?: () => void;

  constructor(readonly url: string) {
    FakeEventSource.all.push(this);
  }
  addEventListener(_type: 'ping', fn: () => void) {
    this.ping = fn;
  }
  close() {
    this.readyState = FakeEventSource.CLOSED;
  }
  message(id: string) {
    this.onmessage?.({ data: '{"type":"X"}', lastEventId: id });
  }
  fail() {
    this.close();
    this.onerror?.();
  }
}

describe('ThreadStreamService', () => {
  let hidden: boolean;
  let status: number;
  let sub: Subscription;
  let received: number;
  let error: Error | undefined;
  let state: ConnectionState;

  const setHidden = (value: boolean) => {
    hidden = value;
    document.dispatchEvent(new Event('visibilitychange'));
  };
  const connect = () => {
    sub = new ThreadStreamService()
      .connect('t1', (s) => (state = s))
      .subscribe({ next: () => received++, error: (e: Error) => (error = e) });
  };

  beforeEach(() => {
    vi.useFakeTimers();
    hidden = false;
    status = 200;
    received = 0;
    error = undefined;
    FakeEventSource.all = [];
    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('fetch', async () => ({ status }));
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
  });

  afterEach(() => {
    sub.unsubscribe();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('releases the connection while hidden, and resumes after the last event when shown', () => {
    connect();
    expect(FakeEventSource.last.url).toBe('/api/threads/t1/events');
    FakeEventSource.last.message('abc-7');

    setHidden(true);
    expect(FakeEventSource.last.readyState).toBe(FakeEventSource.CLOSED);

    setHidden(false);
    expect(FakeEventSource.all.length).toBe(2);
    expect(FakeEventSource.last.url).toBe('/api/threads/t1/events?last_event_id=abc-7');
    expect(received).toBe(1);
  });

  it('does not connect a tab opened in the background until it is shown', () => {
    hidden = true;
    connect();
    expect(FakeEventSource.all.length).toBe(0);
    setHidden(false);
    expect(FakeEventSource.all.length).toBe(1);
  });

  it('retries after an HTTP error that EventSource gives up on', async () => {
    connect();
    status = 502;
    FakeEventSource.last.fail();
    expect(state).toBe('reconnecting');
    await vi.advanceTimersByTimeAsync(2_000);
    expect(FakeEventSource.all.length).toBe(2);
    expect(error).toBeUndefined();
  });

  it('stops when the thread was deleted', async () => {
    connect();
    status = 404;
    FakeEventSource.last.fail();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(FakeEventSource.all.length).toBe(1);
    expect(error?.message).toBe('This chat no longer exists.');
  });

  it('replaces a silent connection, but not one that still gets pings', () => {
    connect();
    for (let i = 0; i < 4; i++) {
      vi.advanceTimersByTime(15_000);
      FakeEventSource.last.ping?.();
    }
    expect(FakeEventSource.all.length).toBe(1);

    vi.advanceTimersByTime(40_000);
    expect(FakeEventSource.all.length).toBe(2);
    expect(FakeEventSource.all[0].readyState).toBe(FakeEventSource.CLOSED);
  });
});
