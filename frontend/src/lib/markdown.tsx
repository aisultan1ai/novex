import type { CSSProperties, ReactNode } from "react";

// Крохотный markdown-рендерер для юр. страниц. Поддерживает только то, что
// реально нужно админу, редактирующему «Условия» и «Политику» в текстареа:
//
//   # / ## / ### заголовки
//   параграфы (разделитель — пустая строка)
//   - / * маркированные и 1. нумерованные списки
//   **жирный**, *курсив*
//   [текст](url) ссылки
//   --- горизонтальная линия
//
// Этого достаточно, чтобы содержимое выглядело как статическая страница,
// которая была до переноса в БД. react-markdown не подключаем, чтобы не
// тащить ещё одну зависимость ради двух страниц.

type Node =
  | { kind: "heading"; level: 1 | 2 | 3; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] }
  | { kind: "hr" };

function parse(markdown: string): Node[] {
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  const out: Node[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }
    if (/^---+\s*$/.test(line)) {
      out.push({ kind: "hr" });
      i += 1;
      continue;
    }
    const h = /^(#{1,3})\s+(.*)$/.exec(line);
    if (h) {
      out.push({ kind: "heading", level: h[1].length as 1 | 2 | 3, text: h[2].trim() });
      i += 1;
      continue;
    }
    if (/^[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^[-*]\s+/, "").trim());
        i += 1;
      }
      out.push({ kind: "ul", items });
      continue;
    }
    if (/^\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\d+\.\s+/, "").trim());
        i += 1;
      }
      out.push({ kind: "ol", items });
      continue;
    }
    const buf: string[] = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,3}\s|[-*]\s|\d+\.\s|---+\s*$)/.test(lines[i])) {
      buf.push(lines[i].trim());
      i += 1;
    }
    out.push({ kind: "paragraph", text: buf.join(" ") });
  }
  return out;
}

// Экранируем всё, что пойдёт внутрь innerHTML, а потом поверх расставляем теги
// для **b**, *i* и [text](url). Это безопаснее, чем напрямую вставлять HTML:
// любой `<`, попавший в текст, остаётся символом, а не тегом.
function escape(html: string): string {
  return html
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInline(src: string): string {
  let html = escape(src);
  html = html.replace(
    /\[([^\]]+)\]\(([^)\s]+)\)/g,
    (_, label: string, url: string) => {
      const safe = /^(https?:|mailto:|tel:|\/)/.test(url) ? url : "#";
      const ext = /^https?:/.test(safe);
      const attrs = ext ? ' target="_blank" rel="noopener noreferrer"' : "";
      return `<a href="${safe}" style="color:#0E2E5C"${attrs}>${label}</a>`;
    },
  );
  html = html.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  return html;
}

const styles: Record<string, CSSProperties> = {
  h1: { margin: "24px 0 10px", fontSize: 22, fontWeight: 700, color: "#0B2545" },
  h2: { margin: "20px 0 8px", fontSize: 18, fontWeight: 700, color: "#0B2545" },
  h3: { margin: "16px 0 6px", fontSize: 16, fontWeight: 700, color: "#0B2545" },
  p: { margin: "0 0 12px" },
  ul: { margin: "4px 0 12px", paddingLeft: 22, listStyle: "disc" },
  ol: { margin: "4px 0 12px", paddingLeft: 22, listStyle: "decimal" },
  hr: { margin: "20px 0", border: 0, borderTop: "1px solid #E2E8EE" },
};

export function renderMarkdown(src: string): ReactNode {
  const nodes = parse(src);
  return (
    <>
      {nodes.map((n, idx) => {
        switch (n.kind) {
          case "heading": {
            const style = n.level === 1 ? styles.h1 : n.level === 2 ? styles.h2 : styles.h3;
            const Tag = (`h${n.level}` as "h1" | "h2" | "h3");
            return (
              <Tag
                key={idx}
                style={style}
                dangerouslySetInnerHTML={{ __html: renderInline(n.text) }}
              />
            );
          }
          case "paragraph":
            return (
              <p
                key={idx}
                style={styles.p}
                dangerouslySetInnerHTML={{ __html: renderInline(n.text) }}
              />
            );
          case "ul":
            return (
              <ul key={idx} style={styles.ul}>
                {n.items.map((it, j) => (
                  <li key={j} dangerouslySetInnerHTML={{ __html: renderInline(it) }} />
                ))}
              </ul>
            );
          case "ol":
            return (
              <ol key={idx} style={styles.ol}>
                {n.items.map((it, j) => (
                  <li key={j} dangerouslySetInnerHTML={{ __html: renderInline(it) }} />
                ))}
              </ol>
            );
          case "hr":
            return <hr key={idx} style={styles.hr} />;
        }
      })}
    </>
  );
}
