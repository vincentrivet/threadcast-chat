import { Injectable } from '@angular/core';
import { Event as AguiEvent } from '@ag-ui/core';
import { Observable } from 'rxjs';

export type ConnectionState = 'connecting' | 'open' | 'reconnecting';

/** The server pings every 15 s (`sse_ping_seconds`), so a stream silent for longer than this is dead. */
const STALE_AFTER_MS = 35_000;
const WATCHDOG_INTERVAL_MS = 5_000;
const RETRY_DELAY_MS = 2_000;

/**
 * Subscription channel: one SSE stream of AG-UI events per visible tab.
 *
 * Every tab, including the one that sent the message, consumes the run through this stream, so all
 * tabs share one code path and see exactly the same events. `EventSource` reconnects by itself after
 * a network drop. This service handles the rest, always resuming after the last event received:
 *
 * - Hidden tabs disconnect and catch up when shown again. Over HTTP/1.1, browsers allow about 6
 *   connections per host across all tabs, so one stream per open tab would block the whole app.
 * - `EventSource` gives up for good on an HTTP error (e.g. a proxy's 502 while the backend restarts),
 *   and can't tell when a connection is dead but still open. Both get a new `EventSource`.
 */
@Injectable({ providedIn: 'root' })
export class ThreadStreamService {
  connect(threadId: string, onState?: (s: ConnectionState) => void): Observable<AguiEvent> {
    return new Observable<AguiEvent>((subscriber) => {
      const url = `/api/threads/${encodeURIComponent(threadId)}`;
      let es: EventSource | undefined;
      let retry: ReturnType<typeof setTimeout> | undefined;
      let lastEventId = '';
      let lastActivity = 0;

      const disconnect = () => {
        clearTimeout(retry);
        es?.close();
        es = undefined;
      };

      const open = () => {
        disconnect();
        if (document.hidden) return; // `onVisibility` connects when the tab is shown
        lastActivity = Date.now();
        const resume = lastEventId ? `?last_event_id=${encodeURIComponent(lastEventId)}` : '';
        const source = (es = new EventSource(`${url}/events${resume}`));

        source.onopen = () => {
          lastActivity = Date.now();
          onState?.('open');
        };
        source.addEventListener('ping', () => (lastActivity = Date.now()));
        // AG-UI's SSE encoding puts the event type inside the JSON payload (no `event:` field),
        // so everything arrives on the default `message` handler. The server is trusted, so events
        // are not re-validated here (`@ag-ui/core/schemas` could be used for that).
        source.onmessage = (msg) => {
          lastActivity = Date.now();
          lastEventId = msg.lastEventId;
          subscriber.next(JSON.parse(msg.data) as AguiEvent);
        };
        source.onerror = () => {
          onState?.('reconnecting');
          if (source.readyState === EventSource.CLOSED) void retryUnlessDeleted(source);
        };
      };

      /** `EventSource` doesn't expose the HTTP status, so ask whether the thread still exists. */
      const retryUnlessDeleted = async (source: EventSource) => {
        const status = await fetch(url).then(
          (r) => r.status,
          () => 0,
        );
        if (es !== source) return; // reconnected, hidden or unsubscribed in the meantime
        if (status === 404) subscriber.error(new Error('This chat no longer exists.'));
        else retry = setTimeout(open, RETRY_DELAY_MS);
      };

      const onVisibility = () => (document.hidden ? disconnect() : open());
      document.addEventListener('visibilitychange', onVisibility);
      const watchdog = setInterval(() => {
        if (es && Date.now() - lastActivity > STALE_AFTER_MS) {
          onState?.('reconnecting');
          open();
        }
      }, WATCHDOG_INTERVAL_MS);

      onState?.('connecting');
      open();

      return () => {
        document.removeEventListener('visibilitychange', onVisibility);
        clearInterval(watchdog);
        disconnect();
      };
    });
  }
}
