import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { firstValueFrom } from 'rxjs';

export interface ThreadSummary {
  id: string;
  title: string;
  updated_at: string;
  active_run_id: string | null;
}

/** Command channel: plain REST calls. Responses never carry the agent stream. */
@Injectable({ providedIn: 'root' })
export class ChatApiService {
  private readonly http = inject(HttpClient);

  listThreads(): Promise<ThreadSummary[]> {
    return firstValueFrom(this.http.get<ThreadSummary[]>('/api/threads'));
  }

  createThread(): Promise<ThreadSummary> {
    return firstValueFrom(this.http.post<ThreadSummary>('/api/threads', {}));
  }

  deleteThread(id: string): Promise<void> {
    return firstValueFrom(this.http.delete<void>(`/api/threads/${id}`));
  }

  /** Starts a run (202). The run's events reach this tab, and every other, via the thread stream. */
  sendMessage(threadId: string, message: string): Promise<{ run_id: string }> {
    return firstValueFrom(
      this.http.post<{ run_id: string }>(`/api/threads/${threadId}/runs`, {
        message,
        message_id: crypto.randomUUID(),
      }),
    );
  }

  cancelRun(threadId: string, runId: string): Promise<void> {
    return firstValueFrom(this.http.post<void>(`/api/threads/${threadId}/runs/${runId}/cancel`, {}));
  }
}
