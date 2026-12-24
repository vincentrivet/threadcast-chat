import { Pipe, PipeTransform } from '@angular/core';
import { marked } from 'marked';

marked.use({ gfm: true, breaks: true });

/**
 * Renders (possibly partial, still-streaming) Markdown to HTML.
 * Bind the result with [innerHTML], which runs it through Angular's built-in sanitizer.
 */
@Pipe({ name: 'markdown' })
export class MarkdownPipe implements PipeTransform {
  transform(value: string): string {
    return marked.parse(value ?? '', { async: false });
  }
}
