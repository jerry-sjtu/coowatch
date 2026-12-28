/**
 * Pure TypeScript safe Markdown parser & HTML serializer.
 *
 * Security invariants:
 * - Zero raw HTML passthrough: all text/code content is represented as plain strings
 *   for declarative Vue rendering (no v-html / innerHTML sinks) and strictly escaped
 *   by `escapeHtml` when serialized via `renderMarkdownHtml`.
 * - Links pass through a strict scheme allowlist (`https:`, `http:`, `mailto:`, or safe
 *   relative paths); `javascript:`, `vbscript:`, `data:`, etc. are blocked.
 */

export type MarkdownInline =
  | { type: "text"; value: string }
  | { type: "code"; value: string }
  | { type: "bold"; children: MarkdownInline[] }
  | { type: "italic"; children: MarkdownInline[] }
  | { type: "link"; label: string; href: string }
  | { type: "break" };

export type MarkdownBlock =
  | { type: "heading"; level: 1 | 2 | 3; inlines: MarkdownInline[] }
  | { type: "paragraph"; inlines: MarkdownInline[] }
  | { type: "list"; ordered: boolean; items: MarkdownInline[][] }
  | { type: "blockquote"; inlines: MarkdownInline[] }
  | { type: "hr" }
  | { type: "code"; language: string; code: string; closed: boolean };

const HTML_ESCAPE_MAP: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(input: string): string {
  return input.replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch] ?? ch);
}

/**
 * Validates a URL against a strict safe-scheme allowlist.
 * Returns the trimmed URL if safe, or `null` if blocked.
 */
export function sanitizeUrl(rawUrl: string): string | null {
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;
  // Reject control characters anywhere in the URL
  if (/[\u0000-\u001f\u007f]/.test(trimmed)) return null;

  // Strip whitespace for scheme inspection to defeat obfuscation
  const compact = trimmed.replace(/\s+/g, "");
  const lower = compact.toLowerCase();

  // Safe relative paths (reject protocol-relative `//`)
  if (
    (compact.startsWith("/") && !compact.startsWith("//")) ||
    compact.startsWith("./") ||
    compact.startsWith("../") ||
    compact.startsWith("#")
  ) {
    return trimmed;
  }

  // Strict scheme allowlist
  if (lower.startsWith("https://") || lower.startsWith("http://")) {
    const rest = compact.slice(compact.indexOf("://") + 3);
    return rest.length > 0 ? trimmed : null;
  }
  if (lower.startsWith("mailto:")) {
    const rest = compact.slice("mailto:".length);
    return rest.length > 0 ? trimmed : null;
  }

  return null;
}

function pushText(out: MarkdownInline[], value: string) {
  if (!value) return;
  const last = out[out.length - 1];
  if (last && last.type === "text") {
    last.value += value;
  } else {
    out.push({ type: "text", value });
  }
}

function isWordChar(ch: string | undefined): boolean {
  return Boolean(ch && /[A-Za-z0-9_]/.test(ch));
}

export function parseInline(input: string): MarkdownInline[] {
  const tokens: MarkdownInline[] = [];
  let i = 0;
  const len = input.length;

  while (i < len) {
    const ch = input[i];

    // Newline inside a paragraph / blockquote
    if (ch === "\n") {
      tokens.push({ type: "break" });
      i += 1;
      continue;
    }

    // Backslash escape for ASCII punctuation
    if (ch === "\\" && i + 1 < len && /[\\`*_{}[\]()#+\-.!>]/.test(input[i + 1])) {
      pushText(tokens, input[i + 1]);
      i += 2;
      continue;
    }

    // Inline code: `...`
    if (ch === "`") {
      const end = input.indexOf("`", i + 1);
      if (end > i + 1) {
        tokens.push({ type: "code", value: input.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }

    // Link: [label](url)
    if (ch === "[") {
      const closeBracket = input.indexOf("]", i + 1);
      if (closeBracket > i + 1 && input[closeBracket + 1] === "(") {
        // Find matching closing paren (supporting one level of balanced parens in URLs)
        let depth = 0;
        let closeParen = -1;
        for (let j = closeBracket + 2; j < len; j++) {
          if (input[j] === "\n") break;
          if (input[j] === "(") {
            depth += 1;
          } else if (input[j] === ")") {
            if (depth === 0) {
              closeParen = j;
              break;
            }
            depth -= 1;
          }
        }
        if (closeParen !== -1) {
          const label = input.slice(i + 1, closeBracket);
          const rawUrl = input.slice(closeBracket + 2, closeParen);
          const safeHref = sanitizeUrl(rawUrl);
          if (safeHref) {
            tokens.push({ type: "link", label, href: safeHref });
          } else {
            // Blocked dangerous URL: render label as plain text only
            pushText(tokens, label);
          }
          i = closeParen + 1;
          continue;
        }
      }
    }

    // Bold: **...**
    if (ch === "*" && input[i + 1] === "*") {
      const end = input.indexOf("**", i + 2);
      if (end > i + 2) {
        const inner = input.slice(i + 2, end);
        if (inner.trim().length > 0) {
          tokens.push({ type: "bold", children: parseInline(inner) });
          i = end + 2;
          continue;
        }
      }
    }

    // Bold: __...__ (only at word boundaries so snake_case identifiers stay intact)
    if (ch === "_" && input[i + 1] === "_" && !isWordChar(input[i - 1])) {
      const end = input.indexOf("__", i + 2);
      if (end > i + 2 && !isWordChar(input[end + 2])) {
        const inner = input.slice(i + 2, end);
        if (inner.trim().length > 0) {
          tokens.push({ type: "bold", children: parseInline(inner) });
          i = end + 2;
          continue;
        }
      }
    }

    // Italic: *...* (single asterisk, non-space immediately inside)
    if (ch === "*" && input[i + 1] !== "*" && input[i + 1] !== " " && input[i + 1] !== "\t") {
      let end = -1;
      for (let j = i + 1; j < len; j++) {
        if (input[j] === "\n") break;
        if (input[j] === "*" && input[j - 1] !== " " && input[j - 1] !== "\t" && input[j + 1] !== "*") {
          end = j;
          break;
        }
      }
      if (end > i + 1) {
        const inner = input.slice(i + 1, end);
        tokens.push({ type: "italic", children: parseInline(inner) });
        i = end + 1;
        continue;
      }
    }

    // Italic: _..._ (strict word boundaries to protect identifiers like heart_rate)
    if (
      ch === "_" &&
      input[i + 1] !== "_" &&
      input[i + 1] !== " " &&
      input[i + 1] !== "\t" &&
      !isWordChar(input[i - 1])
    ) {
      let end = -1;
      for (let j = i + 1; j < len; j++) {
        if (input[j] === "\n") break;
        if (
          input[j] === "_" &&
          input[j - 1] !== " " &&
          input[j - 1] !== "\t" &&
          !isWordChar(input[j + 1])
        ) {
          end = j;
          break;
        }
      }
      if (end > i + 1) {
        const inner = input.slice(i + 1, end);
        tokens.push({ type: "italic", children: parseInline(inner) });
        i = end + 1;
        continue;
      }
    }

    pushText(tokens, ch);
    i += 1;
  }

  return tokens;
}

const FENCE_OPEN_RE = /^(`{3,}|~{3,})([a-zA-Z0-9_+-]*)\s*$/;
const HR_RE = /^\s*(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$/;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*$/;
const UL_ITEM_RE = /^\s*[-*+]\s+(.+)$/;
const OL_ITEM_RE = /^\s*\d+[.)]\s+(.+)$/;
const BLOCKQUOTE_RE = /^>\s?(.*)$/;

function isBlockStarter(line: string): boolean {
  return (
    FENCE_OPEN_RE.test(line) ||
    HR_RE.test(line) ||
    HEADING_RE.test(line) ||
    UL_ITEM_RE.test(line) ||
    OL_ITEM_RE.test(line) ||
    BLOCKQUOTE_RE.test(line)
  );
}

export function parseMarkdown(source: string): MarkdownBlock[] {
  if (!source) return [];
  const normalized = source.replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip blank lines
    if (line.trim() === "") {
      i += 1;
      continue;
    }

    // Fenced code block (``` or ~~~)
    const fenceMatch = FENCE_OPEN_RE.exec(line);
    if (fenceMatch) {
      const fenceChar = fenceMatch[1][0];
      const fenceLen = fenceMatch[1].length;
      const language = fenceMatch[2].toLowerCase();
      const closeRe = new RegExp(`^${fenceChar === "`" ? "`" : "~"}{${fenceLen},}\\s*$`);
      const codeLines: string[] = [];
      let closed = false;
      i += 1;
      while (i < lines.length) {
        if (closeRe.test(lines[i])) {
          closed = true;
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      blocks.push({
        type: "code",
        language,
        code: codeLines.join("\n"),
        closed,
      });
      continue;
    }

    // Horizontal rule
    if (HR_RE.test(line)) {
      blocks.push({ type: "hr" });
      i += 1;
      continue;
    }

    // Heading (#, ##, ###)
    const headingMatch = HEADING_RE.exec(line);
    if (headingMatch) {
      const level = Math.min(3, headingMatch[1].length) as 1 | 2 | 3;
      blocks.push({
        type: "heading",
        level,
        inlines: parseInline(headingMatch[2]),
      });
      i += 1;
      continue;
    }

    // Blockquote
    if (BLOCKQUOTE_RE.test(line)) {
      const quoteLines: string[] = [];
      while (i < lines.length) {
        const qm = BLOCKQUOTE_RE.exec(lines[i]);
        if (!qm) break;
        quoteLines.push(qm[1]);
        i += 1;
      }
      blocks.push({
        type: "blockquote",
        inlines: parseInline(quoteLines.join("\n")),
      });
      continue;
    }

    // Unordered list
    if (UL_ITEM_RE.test(line)) {
      const items: MarkdownInline[][] = [];
      while (i < lines.length) {
        const m = UL_ITEM_RE.exec(lines[i]);
        if (!m || HR_RE.test(lines[i])) break;
        items.push(parseInline(m[1]));
        i += 1;
      }
      blocks.push({ type: "list", ordered: false, items });
      continue;
    }

    // Ordered list
    if (OL_ITEM_RE.test(line)) {
      const items: MarkdownInline[][] = [];
      while (i < lines.length) {
        const m = OL_ITEM_RE.exec(lines[i]);
        if (!m) break;
        items.push(parseInline(m[1]));
        i += 1;
      }
      blocks.push({ type: "list", ordered: true, items });
      continue;
    }

    // Paragraph (collect consecutive non-blank lines that do not start another block)
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length && lines[i].trim() !== "" && !isBlockStarter(lines[i])) {
      paraLines.push(lines[i]);
      i += 1;
    }
    blocks.push({
      type: "paragraph",
      inlines: parseInline(paraLines.join("\n")),
    });
  }

  return blocks;
}

export function renderInlineHtml(tokens: MarkdownInline[]): string {
  return tokens
    .map((tok) => {
      switch (tok.type) {
        case "text":
          return escapeHtml(tok.value);
        case "code":
          return `<code>${escapeHtml(tok.value)}</code>`;
        case "bold":
          return `<strong>${renderInlineHtml(tok.children)}</strong>`;
        case "italic":
          return `<em>${renderInlineHtml(tok.children)}</em>`;
        case "link": {
          const safeHref = sanitizeUrl(tok.href);
          if (!safeHref) return escapeHtml(tok.label);
          return `<a href="${escapeHtml(safeHref)}" target="_blank" rel="noopener noreferrer">${escapeHtml(tok.label)}</a>`;
        }
        case "break":
          return "<br>";
      }
    })
    .join("");
}

export function renderMarkdownHtml(source: string): string {
  const blocks = parseMarkdown(source);
  return blocks
    .map((block) => {
      switch (block.type) {
        case "heading":
          return `<h${block.level}>${renderInlineHtml(block.inlines)}</h${block.level}>`;
        case "paragraph":
          return `<p>${renderInlineHtml(block.inlines)}</p>`;
        case "blockquote":
          return `<blockquote>${renderInlineHtml(block.inlines)}</blockquote>`;
        case "hr":
          return "<hr>";
        case "list": {
          const tag = block.ordered ? "ol" : "ul";
          const itemsHtml = block.items.map((item) => `<li>${renderInlineHtml(item)}</li>`).join("");
          return `<${tag}>${itemsHtml}</${tag}>`;
        }
        case "code": {
          const safeLang = block.language.replace(/[^a-z0-9_-]/gi, "").toLowerCase();
          const classAttr = safeLang ? ` class="language-${safeLang}"` : "";
          return `<pre><code${classAttr}>${escapeHtml(block.code)}</code></pre>`;
        }
      }
    })
    .join("\n");
}
