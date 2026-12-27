/* Minimal Markdown renderer for LLM answers.
 *
 * Answers can contain text taken from videos, so they are untrusted: all input is
 * escaped first and only the tags written here are ever produced. Raw HTML and
 * images are shown as text, and links are limited to http(s). */
(function (root) {
  "use strict";

  const WIKI_SLUG = /^(?:video|entity|topic|concept)-[\p{L}\p{N}_-]+$/u;

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[char]));
  }

  function inline(source) {
    // Finished fragments are parked so that later rules cannot alter them.
    const parked = [];
    const park = (html) => `\u0000${parked.push(html) - 1}\u0000`;
    let text = String(source).replace(/\u0000/g, "");

    text = text.replace(/(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)/g, (_match, _ticks, code) => {
      const value = code.trim();
      const html = `<code>${escapeHtml(value)}</code>`;
      return park(WIKI_SLUG.test(value) ? `<a href="#/wiki/${encodeURIComponent(value)}">${html}</a>` : html);
    });
    text = text.replace(/\\([\\`*_{}[\]()#+\-.!|~>])/g, (_match, char) => park(escapeHtml(char)));
    text = escapeHtml(text);
    text = text.replace(/(!?)\[([^\]]+)\]\((https?:\/\/[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)/g, (match, image, label, url) => (
      image ? match : `${park(`<a href="${url}" target="_blank" rel="noopener noreferrer">`)}${label}${park("</a>")}`
    ));
    text = text.replace(/(^|[\s(])(https?:\/\/[^\s<\u0000]*[^\s<\u0000.,;:!?)&])/g, (_match, before, url) => (
      `${before}${park(`<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`)}`
    ));
    text = text
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^\p{L}\p{N}_])__(?=\S)([\s\S]*?\S)__(?![\p{L}\p{N}_])/gu, "$1<strong>$2</strong>")
      .replace(/\*(?=[^\s*])([^*]*[^\s*])\*/g, "<em>$1</em>")
      .replace(/(^|[^\p{L}\p{N}_])_(?=[^\s_])([^_]*[^\s_])_(?![\p{L}\p{N}_])/gu, "$1<em>$2</em>")
      .replace(/~~(?=\S)([\s\S]*?\S)~~/g, "<del>$1</del>")
      .replace(/(?: {2,}|\\)?\n/g, "<br>");
    return text.replace(/\u0000(\d+)\u0000/g, (_match, index) => parked[Number(index)]);
  }

  const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`]*)$/;
  const HEADING = /^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$/;
  const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
  const QUOTE = /^ {0,3}>\s?/;
  const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
  const DIVIDER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

  const isTable = (lines, index) => (
    lines[index].includes("|") && index + 1 < lines.length
    && lines[index + 1].includes("-") && lines[index + 1].includes("|") && DIVIDER.test(lines[index + 1])
  );
  const startsBlock = (lines, index) => (
    FENCE.test(lines[index]) || HEADING.test(lines[index]) || RULE.test(lines[index])
    || QUOTE.test(lines[index]) || ITEM.test(lines[index]) || isTable(lines, index)
  );
  const cells = (line) => line.trim().replace(/^\|/, "").replace(/(^|[^\\])\|$/, "$1")
    .split(/(?<!\\)\|/).map((cell) => cell.trim());
  const indentOf = (line) => line.match(/^\s*/)[0].length;

  function list(lines, start, depth) {
    const first = lines[start].match(ITEM);
    const indent = first[1].length;
    const ordered = /\d/.test(first[2]);
    const items = [];
    let index = start;
    while (index < lines.length) {
      const match = lines[index].match(ITEM);
      if (!match || match[1].length < indent || match[1].length > indent + 1
        || /\d/.test(match[2]) !== ordered || RULE.test(lines[index])) break;
      const content = [match[3]];
      const inner = match[0].length - match[3].length;
      let loose = false;
      index += 1;
      while (index < lines.length) {
        const line = lines[index];
        if (!line.trim()) {
          const next = lines[index + 1];
          if (next === undefined || !next.trim() || indentOf(next) <= indent) break;
          loose = true;
          content.push("");
        } else if (indentOf(line) > indent) {
          content.push(line.slice(Math.min(indentOf(line), inner)));
        } else if (startsBlock(lines, index) || content[content.length - 1] === "") {
          break;
        } else {
          content.push(line);
        }
        index += 1;
      }
      const html = blocks(content, depth + 1);
      items.push(`<li>${loose ? html : html.replace(/^<p>([\s\S]*?)<\/p>/, "$1")}</li>`);
      // A blank line between two items does not end the list.
      if (index < lines.length && !lines[index].trim() && ITEM.test(lines[index + 1] || "")) index += 1;
    }
    const number = ordered ? Number.parseInt(first[2], 10) : 1;
    const tag = ordered ? "ol" : "ul";
    return [`<${tag}${number !== 1 ? ` start="${number}"` : ""}>${items.join("")}</${tag}>`, index];
  }

  function blocks(lines, depth) {
    if (depth > 12) return `<p>${inline(lines.join("\n"))}</p>`;
    const html = [];
    let index = 0;
    while (index < lines.length) {
      const line = lines[index];
      if (!line.trim()) { index += 1; continue; }

      const fence = line.match(FENCE);
      if (fence) {
        const close = new RegExp(`^ {0,3}${fence[1][0]}{${fence[1].length},}\\s*$`);
        const code = [];
        index += 1;
        while (index < lines.length && !close.test(lines[index])) { code.push(lines[index]); index += 1; }
        index += 1;
        html.push(`<pre tabindex="0"><code>${escapeHtml(code.join("\n"))}</code></pre>`);
        continue;
      }
      const heading = line.match(HEADING);
      if (heading) {
        // The page already uses h1 and h2.
        const level = Math.min(6, heading[1].length + 2);
        html.push(`<h${level}>${inline(heading[2])}</h${level}>`);
        index += 1;
        continue;
      }
      if (RULE.test(line)) { html.push("<hr>"); index += 1; continue; }
      if (QUOTE.test(line)) {
        const quote = [];
        while (index < lines.length && QUOTE.test(lines[index])) { quote.push(lines[index].replace(QUOTE, "")); index += 1; }
        html.push(`<blockquote>${blocks(quote, depth + 1)}</blockquote>`);
        continue;
      }
      if (isTable(lines, index)) {
        const head = cells(line);
        const rows = [];
        index += 2;
        while (index < lines.length && lines[index].trim() && lines[index].includes("|")) { rows.push(cells(lines[index])); index += 1; }
        const row = (values, tag) => `<tr>${head.map((_cell, column) => `<${tag}>${inline(values[column] ?? "")}</${tag}>`).join("")}</tr>`;
        html.push(`<div class="table-scroll" tabindex="0"><table><thead>${row(head, "th")}</thead><tbody>${rows.map((values) => row(values, "td")).join("")}</tbody></table></div>`);
        continue;
      }
      if (ITEM.test(line)) {
        const [rendered, next] = list(lines, index, depth);
        html.push(rendered);
        index = next;
        continue;
      }
      const paragraph = [line.trim()];
      index += 1;
      while (index < lines.length && lines[index].trim() && !startsBlock(lines, index)) { paragraph.push(lines[index].trimStart()); index += 1; }
      html.push(`<p>${inline(paragraph.join("\n").trimEnd())}</p>`);
    }
    return html.join("");
  }

  root.renderMarkdown = (source) => blocks(String(source ?? "").replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n"), 0);
}(typeof window === "undefined" ? globalThis : window));
