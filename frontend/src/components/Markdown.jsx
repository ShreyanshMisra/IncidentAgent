import { marked } from "marked";
import DOMPurify from "dompurify";
import { useMemo } from "react";

marked.setOptions({ gfm: true, breaks: false });

export function Markdown({ source }) {
  const html = useMemo(
    () => DOMPurify.sanitize(marked.parse(source || "")),
    [source],
  );
  return <div className="markdown" dangerouslySetInnerHTML={{ __html: html }} />;
}
