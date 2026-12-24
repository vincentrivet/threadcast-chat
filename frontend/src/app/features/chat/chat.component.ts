import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  afterRenderEffect,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { NgTemplateOutlet } from '@angular/common';
import { ChatApiService } from '../../core/chat-api.service';
import { ChatMessage, ThreadStore } from '../../core/thread-store';
import { MarkdownPipe } from './markdown.pipe';

function greeting(): string {
  const h = new Date().getHours();
  if (h < 5) return 'Up late?';
  if (h < 12) return 'Good morning';
  if (h < 18) return 'Good afternoon';
  return 'Good evening';
}

@Component({
  selector: 'app-chat',
  imports: [MarkdownPipe, NgTemplateOutlet],
  providers: [ThreadStore],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './chat.component.html',
  styleUrl: './chat.component.css',
})
export class ChatComponent {
  private readonly api = inject(ChatApiService);
  protected readonly store = inject(ThreadStore);

  /** `null` = a new, not-yet-created chat (the thread is created on the first message). */
  readonly threadId = input<string | null>(null);
  readonly title = input('');
  /** Emits when a run starts or ends (in any tab), so the sidebar can show the indicator / new title. */
  readonly runStateChanged = output<void>();
  readonly threadCreated = output<string>();

  protected readonly greeting = greeting();
  protected readonly draft = signal('');
  protected readonly sending = signal(false);
  protected readonly sendError = signal<string | null>(null);
  protected readonly copied = signal<string | null>(null);
  protected readonly canSend = computed(
    () => this.draft().trim().length > 0 && !this.store.running() && !this.sending(),
  );
  protected readonly isEmpty = computed(
    () => this.store.messages().length === 0 && !this.store.running() && !this.sending(),
  );
  /** The last message's id (its actions are hidden while a run is still streaming into it). */
  protected readonly lastMessageId = computed(() => this.store.messages().at(-1)?.id ?? null);

  /** Whether the view follows new content: until the user scrolls up, and again once they're back down. */
  private pinned = true;
  private readonly scroller = viewChild<ElementRef<HTMLElement>>('scroller');
  private readonly textarea = viewChild<ElementRef<HTMLTextAreaElement>>('input');

  constructor() {
    // (Re)subscribe to the thread's event stream whenever the selected thread changes.
    effect(() => {
      const id = this.threadId();
      this.pinned = true; // a chat opens at its latest message
      if (id) this.store.open(id);
      else this.store.close();
    });

    let wasRunning = false;
    effect(() => {
      const running = this.store.running();
      if (wasRunning !== running) this.runStateChanged.emit();
      wasRunning = running;
    });

    // Focus the composer on thread change.
    effect(() => {
      this.threadId();
      queueMicrotask(() => this.textarea()?.nativeElement.focus());
    });

    // Keep the view at the bottom while pinned.
    afterRenderEffect(() => {
      this.store.messages();
      const el = this.scroller()?.nativeElement;
      if (el && this.pinned) el.scrollTop = el.scrollHeight;
    });
  }

  protected async send(): Promise<void> {
    if (!this.canSend()) return;
    const text = this.draft().trim();
    this.sending.set(true);
    this.pinned = true;
    this.sendError.set(null);
    try {
      let id = this.threadId();
      if (!id) {
        id = (await this.api.createThread()).id;
        this.threadCreated.emit(id); // parent navigates; the stream replays the run from RUN_STARTED
      }
      // No optimistic insert: the user message comes back through the stream like in every other tab.
      await this.api.sendMessage(id, text);
      this.draft.set('');
      this.resize();
    } catch (e) {
      const err = e as HttpErrorResponse;
      this.sendError.set(err.status === 409 ? 'A response is already being generated.' : `Send failed (${err.status}).`);
    } finally {
      this.sending.set(false);
    }
  }

  protected async stop(): Promise<void> {
    const runId = this.store.runId();
    const id = this.threadId();
    if (runId && id) await this.api.cancelRun(id, runId).catch(() => undefined);
  }

  protected onScroll(el: HTMLElement): void {
    this.pinned = el.scrollHeight - el.scrollTop - el.clientHeight < 200;
  }

  protected onInput(value: string): void {
    this.draft.set(value);
    this.resize();
  }

  protected onKeydown(ev: KeyboardEvent): void {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      void this.send();
    }
  }

  protected async copy(m: ChatMessage): Promise<void> {
    await navigator.clipboard.writeText(m.content);
    this.copied.set(m.id);
    setTimeout(() => this.copied.update((c) => (c === m.id ? null : c)), 1500);
  }

  /** Auto-grow the textarea up to a max height. */
  private resize(): void {
    const el = this.textarea()?.nativeElement;
    if (!el) return;
    queueMicrotask(() => {
      el.style.height = 'auto';
      el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
    });
  }
}
