/**
 * KAKU Mission Control — Safe Lightweight Markdown Renderer
 * Escapes all raw HTML first, then formats fenced code blocks (with Copy button),
 * inline code, bold, italic, links, and unordered/ordered lists.
 */

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatInline(escaped) {
  return escaped
    .replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*([^*]+)\*(?=[\s).,!?]|$)/g, "$1<em>$2</em>")
    .replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
}

export function renderMarkdown(rawText) {
  const text = String(rawText ?? "");
  if (!text) return "";

  const parts = [];
  const fenceRe = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;

  while ((match = fenceRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ type: "text", content: text.slice(lastIndex, match.index) });
    }
    parts.push({
      type: "code",
      lang: match[1] || "text",
      content: match[2].replace(/\n$/, ""),
    });
    lastIndex = fenceRe.lastIndex;
  }
  if (lastIndex < text.length) {
    parts.push({ type: "text", content: text.slice(lastIndex) });
  }

  return parts
    .map((part) => {
      if (part.type === "code") {
        const safeCode = escapeHtml(part.content);
        const safeLang = escapeHtml(part.lang);
        return (
          `<div class="code-block" data-code-lang="${safeLang}">` +
          `<div class="code-header"><span>${safeLang}</span>` +
          `<div class="code-header-actions">` +
          `<button type="button" class="code-copy-btn" data-open-canvas="1" title="Open in live Canvas">Canvas</button>` +
          `<button type="button" class="code-copy-btn" data-copy-code="1">Copy</button>` +
          `</div></div>` +
          `<pre><code>${safeCode}</code></pre></div>`
        );
      }

      const lines = escapeHtml(part.content).split(/\r?\n/);
      const out = [];
      let listMode = null;

      const closeList = () => {
        if (listMode) {
          out.push(listMode === "ul" ? "</ul>" : "</ol>");
          listMode = null;
        }
      };

      const isTableRow = (ln) => /^\|.*\|$/.test(ln) && ln.split("|").length >= 4;
      const isTableSep = (ln) => /^\|(?:\s*:?-+:?\s*\|)+$/.test(ln);
      const parseCells = (ln) => ln.slice(1, -1).split("|").map((c) => formatInline(c.trim()));

      for (let i = 0; i < lines.length; i++) {
        const line = lines[i].trim();
        if (!line) {
          closeList();
          continue;
        }
        // Horizontal rule
        if (/^(?:---+|\*\*\*+)$/.test(line)) {
          closeList();
          out.push("<hr />");
          continue;
        }
        // Headings (# .. ####)
        const hMatch = line.match(/^(#{1,4})\s+(.*)$/);
        if (hMatch) {
          closeList();
          const lvl = hMatch[1].length;
          out.push(`<h${lvl} class="md-h">${formatInline(hMatch[2])}</h${lvl}>`);
          continue;
        }
        // Blockquotes (&gt; ...)
        const bqMatch = line.match(/^&gt;\s?(.*)$/);
        if (bqMatch) {
          closeList();
          out.push(`<blockquote>${formatInline(bqMatch[1])}</blockquote>`);
          continue;
        }
        // Markdown tables
        if (isTableRow(line) && i + 1 < lines.length && isTableSep(lines[i + 1].trim())) {
          closeList();
          const headers = parseCells(line);
          const rows = [];
          i += 2;
          while (i < lines.length && isTableRow(lines[i].trim())) {
            rows.push(parseCells(lines[i].trim()));
            i++;
          }
          i--; // offset loop increment
          out.push(
            `<div class="md-table-wrap"><table class="md-table"><thead><tr>` +
              headers.map((h) => `<th>${h}</th>`).join("") +
              `</tr></thead><tbody>` +
              rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("") +
              `</tbody></table></div>`
          );
          continue;
        }
        const ulMatch = line.match(/^[-*]\s+(.*)$/);
        if (ulMatch) {
          if (listMode !== "ul") {
            closeList();
            out.push("<ul>");
            listMode = "ul";
          }
          out.push(`<li>${formatInline(ulMatch[1])}</li>`);
          continue;
        }
        const olMatch = line.match(/^\d+\.\s+(.*)$/);
        if (olMatch) {
          if (listMode !== "ol") {
            closeList();
            out.push("<ol>");
            listMode = "ol";
          }
          out.push(`<li>${formatInline(olMatch[1])}</li>`);
          continue;
        }
        closeList();
        out.push(`<p>${formatInline(line)}</p>`);
      }
      closeList();
      return out.join("");
    })
    .join("");
}
