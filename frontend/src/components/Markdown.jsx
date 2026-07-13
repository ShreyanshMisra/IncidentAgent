import { marked } from "marked";
import DOMPurify from "dompurify";
import { useMemo } from "react";

marked.setOptions({ gfm: true, breaks: false });

export function Markdown({ source, className }) {
  const html = useMemo(
    () => DOMPurify.sanitize(marked.parse(source || "")),
    [source],
  );
  return (
    <div
      className={className ? `markdown ${className}` : "markdown"}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

/**
 * Inline Markdown: renders emphasis/code/links but no block elements, so it's
 * safe to drop inside an existing <p>/<li> without breaking HTML nesting. Use
 * for short single-line agent text (e.g. a diagnosis next-step); use the block
 * <Markdown> for anything that may contain paragraphs, lists, or headings.
 */
export function MarkdownInline({ source }) {
  const html = useMemo(
    () => DOMPurify.sanitize(marked.parseInline(source || "")),
    [source],
  );
  return <span className="markdown-inline" dangerouslySetInnerHTML={{ __html: html }} />;
}
