import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { ChatApiService, ThreadSummary } from './core/chat-api.service';
import { ChatComponent } from './features/chat/chat.component';

/** The selected thread lives in the URL hash (#<id>), so it can be opened as-is in another tab. */
function threadFromHash(): string | null {
  const id = location.hash.replace(/^#\/?/, '');
  return id || null;
}

interface ThreadGroup {
  label: string;
  threads: ThreadSummary[];
}

function groupByDate(threads: ThreadSummary[]): ThreadGroup[] {
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const day = 86_400_000;
  const buckets: [string, (t: number) => boolean][] = [
    ['Today', (t) => t >= startOfToday.getTime()],
    ['Yesterday', (t) => t >= startOfToday.getTime() - day],
    ['Previous 7 days', (t) => t >= startOfToday.getTime() - 7 * day],
    ['Previous 30 days', (t) => t >= startOfToday.getTime() - 30 * day],
    ['Older', () => true],
  ];
  const groups = buckets.map(([label]) => ({ label, threads: [] as ThreadSummary[] }));
  for (const thread of threads) {
    const time = new Date(thread.updated_at).getTime();
    groups[buckets.findIndex(([, test]) => test(time))].threads.push(thread);
  }
  return groups.filter((g) => g.threads.length > 0);
}

@Component({
  selector: 'app-root',
  imports: [ChatComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  private readonly api = inject(ChatApiService);

  protected readonly threads = signal<ThreadSummary[]>([]);
  protected readonly groups = computed(() => groupByDate(this.threads()));
  protected readonly selected = signal<string | null>(threadFromHash());
  protected readonly selectedTitle = computed(
    () => this.threads().find((t) => t.id === this.selected())?.title ?? '',
  );
  protected readonly collapsed = signal(localStorage.getItem('sidebar-collapsed') === '1');

  constructor() {
    const onHash = () => this.selected.set(threadFromHash());
    window.addEventListener('hashchange', onHash);
    inject(DestroyRef).onDestroy(() => window.removeEventListener('hashchange', onHash));
    void this.refresh();
  }

  protected async refresh(): Promise<void> {
    this.threads.set(await this.api.listThreads());
  }

  protected toggleSidebar(): void {
    this.collapsed.update((c) => !c);
    localStorage.setItem('sidebar-collapsed', this.collapsed() ? '1' : '0');
  }

  /** Like Claude: "New chat" opens an empty composer; the thread is created on the first message. */
  protected newChat(): void {
    location.hash = '';
  }

  protected onThreadCreated(id: string): void {
    location.hash = id;
    void this.refresh();
  }

  protected async remove(t: ThreadSummary, ev: MouseEvent): Promise<void> {
    ev.stopPropagation();
    ev.preventDefault();
    await this.api.deleteThread(t.id);
    if (this.selected() === t.id) location.hash = '';
    await this.refresh();
  }
}
