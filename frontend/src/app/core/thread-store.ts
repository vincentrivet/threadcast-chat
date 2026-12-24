import { DestroyRef, Injectable, computed, inject, signal } from '@angular/core';
import { Event as AguiEvent, EventType, Message } from '@ag-ui/core';
import { Subscription } from 'rxjs';
import { ConnectionState, ThreadStreamService } from './thread-stream.service';

export interface ToolCallView {
  id: string;
  name: string;
  args: string;
  result?: string;
  done: boolean;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant' | 'system' | 'developer';
  content: string;
  streaming: boolean;
  toolCalls: ToolCallView[];
}

function textOf(content: unknown): string {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((p) => (p && typeof p === 'object' && 'text' in p ? String((p as { text: unknown }).text) : ''))
      .join('');
  }
  return '';
}

/** Converts AG-UI snapshot messages into the view model (tool results folded into their calls). */
function fromSnapshot(messages: Message[]): ChatMessage[] {
  const out: ChatMessage[] = [];
  const calls = new Map<string, ToolCallView>();
  for (const m of messages) {
    switch (m.role) {
      case 'user':
      case 'system':
      case 'developer':
        out.push({ id: m.id, role: m.role, content: textOf(m.content), streaming: false, toolCalls: [] });
        break;
      case 'assistant': {
        const toolCalls = (m.toolCalls ?? []).map((tc) => {
          const view: ToolCallView = { id: tc.id, name: tc.function.name, args: tc.function.arguments, done: true };
          calls.set(tc.id, view);
          return view;
        });
        out.push({ id: m.id, role: 'assistant', content: textOf(m.content), streaming: false, toolCalls });
        break;
      }
      case 'tool': {
        const call = calls.get(m.toolCallId);
        if (call) call.result = textOf(m.content);
        break;
      }
      default:
        break; // reasoning / activity messages are not rendered in this UI
    }
  }
  return out;
}

/**
 * Per-thread state, reduced from the AG-UI event stream into signals.
 *
 * Handlers are keyed by message / tool-call id, and a `*_START` event resets its message or call, so
 * replaying a run from its start never duplicates content. Deltas are appended as they come: the
 * server resumes a stream right after the last event received, never in the middle of what was seen.
 */
@Injectable()
export class ThreadStore {
  private readonly stream = inject(ThreadStreamService);
  private sub?: Subscription;

  readonly threadId = signal<string | null>(null);
  readonly messages = signal<ChatMessage[]>([]);
  readonly runId = signal<string | null>(null);
  readonly error = signal<string | null>(null);
  readonly connection = signal<ConnectionState>('connecting');
  /** True in EVERY tab while any tab's run is in progress (driven by broadcast RUN_* events). */
  readonly running = computed(() => this.runId() !== null);

  constructor() {
    inject(DestroyRef).onDestroy(() => this.sub?.unsubscribe());
  }

  open(threadId: string): void {
    this.sub?.unsubscribe();
    this.threadId.set(threadId);
    this.messages.set([]);
    this.runId.set(null);
    this.error.set(null);
    this.sub = this.stream.connect(threadId, (s) => this.connection.set(s)).subscribe({
      next: (ev) => this.apply(ev),
      error: (e: Error) => this.error.set(e.message),
    });
  }

  close(): void {
    this.sub?.unsubscribe();
    this.sub = undefined;
    this.threadId.set(null);
    this.messages.set([]);
    this.runId.set(null);
    this.error.set(null);
  }

  apply(ev: AguiEvent): void {
    switch (ev.type) {
      case EventType.MESSAGES_SNAPSHOT:
        this.messages.set(fromSnapshot(ev.messages));
        // A snapshot means "no run in progress": if there is one, its RUN_STARTED follows. Without
        // this, a run lost in a server restart would leave the tab locked on "Stop".
        this.runId.set(null);
        break;

      case EventType.RUN_STARTED:
        this.runId.set(ev.runId);
        this.error.set(null);
        break;
      case EventType.RUN_FINISHED:
        this.runId.set(null);
        this.finishStreaming();
        break;
      case EventType.RUN_ERROR:
        this.runId.set(null);
        this.error.set(ev.message);
        this.finishStreaming();
        break;

      case EventType.TEXT_MESSAGE_START:
        this.upsert(ev.messageId, (m) => ({
          id: ev.messageId,
          role: (ev.role ?? 'assistant') as ChatMessage['role'],
          content: '',
          streaming: true,
          toolCalls: m?.toolCalls ?? [],
        }));
        break;
      case EventType.TEXT_MESSAGE_CONTENT:
        this.upsert(ev.messageId, (m) =>
          m ? { ...m, content: m.content + ev.delta } : { id: ev.messageId, role: 'assistant', content: ev.delta, streaming: true, toolCalls: [] },
        );
        break;
      case EventType.TEXT_MESSAGE_END:
        this.upsert(ev.messageId, (m) => m && { ...m, streaming: false });
        break;

      case EventType.TOOL_CALL_START: {
        const parentId = ev.parentMessageId ?? `tool-${ev.toolCallId}`;
        this.upsert(parentId, (m) => {
          const base: ChatMessage = m ?? { id: parentId, role: 'assistant', content: '', streaming: true, toolCalls: [] };
          const call: ToolCallView = { id: ev.toolCallId, name: ev.toolCallName, args: '', done: false };
          const known = base.toolCalls.some((t) => t.id === call.id);
          return {
            ...base,
            toolCalls: known ? base.toolCalls.map((t) => (t.id === call.id ? call : t)) : [...base.toolCalls, call],
          };
        });
        break;
      }
      case EventType.TOOL_CALL_ARGS:
        this.updateToolCall(ev.toolCallId, (t) => ({ ...t, args: t.args + ev.delta }));
        break;
      case EventType.TOOL_CALL_END:
        this.updateToolCall(ev.toolCallId, (t) => ({ ...t, done: true }));
        break;
      case EventType.TOOL_CALL_RESULT:
        this.updateToolCall(ev.toolCallId, (t) => ({ ...t, result: textOf(ev.content), done: true }));
        break;

      default:
        break; // state, reasoning, activity, custom… not used by this UI
    }
  }

  private upsert(id: string, fn: (m: ChatMessage | undefined) => ChatMessage | undefined): void {
    this.messages.update((list) => {
      const i = list.findIndex((m) => m.id === id);
      const next = fn(i >= 0 ? list[i] : undefined);
      if (!next) return list;
      if (i < 0) return [...list, next];
      if (next === list[i]) return list;
      const copy = list.slice();
      copy[i] = next;
      return copy;
    });
  }

  private updateToolCall(toolCallId: string, fn: (t: ToolCallView) => ToolCallView): void {
    this.messages.update((list) =>
      list.map((m) =>
        m.toolCalls.some((t) => t.id === toolCallId)
          ? { ...m, toolCalls: m.toolCalls.map((t) => (t.id === toolCallId ? fn(t) : t)) }
          : m,
      ),
    );
  }

  private finishStreaming(): void {
    this.messages.update((list) => list.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
  }
}
